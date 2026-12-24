mod refresh;
mod settings;
mod startup;

use std::io;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, RwLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use line_core::thrift::ThriftValue;
use line_store::{AccountConfig, Store, Tokens};
use serde_json::{Map, Value};
use thiserror::Error;

use crate::compact::{self, CompactError, CompactReply};
use crate::config::{AndroidConfig, TALK_PATH};
use crate::transport::{self, NativeError, Response, Transport, READ_TIMEOUT};

pub use refresh::SavedState;
pub use settings::{bulk_setting_chunks, Configurations, BULK_SETTING_KEYS};
pub use startup::{reset_startup, PostLogin};

pub const SYNC_REASON_UNKNOWN: i32 = 1;
pub const SYNC_REASON_INITIALIZATION: i32 = 2;
pub const SYNC_REASON_FULL_SYNC: i32 = 4;
pub const SYNC_REASON_USER_INITIATED: i32 = 8;
pub const FORCE_LOGOUT_CODES: [i64; 3] = [1, 7, 8];
const MUST_REFRESH_V3_TOKEN: i64 = 119;

#[derive(Debug, Error)]
pub enum Error {
    #[error(transparent)]
    Call(#[from] transport::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    Compact(#[from] CompactError),
    #[error("{0}")]
    RefreshBusy(NativeError),
    #[error("Not logged in")]
    NotLoggedIn,
    #[error("LINE for Android needs the account's mid (saved at login); log in again")]
    NoMid,
}

impl From<NativeError> for Error {
    fn from(e: NativeError) -> Self {
        Self::Call(transport::Error::Native(e))
    }
}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Self::Call(transport::Error::Io(e))
    }
}

impl Error {
    pub fn native(&self) -> Option<&NativeError> {
        match self {
            Self::Call(transport::Error::Native(e)) | Self::RefreshBusy(e) => Some(e),
            _ => None,
        }
    }

    pub fn is_request_failure(&self) -> bool {
        matches!(
            self,
            Self::Call(transport::Error::Native(_) | transport::Error::Io(_))
                | Self::RefreshBusy(_)
        )
    }
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

pub type Params = [(i16, ThriftValue)];

pub type RefreshRequired = Box<dyn Fn(Option<&str>) + Send + Sync>;

pub trait Rpc: Send + Sync {
    fn config(&self) -> &AndroidConfig;

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>>;

    fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>>;

    fn on_refresh_required(&self, f: RefreshRequired);

    fn get(&self, _url: &str, _headers: &[(&str, &str)]) -> io::Result<Response> {
        Err(io::ErrorKind::Unsupported.into())
    }

    fn get_with_timeout(
        &self,
        url: &str,
        headers: &[(&str, &str)],
        _timeout: Duration,
    ) -> io::Result<Response> {
        self.get(url, headers)
    }

    fn post_exact(
        &self,
        _url: &str,
        _body: &[u8],
        _headers: &[(&str, &str)],
        _timeout: Duration,
    ) -> io::Result<Response> {
        Err(io::ErrorKind::Unsupported.into())
    }
}

impl Rpc for Transport {
    fn config(&self) -> &AndroidConfig {
        &self.device.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        Transport::call(self, path, method, params, headers, timeout)
    }

    fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        Transport::call_raw(self, path, body, method, headers, None)
    }

    fn on_refresh_required(&self, f: RefreshRequired) {
        self.set_on_refresh_required(f);
    }

    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        self.client.get(url, headers, Some(READ_TIMEOUT))
    }

    fn get_with_timeout(
        &self,
        url: &str,
        headers: &[(&str, &str)],
        timeout: Duration,
    ) -> io::Result<Response> {
        self.client.get(url, headers, Some(timeout))
    }

    fn post_exact(
        &self,
        url: &str,
        body: &[u8],
        headers: &[(&str, &str)],
        timeout: Duration,
    ) -> io::Result<Response> {
        self.client.post_exact(url, body, headers, Some(timeout))
    }
}

pub trait Clock: Send + Sync {
    fn now(&self) -> f64;
    fn sleep(&self, secs: f64);
    fn uniform(&self, low: f64, high: f64) -> f64;
}

pub struct SystemClock;

