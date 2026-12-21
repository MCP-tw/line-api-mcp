use std::collections::BTreeMap;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use line_core::thrift::{Fields, ThriftValue};
use line_store::{Store, Tokens};
use serde_json::{json, Map, Value};

use super::keychain::{unwrap_key_chain, CurveKey};
use super::{int, json_value, last, text, value_text, Error, Result};
use crate::config::{AndroidTabletDevice, DEVICE_TYPE, SQR_LP_PATH, SQR_PATH};
use crate::session::Rpc;
use crate::transport::NativeError;

pub const DEFAULT_POLL_INTERVAL: i64 = 120;
pub const DEFAULT_POLL_COUNT: i64 = 1;

pub trait LoginEvents {
    fn status(&mut self, message: &str);

    fn qr(&mut self, url: &str) {
        self.status(&format!("QR: {url}"));
    }

    fn pin(&mut self, pin: &str) {
        self.status(&format!("PIN: {pin}  (enter it on your phone)"));
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct LoginResult {
    pub mid: String,
    pub access_token: String,
    pub refresh_token: Option<String>,
    pub token_v3: Map<String, Value>,
    pub certificate: Option<String>,
    pub e2ee_key_ids: Vec<i64>,
    pub e2ee_error: Option<String>,
    pub post_login: Option<Value>,
}

pub struct QrLogin<'a, R: Rpc> {
    rpc: &'a R,
    store: &'a Store,
    curve: CurveKey,
    poll_interval: i64,
    poll_count: i64,
}

impl<'a, R: Rpc> QrLogin<'a, R> {
    pub fn new(rpc: &'a R, store: &'a Store) -> Self {
        Self::with_curve(rpc, store, CurveKey::generate())
    }

    pub fn with_curve(rpc: &'a R, store: &'a Store, curve: CurveKey) -> Self {
        Self {
            rpc,
            store,
            curve,
            poll_interval: DEFAULT_POLL_INTERVAL,
            poll_count: DEFAULT_POLL_COUNT,
        }
    }

    pub fn run(
        mut self,
        events: &mut impl LoginEvents,
        post_login: impl FnOnce(&LoginResult) -> Value,
    ) -> Result<LoginResult> {
        let session = self.create_session()?;
        let (callback, nonce) = self.create_qr_code(&session)?;
        events.status("Scan the QR code with LINE on your phone");
        events.qr(&qr_url(&callback, &self.curve.public_b64()));
        self.long_poll("checkQrCodeVerified", &session, false)?;
        events.status("QR code scanned");

        let cert = if AndroidTabletDevice::SEND_SAVED_CERTIFICATE {
            self.store
                .device()
                .certificate()?
                .unwrap_or_default()
                .trim()
                .to_string()
        } else {
            String::new()
        };
        if self.verify_certificate(&session, &cert, events)? {
            events.status("Certificate accepted, no PIN needed");
        } else {
            if !cert.is_empty() {
                self.store.device().set_certificate(None)?;
                events.status("Saved certificate rejected and deleted");
            }
            events.pin(&self.create_pin_code(&session)?);
            self.long_poll("checkPinCodeVerified", &session, true)?;
            events.status("PIN confirmed");
        }

        let res = self.qr_code_login_v2(&session, nonce.as_deref())?;
        self.finish(&res, events, post_login)
    }

    fn sqr(&self, method: &str, fields: Fields) -> Result<Fields> {
        let value = self.rpc.call(
            SQR_PATH,
            method,
            &[(1, ThriftValue::Struct(fields))],
            &[],
            None,
        )?;
        Ok(match value {
            Some(ThriftValue::Struct(f)) => f,
            _ => Vec::new(),
        })
    }

    fn long_poll(&self, method: &str, session: &str, pin: bool) -> Result<()> {
        let (timeout, count) = if pin {
            (AndroidTabletDevice::PIN_POLL_TIMEOUT, 1)
        } else {
            ((self.poll_interval + 10) as u64, self.poll_count.max(1))
        };
        let params = [(
            1,
            ThriftValue::Struct(vec![(1, ThriftValue::String(session.into()))]),
        )];
        let headers = [("x-line-access", session)];
        for _ in 0..count {
            match self.rpc.call(
                SQR_LP_PATH,
                method,
                &params,
                &headers,
                Some(Duration::from_secs(timeout)),
            ) {
                Ok(_) => return Ok(()),
                Err(e) if e.is_timeout() => continue,
                Err(e) => return Err(e.into()),
            }
        }
        Err(Error::Timeout(format!(
            "{method}: no answer from the phone"
        )))
    }

    fn create_session(&self) -> Result<String> {
        let res = self.sqr("createSession", Vec::new())?;
        text(&res, 1).ok_or(Error::MissingField(1))
    }

