use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::thread;
use std::time::Duration;

use line_core::thrift::ThriftValue;
use line_store::REFRESH_LEASE;
use serde_json::{Map, Value};

use super::{lock, Error, Result, Session};
use crate::config::TOKEN_REFRESH_PATH;
use crate::structs::convert_raw;
use crate::transport::{self, NativeError};

const INITIAL_MS: f64 = 1000.0;
const MAX_MS: f64 = 60000.0;
const MULTIPLIER: f64 = 1.5;
const JITTER: f64 = 0.1;
const IO_LIMIT: u32 = 3;
const STEP_ATTEMPTS: u32 = 4;
const INVALID_REQUEST: i64 = 1000;
const FORCED_WAIT: Duration = Duration::from_secs(60);
const LEASE_TTL: Duration = Duration::from_secs(30);
const LEASE_RENEW: Duration = Duration::from_secs(10);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SavedState {
    Same,
    Refreshed,
    Other,
}

struct Policy {
    initial: f64,
    max: f64,
    multiplier: f64,
    jitter: f64,
}

fn int_of(v: Option<&Value>) -> Option<i64> {
    match v? {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

fn token_struct(token: &str) -> [(i16, ThriftValue); 1] {
    [(
        1,
        ThriftValue::Struct(vec![(1, ThriftValue::String(token.to_string()))]),
    )]
}

fn field(fields: &[(i16, ThriftValue)], id: i16) -> Option<&ThriftValue> {
    fields.iter().rev().find(|(f, _)| *f == id).map(|(_, v)| v)
}

fn text(v: Option<&ThriftValue>) -> Option<String> {
    match v? {
        ThriftValue::String(s) => Some(s.clone()),
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        _ => None,
    }
    .filter(|s| !s.is_empty())
}

fn int(v: Option<&ThriftValue>) -> Option<i64> {
    match v? {
        ThriftValue::I64(n) => Some(*n),
        ThriftValue::I32(n) => Some(i64::from(*n)),
        ThriftValue::I16(n) => Some(i64::from(*n)),
        ThriftValue::Byte(n) => Some(i64::from(*n)),
        _ => None,
    }
}

fn opt(v: Option<i64>) -> Value {
    v.map_or(Value::Null, Value::from)
}

impl Session {
    pub fn saved_state(&self) -> Result<SavedState> {
        if !self.shared {
            return Ok(SavedState::Same);
        }
        let rec = self.store.tokens()?.unwrap_or_default();
        let access = lock(&self.auth).access_token.clone();
        Ok(match rec.auth_token.as_deref() {
            Some(t) if t == access => SavedState::Same,
            Some(t)
                if !t.is_empty()
                    && rec.mid.as_deref() == Some(self.mid.as_str())
                    && rec.login_at == self.login_at =>
            {
                SavedState::Refreshed
            }
            _ => SavedState::Other,
        })
    }

    pub fn adopt_saved_token(&self) -> Result<bool> {
        if !self.shared {
            return Ok(false);
        }
        let generation = self.store.token_generation()?;
        if generation == 0 || lock(&self.auth).generation == Some(generation) {
            return Ok(false);
        }
        let state = self.saved_state()?;
        lock(&self.auth).generation = Some(generation);
        if state != SavedState::Refreshed {
            return Ok(false);
        }
        let rec = self.store.tokens()?.unwrap_or_default();
        let mut a = lock(&self.auth);
        a.access_token = rec.auth_token.unwrap_or_default();
        if let Some(rt) = rec.refresh_token.filter(|t| !t.is_empty()) {
            a.refresh_token = Some(rt);
        }
        a.token_v3 = rec.token_v3;
        if let Some(saved_at) = rec.saved_at.filter(|&s| s != 0) {
            a.saved_at = Some(saved_at as f64);
        }
        a.backoff_ms = 0.0;
        a.retry_at = 0.0;
        a.requested_for = None;
        Ok(true)
    }

    pub(super) fn refresh_due(&self) -> bool {
        let a = lock(&self.auth);
        let now = self.clock.now();
        if a.refresh_token.is_none() || now < a.retry_at {
            return false;
        }
        let due = int_of(a.token_v3.get("tokenRefreshTimeEpochSec")).or_else(|| {
            let dur = int_of(a.token_v3.get("durationUntilRefreshInSec")).filter(|&d| d != 0)?;
            let saved = a.saved_at.filter(|&s| s != 0.0)?;
            Some(saved as i64 + dur)
        });
        due.is_some_and(|d| now >= d as f64)
    }

    pub(super) fn may_refresh(&self) -> bool {
        let a = lock(&self.auth);
        a.refresh_token.is_some() && self.clock.now() >= a.retry_at
    }

    pub(super) fn after_request(&self, due: bool) -> Result<()> {
        let requested = {
            let mut a = lock(&self.auth);
            let requested = a.requested_for.take();
            requested.is_some_and(|r| r == a.access_token)
                && a.refresh_token.is_some()
                && self.clock.now() >= a.retry_at
        };
        if due || requested {
            self.scheduled_refresh()?;
        }
        Ok(())
    }

    fn policy(&self) -> Policy {
        let a = lock(&self.auth);
        let p = a
            .token_v3
            .get("refreshApiRetryPolicy")
            .and_then(Value::as_object);
        let get = |k: &str| p.and_then(|p| p.get(k)).and_then(Value::as_f64);
        let num = |k: &str, default: f64| get(k).filter(|&v| v > 0.0).unwrap_or(default);
        Policy {
            initial: num("initialDelayInMillis", INITIAL_MS),
            max: num("maxDelayInMillis", MAX_MS),
            multiplier: num("multiplier", MULTIPLIER),
            jitter: get("jitterRate")
                .filter(|j| (0.0..1.0).contains(j))
                .unwrap_or(JITTER),
        }
    }

    fn backoff_ms(&self, prev_ms: f64) -> f64 {
        let p = self.policy();
        ((prev_ms * p.multiplier).trunc().max(p.initial)).min(p.max)
    }

    fn jittered_s(&self, ms: f64) -> f64 {
        let j = self.policy().jitter;
        ms * self.clock.uniform(1.0 - j, 1.0 + j) / 1000.0
    }

    fn with_retry<T>(
        &self,
        held: &AtomicBool,
        report: bool,
        f: impl Fn() -> transport::Result<T>,
    ) -> Result<Option<T>> {
        let (mut prev, mut io, mut attempt) = (0.0, 0, 1);
        loop {
            if !held.load(Ordering::SeqCst) {
                return Err(Error::RefreshBusy(NativeError::new(
                    "refresh",
                    None,
                    "lost the refresh lease to another process",
                )));
            }
            let err: Error = match f() {
                Ok(v) => return Ok(Some(v)),
                Err(transport::Error::Native(e)) => {
                    if e.declared && e.code == Some(INVALID_REQUEST) {
                        if report {
                            return Ok(None);
                        }
                        self.drop_refresh_token()?;
                        return Err(e.into());
                    }
                    if e.local {
                        io += 1;
                        if io > IO_LIMIT {
                            return Err(e.into());
                        }
                    }
                    e.into()
                }
                Err(transport::Error::Io(e)) => {
                    io += 1;
                    if io > IO_LIMIT {
                        return Err(e.into());
                    }
                    e.into()
                }
                Err(e) => return Err(e.into()),
            };
            if attempt >= STEP_ATTEMPTS {
                return Err(err);
            }
            attempt += 1;
            prev = self.backoff_ms(prev);
            self.clock.sleep(self.jittered_s(prev));
        }
    }

    fn drop_refresh_token(&self) -> Result<()> {
        let bad = {
            let mut a = lock(&self.auth);
            let bad = a.refresh_token.take().map_or(Value::Null, Value::String);
            a.token_v3.insert("refreshInvalidFor".into(), bad.clone());
            bad
        };
        let mut update = Map::new();
        update.insert("refreshInvalidFor".into(), bad);
        self.store.save_token_v3(&update, None)?;
        Ok(())
    }

    fn report_token(&self, token: &str) -> transport::Result<Option<ThriftValue>> {
        self.rpc.call(
            TOKEN_REFRESH_PATH,
            "reportRefreshedAccessToken",
            &token_struct(token),
            &[("x-line-access", token)],
            None,
        )
    }

    pub fn renew_token(&self, wait: Duration) -> Result<()> {
        self.require_refresh_token()?;
        let _guard = lock(&self.refreshing);
        self.renew(wait)
    }

    fn require_refresh_token(&self) -> Result<()> {
        if lock(&self.auth).refresh_token.is_none() {
            return Err(
                NativeError::new("refresh", None, "no usable refresh token; log in again").into(),
            );
        }
        Ok(())
    }

    fn renew(&self, wait: Duration) -> Result<()> {
        let held = AtomicBool::new(true);
        if !self.shared {
            return self.refresh_token_pair(&held);
        }
        let lease = self
            .store
            .lease(REFRESH_LEASE, LEASE_TTL, wait)?
            .ok_or_else(|| {
                Error::RefreshBusy(NativeError::new(
                    "refresh",
                    None,
                    "another process is refreshing the token",
                ))
            })?;
        let (done, stop) = mpsc::channel::<()>();
        let holding = &held;
        thread::scope(|s| {
            s.spawn(move || {
                while let Err(RecvTimeoutError::Timeout) = stop.recv_timeout(LEASE_RENEW) {
                    if !lease.renew().unwrap_or(false) {
                        holding.store(false, Ordering::SeqCst);
                        break;
                    }
                }
            });
            let result = self.refresh_token_pair(&held);
            drop(done);
            result
        })
    }

    fn refresh_token_pair(&self, held: &AtomicBool) -> Result<()> {
        if self.adopt_saved_token()? {
            return Ok(());
        }
        if self.saved_state()? == SavedState::Other {
            return Err(NativeError::new(
                "refresh",
                None,
                "logged out or logged in again by another process",
            )
            .into());
        }
        let (old, refresh_token) = {
            let a = lock(&self.auth);
            (
                a.access_token.clone(),
                a.refresh_token.clone().unwrap_or_default(),
            )
        };
        self.with_retry(held, true, || self.report_token(&old))?;
        let res = self
            .with_retry(held, false, || {
                self.rpc.call(
                    TOKEN_REFRESH_PATH,
                    "refresh",
                    &token_struct(&refresh_token),
                    &[("x-line-access", &old)],
                    None,
                )
            })?
            .flatten();
        let fields = match res {
            Some(ThriftValue::Struct(fields)) => fields,
            _ => Vec::new(),
        };
        let access = text(field(&fields, 1)).ok_or_else(|| {
            NativeError::new("refresh", None, "no accessToken in refresh response")
        })?;
        let duration = int(field(&fields, 2));
        let now = self.clock.now() as i64;
        let token_v3 = {
            let mut a = lock(&self.auth);
            a.access_token = access.clone();
            if let Some(rt) = text(field(&fields, 5)) {
                a.refresh_token = Some(rt);
            }
            let refresh = a.refresh_token.clone().map_or(Value::Null, Value::String);
            let update = [
                ("accessToken", Value::String(access.clone())),
                ("refreshToken", refresh),
                ("durationUntilRefreshInSec", opt(duration)),
                ("tokenIssueTimeEpochSec", opt(int(field(&fields, 4)))),
                (
                    "tokenRefreshTimeEpochSec",
                    opt(duration.filter(|&d| d != 0).map(|d| now + d)),
                ),
            ];
            for (k, v) in update {
                a.token_v3.insert(k.into(), v);
            }
            if let Some(ThriftValue::Struct(p)) =
                field(&fields, 3).filter(|p| *p != &ThriftValue::Struct(Vec::new()))
            {
                let get = |id| field(p, id).map_or(Value::Null, convert_raw);
                let policy = Map::from_iter([
                    ("initialDelayInMillis".to_string(), get(1)),
                    ("maxDelayInMillis".to_string(), get(2)),
                    ("multiplier".to_string(), get(3)),
                    ("jitterRate".to_string(), get(4)),
                ]);
                a.token_v3
                    .insert("refreshApiRetryPolicy".into(), Value::Object(policy));
            }
            a.token_v3.clone()
        };
        self.store.save_token_v3(&token_v3, None)?;
        match self.report_token(&access) {
            Ok(_) | Err(transport::Error::Native(_) | transport::Error::Io(_)) => Ok(()),
            Err(e) => Err(e.into()),
        }
    }

    fn back_off(&self) {
        let prev = lock(&self.auth).backoff_ms;
        let backoff = self.backoff_ms(prev);
        let retry_at = self.clock.now() + self.jittered_s(backoff);
        let mut a = lock(&self.auth);
        a.backoff_ms = backoff;
        a.retry_at = retry_at;
    }

    fn reset_backoff(&self) {
        let mut a = lock(&self.auth);
        a.backoff_ms = 0.0;
        a.retry_at = 0.0;
    }

    pub fn forced_refresh(&self) -> Result<()> {
        lock(&self.auth).requested_for = None;
        match self.renew_token(FORCED_WAIT) {
            Ok(()) => {
                self.reset_backoff();
                Ok(())
            }
            Err(e) => {
                if e.is_request_failure() {
                    self.back_off();
                }
                Err(e)
            }
        }
    }

    fn scheduled_refresh(&self) -> Result<()> {
        let Ok(_guard) = self.refreshing.try_lock() else {
            return Ok(());
        };
        match self
            .require_refresh_token()
            .and_then(|()| self.renew(Duration::ZERO))
        {
            Ok(()) => self.reset_backoff(),
            Err(Error::RefreshBusy(_)) => {}
            Err(e) if e.is_request_failure() => self.back_off(),
            Err(e) => return Err(e),
        }
        Ok(())
    }
}