impl Clock for SystemClock {
    fn now(&self) -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0.0, |d| d.as_secs_f64())
    }

    fn sleep(&self, secs: f64) {
        std::thread::sleep(Duration::from_secs_f64(secs.max(0.0)));
    }

    fn uniform(&self, low: f64, high: f64) -> f64 {
        let mut raw = [0u8; 8];
        getrandom::fill(&mut raw).expect("OS random source");
        let unit = (u64::from_le_bytes(raw) >> 11) as f64 / (1u64 << 53) as f64;
        low + (high - low) * unit
    }
}

pub trait E2ee: Send + Sync {
    fn own_key_usable(&self) -> bool;
}

struct Auth {
    access_token: String,
    refresh_token: Option<String>,
    token_v3: Map<String, Value>,
    saved_at: Option<f64>,
    generation: Option<i64>,
    requested_for: Option<String>,
    backoff_ms: f64,
    retry_at: f64,
}

pub struct Session {
    store: Store,
    rpc: Arc<dyn Rpc>,
    clock: Arc<dyn Clock>,
    mid: String,
    shared: bool,
    login_at: Option<f64>,
    auth: Arc<Mutex<Auth>>,
    config: Mutex<AccountConfig>,
    refreshing: Mutex<()>,
    wiped: AtomicBool,
    profile_region_code: Mutex<Option<String>>,
    e2ee: RwLock<Option<Arc<dyn E2ee>>>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

fn non_empty(s: Option<String>) -> Option<String> {
    s.filter(|s| !s.is_empty())
}

impl Session {
    pub fn open(store: Store, rpc: Arc<dyn Rpc>) -> Result<Self> {
        let tokens = store
            .tokens()?
            .filter(|t| t.auth_token.as_deref().is_some_and(|a| !a.is_empty()))
            .ok_or(Error::NotLoggedIn)?;
        Self::new(store, rpc, tokens)
    }

    pub fn new(store: Store, rpc: Arc<dyn Rpc>, tokens: Tokens) -> Result<Self> {
        let mid = non_empty(tokens.mid).ok_or(Error::NoMid)?;
        let access_token = tokens.auth_token.unwrap_or_default();
        let mut token_v3 = tokens.token_v3;
        let v3_refresh = token_v3
            .get("refreshToken")
            .and_then(Value::as_str)
            .map(String::from);
        let mut refresh_token = non_empty(tokens.refresh_token).or_else(|| non_empty(v3_refresh));
        if refresh_token.is_some()
            && token_v3.get("refreshInvalidFor").and_then(Value::as_str) == refresh_token.as_deref()
        {
            refresh_token = None;
            token_v3.remove("refreshToken");
        }
        let saved = store.tokens()?;
        let shared = !access_token.is_empty()
            && saved.as_ref().and_then(|t| t.auth_token.as_deref()) == Some(access_token.as_str());
        let login_at = saved.and_then(|t| t.login_at);
        let auth = Arc::new(Mutex::new(Auth {
            access_token,
            refresh_token,
            token_v3,
            saved_at: tokens.saved_at.map(|s| s as f64),
            generation: None,
            requested_for: None,
            backoff_ms: 0.0,
            retry_at: 0.0,
        }));
        let requested = Arc::clone(&auth);
        rpc.on_refresh_required(Box::new(move |sent| {
            let mut a = lock(&requested);
            if let Some(sent) = sent.filter(|s| !s.is_empty() && *s == a.access_token) {
                a.requested_for = Some(sent.to_string());
            }
        }));
        Ok(Self {
            config: Mutex::new(store.config(&mid)?),
            store,
            rpc,
            clock: Arc::new(SystemClock),
            mid,
            shared,
            login_at,
            auth,
            refreshing: Mutex::new(()),
            wiped: AtomicBool::new(false),
            profile_region_code: Mutex::new(None),
            e2ee: RwLock::new(None),
        })
    }

    pub fn with_clock(mut self, clock: Arc<dyn Clock>) -> Self {
        self.clock = clock;
        self
    }

    pub fn set_e2ee(&self, e2ee: Option<Arc<dyn E2ee>>) {
        *self.e2ee.write().unwrap_or_else(PoisonError::into_inner) = e2ee;
    }

    pub fn mid(&self) -> &str {
        &self.mid
    }

    pub fn login_id(&self) -> String {
        format!("{}:{}", self.mid, self.login_at.unwrap_or_default())
    }

    pub fn now(&self) -> f64 {
        self.clock.now()
    }

    pub fn store(&self) -> &Store {
        &self.store
    }

    pub fn rpc(&self) -> &dyn Rpc {
        self.rpc.as_ref()
    }