    fn create_qr_code(&mut self, session: &str) -> Result<(String, Option<String>)> {
        let res = self.sqr(
            "createQrCodeForSecure",
            vec![(1, ThriftValue::String(session.into()))],
        )?;
        if let Some(interval) = int(&res, 3).filter(|&v| v > 0) {
            self.poll_interval = interval;
        }
        if let Some(count) = int(&res, 2).filter(|&v| v > 0) {
            self.poll_count = count;
        }
        let callback = text(&res, 1).ok_or(Error::MissingField(1))?;
        Ok((callback, text(&res, 4)))
    }

    fn verify_certificate(
        &self,
        session: &str,
        cert: &str,
        events: &mut impl LoginEvents,
    ) -> Result<bool> {
        let fields = vec![
            (1, ThriftValue::String(session.into())),
            (2, ThriftValue::String(cert.into())),
        ];
        match self.sqr("verifyCertificate", fields) {
            Ok(_) => Ok(true),
            Err(Error::Transport(crate::transport::Error::Native(e)))
                if e.status.is_none() && e.code == Some(2) =>
            {
                events.status("verifyCertificate: code 2 → PIN");
                Ok(false)
            }
            Err(e) => Err(e),
        }
    }

    fn create_pin_code(&self, session: &str) -> Result<String> {
        let res = self.sqr(
            "createPinCode",
            vec![(1, ThriftValue::String(session.into()))],
        )?;
        text(&res, 1).ok_or(Error::MissingField(1))
    }

    fn qr_code_login_v2(&self, session: &str, nonce: Option<&str>) -> Result<Fields> {
        let config = self.rpc.config();
        let mut fields = vec![
            (1, ThriftValue::String(session.into())),
            (2, ThriftValue::String(config.model.clone())),
            (3, ThriftValue::String(config.model.clone())),
            (
                4,
                ThriftValue::Bool(AndroidTabletDevice::AUTO_LOGIN_REQUIRED),
            ),
        ];
        if let Some(nonce) = nonce.filter(|n| !n.is_empty()) {
            fields.push((5, ThriftValue::String(nonce.into())));
        }
        self.sqr("qrCodeLoginV2ForSecure", fields)
    }

    fn finish(
        &self,
        res: &Fields,
        events: &mut impl LoginEvents,
        post_login: impl FnOnce(&LoginResult) -> Value,
    ) -> Result<LoginResult> {
        let token_v3 = match last(res, 3) {
            Some(ThriftValue::Struct(t)) => token_v3_to_json(t),
            _ => Map::new(),
        };
        let certificate = text(res, 1)
            .map(|c| c.trim().to_string())
            .filter(|c| !c.is_empty());
        if let Some(cert) = certificate
            .as_deref()
            .filter(|_| AndroidTabletDevice::SEND_SAVED_CERTIFICATE)
        {
            self.store.device().set_certificate(Some(cert))?;
        }
        let meta = last(res, 10).map(meta_map).filter(|m| !m.is_empty());
        let done = Completion {
            method: "qrCodeLoginV2",
            token_v3,
            fallback_access: text(res, 2),
            mid: text(res, 4).unwrap_or_default(),
            certificate,
            key_chain: meta.ok_or_else(|| "login result had no metaData".to_string()),
        };
        complete(self.rpc, self.store, &self.curve, done, events, post_login)
    }
}

pub(super) struct Completion {
    pub(super) method: &'static str,
    pub(super) token_v3: Map<String, Value>,
    pub(super) fallback_access: Option<String>,
    pub(super) mid: String,
    pub(super) certificate: Option<String>,
    pub(super) key_chain: std::result::Result<BTreeMap<String, String>, String>,
}

pub(super) fn complete<R: Rpc>(
    rpc: &R,
    store: &Store,
    curve: &CurveKey,
    done: Completion,
    events: &mut impl LoginEvents,
    post_login: impl FnOnce(&LoginResult) -> Value,
) -> Result<LoginResult> {
    let Completion {
        method,
        token_v3,
        fallback_access,
        mid,
        certificate,
        key_chain,
    } = done;
    let access = token_v3
        .get("accessToken")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(String::from)
        .or(fallback_access)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            Error::Transport(
                NativeError::new(method, None, "no access token in the login result").into(),
            )
        })?;
    let saved = if token_v3.is_empty() {
        Map::from_iter([("accessToken".to_string(), json!(access))])
    } else {
        token_v3.clone()
    };
    let tokens = store.save_token_v3(&saved, (!mid.is_empty()).then_some(mid.as_str()))?;
    store.save_tokens(&Tokens {
        device_type: Some(DEVICE_TYPE.into()),
        app: Some(rpc.config().app_name()),
        login_at: Some(now_secs()),
        ..tokens
    })?;

    let mut result = LoginResult {
        refresh_token: token_v3
            .get("refreshToken")
            .and_then(Value::as_str)
            .map(String::from),
        mid,
        access_token: access,
        token_v3,
        certificate,
        e2ee_key_ids: Vec::new(),
        e2ee_error: None,
        post_login: None,
    };
    match key_chain.map(|meta| unwrap_key_chain(curve, &meta)) {
        Ok(Ok(keys)) => {
            store.e2ee_keys(&result.mid).save(&keys)?;
            result.e2ee_key_ids = keys.iter().map(|k| k.key_id).collect();
            let ids: Vec<String> = result.e2ee_key_ids.iter().map(i64::to_string).collect();
            events.status(&format!("E2EE keys saved (keyIds [{}])", ids.join(", ")));
        }
        Ok(Err(e)) => {
            events.status(&format!("E2EE key chain not saved: {e}"));
            result.e2ee_error = Some(e.0);
        }
        Err(e) => result.e2ee_error = Some(e),
    }

    if result.mid.is_empty() {
        return Err(Error::NoMid);
    }
    let summary = post_login(&result);
    events.status(&post_login_status(&summary));
    result.post_login = Some(summary);
    events.status(&format!("Logged in as {}", result.mid));
    Ok(result)
}

