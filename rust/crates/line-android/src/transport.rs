//! Android transport wrapper implementing `retry-after` per-path backoff, `x-lc` status
//! override, and `x-line-access-refresh-required` detection (`src/android/transport.py`,
//! `src/native/transport.py`).

use line_core::{Device, LineError, LineResult, Transport, TransportResponse};
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub struct AndroidTransport<D: Device, T: Transport> {
    device: D,
    inner: T,
    blocked_until: Mutex<BTreeMap<String, Instant>>,
    pub refresh_required: AtomicBool,
}

impl<D: Device, T: Transport> AndroidTransport<D, T> {
    pub fn new(device: D, inner: T) -> Self {
        Self {
            device,
            inner,
            blocked_until: Mutex::new(BTreeMap::new()),
            refresh_required: AtomicBool::new(false),
        }
    }

    pub fn device(&self) -> &D {
        &self.device
    }

    pub fn take_refresh_required(&self) -> bool {
        self.refresh_required.swap(false, Ordering::SeqCst)
    }

    fn header_ci<'a>(headers: &'a BTreeMap<String, String>, name: &str) -> Option<&'a str> {
        headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

impl<D: Device, T: Transport> Transport for AndroidTransport<D, T> {
    fn post(
        &self,
        path: &str,
        body: &[u8],
        extra_headers: &BTreeMap<String, String>,
        access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        if self.device.honor_retry_after() {
            let now = Instant::now();
            let mut blocked = self.blocked_until.lock().unwrap();
            if let Some(&until) = blocked.get(path) {
                if now < until {
                    return Err(LineError::with_code(
                        format!("path {path} blocked by retry-after"),
                        503,
                    ));
                }
                blocked.remove(path);
            }
        }

        let mut headers = self.device.headers();
        for (k, v) in extra_headers {
            headers.insert(k.clone(), v.clone());
        }

        let mut resp = self.inner.post(path, body, &headers, access_token)?;

        // `bb0.h$b`: x-lc on a 200 replaces the HTTP status code.
        if self.device.honor_x_lc() && resp.status == 200 {
            if let Some(xlc) = Self::header_ci(&resp.headers, "x-lc") {
                if let Ok(code) = xlc.trim().parse::<u16>() {
                    resp.status = code;
                }
            }
        }

        // `bb0.d`: 503 + retry-after N blocks that path for N seconds.
        if self.device.honor_retry_after() && resp.status == 503 {
            if let Some(ra) = Self::header_ci(&resp.headers, "retry-after") {
                if let Ok(secs) = ra.trim().parse::<u64>() {
                    self.blocked_until
                        .lock()
                        .unwrap()
                        .insert(path.to_string(), Instant::now() + Duration::from_secs(secs));
                }
            }
        }

        // `bb0.h$b`: x-line-access-refresh-required schedules a token refresh.
        if self.device.honor_refresh_required()
            && Self::header_ci(&resp.headers, "x-line-access-refresh-required").is_some()
        {
            self.refresh_required.store(true, Ordering::SeqCst);
        }

        Ok(resp)
    }
}