    pub fn access_token(&self) -> String {
        lock(&self.auth).access_token.clone()
    }

    pub fn refresh_token(&self) -> Option<String> {
        lock(&self.auth).refresh_token.clone()
    }

    pub fn config(&self) -> MutexGuard<'_, AccountConfig> {
        lock(&self.config)
    }

    pub fn profile_region_code(&self) -> Option<String> {
        lock(&self.profile_region_code).clone()
    }

    pub fn e2ee_send_enabled(&self) -> Result<bool> {
        let keys = self
            .e2ee
            .read()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
            .is_some_and(|e| e.own_key_usable());
        Ok(keys && self.config().e2ee_send_enabled()?)
    }

    pub fn next_local_message_id(&self) -> Result<i64> {
        Ok(self.store.counters(&self.mid).chat_history_id()?)
    }

    pub fn req_seq(&self) -> Result<i64> {
        Ok(self.store.counters(&self.mid).req_seq()?)
    }

    pub fn call(&self, method: &str, params: &Params) -> Result<Option<ThriftValue>> {
        self.call_path(TALK_PATH, method, params)
    }

    pub fn call_path(
        &self,
        path: &str,
        method: &str,
        params: &Params,
    ) -> Result<Option<ThriftValue>> {
        self.adopt_saved_token()?;
        let due = self.refresh_due();
        match self.send(path, method, params) {
            Err(transport::Error::Native(e))
                if e.code == Some(MUST_REFRESH_V3_TOKEN) && self.may_refresh() =>
            {
                self.forced_refresh()?;
                self.adopt_saved_token()?;
                self.finish(path, self.send(path, method, params), false)
            }
            res => self.finish(path, res, due),
        }
    }

    fn send(
        &self,
        path: &str,
        method: &str,
        params: &Params,
    ) -> transport::Result<Option<ThriftValue>> {
        let token = self.access_token();
        self.rpc
            .call(path, method, params, &[("x-line-access", &token)], None)
    }

    fn finish<T>(&self, path: &str, res: transport::Result<T>, due: bool) -> Result<T> {
        match res {
            Ok(v) => {
                self.after_request(due)?;
                Ok(v)
            }
            Err(transport::Error::Native(e)) => {
                self.after_request(false)?;
                if path == TALK_PATH {
                    self.maybe_force_logout(&e);
                }
                Err(e.into())
            }
            Err(e) => Err(e.into()),
        }
    }

    pub fn send_compact(&self, path: &str, body: &[u8], seq: i64) -> Result<(String, i64)> {
        self.send_compact_inner(path, body, seq, false)
    }

    fn send_compact_inner(
        &self,
        path: &str,
        body: &[u8],
        seq: i64,
        retried: bool,
    ) -> Result<(String, i64)> {
        let due = !retried && self.refresh_due();
        let token = self.access_token();
        let seq_text = seq.to_string();
        let headers = [
            ("x-line-access", token.as_str()),
            ("x-lai", seq_text.as_str()),
        ];
        let data = match self.rpc.call_raw(path, body, "sendMessage", &headers) {
            Ok(data) => data,
            Err(transport::Error::Native(e)) => {
                self.after_request(false)?;
                return Err(e.into());
            }
            Err(e) => return Err(e.into()),
        };
        match compact::parse_reply(&data)? {
            CompactReply::Ok { id, created_time } => {
                self.after_request(due)?;
                Ok((id, created_time))
            }
            CompactReply::Err { code } => {
                if i64::from(code) == MUST_REFRESH_V3_TOKEN && !retried && self.may_refresh() {
                    self.forced_refresh()?;
                    return self.send_compact_inner(path, body, seq, true);
                }
                self.after_request(false)?;
                let err = NativeError {
                    declared: true,
                    ..NativeError::new(
                        "sendMessage",
                        Some(code.into()),
                        "sendMessage(compact protocol) failed.",
                    )
                };
                self.maybe_force_logout(&err);
                Err(err.into())
            }
        }
    }

    pub fn maybe_force_logout(&self, e: &NativeError) {
        if !matches!(self.saved_state(), Ok(SavedState::Same)) {
            return;
        }
        if e.code.is_some_and(|c| FORCE_LOGOUT_CODES.contains(&c))
            && !self.wiped.swap(true, Ordering::SeqCst)
        {
            let _ = self.store.wipe_account(&self.mid);
        }
    }
}