fn post_login_status(summary: &Value) -> String {
    let show = |v: &Value| v.as_str().map_or_else(|| v.to_string(), String::from);
    let mut out = format!("post-login sync: {}", show(&summary["result"]));
    if let Some(step) = summary
        .get("failed_at")
        .filter(|v| !v.is_null() && v.as_str() != Some(""))
    {
        out += &format!(" (stopped at {}: {})", show(step), show(&summary["error"]));
    }
    out
}

pub fn token_v3_to_json(t: &Fields) -> Map<String, Value> {
    let policy = match last(t, 4) {
        Some(ThriftValue::Struct(p)) if !p.is_empty() => {
            let num = |id| last(p, id).map_or(Value::Null, json_value);
            json!({
                "initialDelayInMillis": num(1),
                "maxDelayInMillis": num(2),
                "multiplier": num(3),
                "jitterRate": num(4),
            })
        }
        _ => Value::Null,
    };
    let text_value = |id| text(t, id).map_or(Value::Null, Value::String);
    let num_value = |id| last(t, id).map_or(Value::Null, json_value);
    [
        ("accessToken", text_value(1)),
        ("refreshToken", text_value(2)),
        ("durationUntilRefreshInSec", num_value(3)),
        ("refreshApiRetryPolicy", policy),
        ("loginSessionId", text_value(5)),
        ("tokenIssueTimeEpochSec", num_value(6)),
    ]
    .into_iter()
    .filter(|(_, v)| !v.is_null())
    .map(|(k, v)| (k.to_string(), v))
    .collect()
}

pub fn qr_url(callback_url: &str, secret: &str) -> String {
    let (head, fragment) = match callback_url.split_once('#') {
        Some((h, f)) => (h, Some(f)),
        None => (callback_url, None),
    };
    let (base, query) = head.split_once('?').unwrap_or((head, ""));
    let mut pairs: Vec<(String, String)> = query
        .split('&')
        .filter(|p| !p.is_empty())
        .map(|p| {
            let (k, v) = p.split_once('=').unwrap_or((p, ""));
            (unquote_plus(k), unquote_plus(v))
        })
        .filter(|(k, _)| k != "secret" && k != "e2eeVersion")
        .collect();
    pairs.push(("secret".into(), secret.into()));
    pairs.push(("e2eeVersion".into(), "1".into()));
    let query: Vec<String> = pairs
        .iter()
        .map(|(k, v)| format!("{}={}", quote_plus(k), quote_plus(v)))
        .collect();
    let mut url = format!("{base}?{}", query.join("&"));
    if let Some(f) = fragment.filter(|f| !f.is_empty()) {
        url.push('#');
        url.push_str(f);
    }
    url
}

fn quote_plus(s: &str) -> String {
    s.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                (b as char).to_string()
            }
            b' ' => "+".into(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

fn unquote_plus(s: &str) -> String {
    let b = s.as_bytes();
    let hex = |c: u8| (c as char).to_digit(16);
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        match (
            b[i],
            b.get(i + 1).copied().and_then(hex),
            b.get(i + 2).copied().and_then(hex),
        ) {
            (b'+', _, _) => out.push(b' '),
            (b'%', Some(hi), Some(lo)) => {
                out.push((hi * 16 + lo) as u8);
                i += 2;
            }
            (c, _, _) => out.push(c),
        }
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn meta_map(v: &ThriftValue) -> BTreeMap<String, String> {
    let ThriftValue::Map(_, _, entries) = v else {
        return BTreeMap::new();
    };
    entries
        .iter()
        .filter_map(|(k, v)| Some((value_text(k)?, value_text(v)?)))
        .collect()
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}
