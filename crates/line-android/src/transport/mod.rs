pub mod h2;
pub mod hpack;
pub mod http1;
mod huffman;
pub mod wire;

use std::collections::HashMap;
use std::fmt;
use std::io;
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};

use line_core::thrift::{compact, Fields, ThriftError, ThriftValue};
use thiserror::Error;

use crate::config::{AndroidTabletDevice, SQR_LP_PATH};
use h2::H2Client;

pub const READ_TIMEOUT: Duration = Duration::from_secs(20);
pub const DEFAULT_CALL_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Debug, Clone, PartialEq)]
pub struct Response {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub content: Vec<u8>,
}

impl Response {
    fn from_h2(status: u16, headers: Vec<(String, String)>, content: Vec<u8>) -> Self {
        let mut unique: Vec<(String, String)> = Vec::new();
        for (k, v) in headers.into_iter().filter(|(k, _)| !k.starts_with(':')) {
            match unique.iter_mut().find(|(n, _)| *n == k) {
                Some(entry) => entry.1 = v,
                None => unique.push((k, v)),
            }
        }
        Self {
            status,
            headers: unique,
            content,
        }
    }

    pub fn header(&self, name: &str) -> Option<String> {
        let values: Vec<&str> = self
            .headers
            .iter()
            .filter(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
            .collect();
        (!values.is_empty()).then(|| values.join(", "))
    }

    pub fn text(&self) -> String {
        String::from_utf8_lossy(&self.content).into_owned()
    }
}

pub struct Url {
    pub scheme: String,
    pub host: String,
    pub port: Option<u16>,
    pub target: String,
}

pub fn split_url(url: &str) -> io::Result<Url> {
    let bad = || io::Error::new(io::ErrorKind::InvalidInput, format!("bad url: {url}"));
    let (scheme, rest) = url.split_once("://").ok_or_else(bad)?;
    let rest = rest.split('#').next().unwrap_or_default();
    let split = rest.find(['/', '?']).unwrap_or(rest.len());
    let (netloc, target) = rest.split_at(split);
    let hostport = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let (host, port) = match hostport.rsplit_once(':') {
        Some((h, p)) if !p.contains(']') => (
            h,
            if p.is_empty() {
                None
            } else {
                Some(p.parse().map_err(|_| bad())?)
            },
        ),
        _ => (hostport, None),
    };
    let host = host
        .trim_start_matches('[')
        .trim_end_matches(']')
        .to_ascii_lowercase();
    if host.is_empty() {
        return Err(bad());
    }
    Ok(Url {
        scheme: scheme.to_ascii_lowercase(),
        host,
        port,
        target: target.to_string(),
    })
}

#[derive(Debug, Clone, PartialEq)]
pub struct NativeError {
    pub method: String,
    pub code: Option<i64>,
    pub message: String,
    pub status: Option<i64>,
    pub declared: bool,
    pub local: bool,
    pub result_field: Option<i16>,
    pub raw: Option<Fields>,
}

impl NativeError {
    pub fn new(method: &str, code: Option<i64>, message: impl Into<String>) -> Self {
        Self {
            method: method.to_string(),
            code,
            message: message.into(),
            status: None,
            declared: false,
            local: false,
            result_field: None,
            raw: None,
        }
    }

    pub fn http(method: &str, message: impl Into<String>, status: i64) -> Self {
        Self {
            status: Some(status),
            ..Self::new(method, None, message)
        }
    }
}

impl fmt::Display for NativeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let code = self.code.map_or("None".to_string(), |c| c.to_string());
        write!(
            f,
            "{}",
            format!("{}: code={code} {}", self.method, self.message).trim()
        )?;
        match self.status {
            Some(status) if status != 0 => write!(f, " (HTTP {status})"),
            _ => Ok(()),
        }
    }
}

impl std::error::Error for NativeError {}

#[derive(Debug, Error)]
pub enum Error {
    #[error(transparent)]
    Native(#[from] NativeError),
    #[error(transparent)]
    Io(#[from] io::Error),
    #[error(transparent)]
    Thrift(ThriftError),
}

impl Error {
    pub fn is_timeout(&self) -> bool {
        matches!(self, Self::Io(e) if e.kind() == io::ErrorKind::TimedOut)
    }
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

fn py_bytes_repr(s: &str) -> String {
    let bytes = s.as_bytes();
    let quote = if bytes.contains(&b'\'') && !bytes.contains(&b'"') {
        '"'
    } else {
        '\''
    };
    let mut out = format!("b{quote}");
    for &b in bytes {
        match b {
            b'\\' => out.push_str("\\\\"),
            b'\t' => out.push_str("\\t"),
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            _ if b as char == quote => {
                out.push('\\');
                out.push(quote);
            }
            0x20..=0x7e => out.push(b as char),
            _ => out.push_str(&format!("\\x{b:02x}")),
        }
    }
    out.push(quote);
    out
}

fn py_str(v: &ThriftValue) -> String {
    match v {
        ThriftValue::Bool(true) => "True".into(),
        ThriftValue::Bool(false) => "False".into(),
        ThriftValue::Byte(n) => n.to_string(),
        ThriftValue::I16(n) => n.to_string(),
        ThriftValue::I32(n) => n.to_string(),
        ThriftValue::I64(n) => n.to_string(),
        ThriftValue::Double(n) => format!("{n:?}"),
        ThriftValue::String(s) => s.clone(),
        ThriftValue::Binary(b) => py_bytes_repr(&String::from_utf8_lossy(b)),
        other => format!("{other:?}"),
    }
}

fn as_int(v: &ThriftValue) -> Option<i64> {
    match v {
        ThriftValue::Byte(n) => Some(*n as i64),
        ThriftValue::I16(n) => Some(*n as i64),
        ThriftValue::I32(n) => Some(*n as i64),
        ThriftValue::I64(n) => Some(*n),
        _ => None,
    }
}

fn as_text(v: &ThriftValue) -> String {
    match v {
        ThriftValue::Binary(b) => String::from_utf8_lossy(b).into_owned(),
        other => py_str(other),
    }
}

fn last(fields: &Fields, id: i16) -> Option<&ThriftValue> {
    fields
        .iter()
        .rev()
        .find(|(fid, _)| *fid == id)
        .map(|(_, v)| v)
}

pub fn unwrap_result(method: &str, result: Fields) -> Result<Option<ThriftValue>, NativeError> {
    if let Some(v) = last(&result, 0) {
        return Ok(Some(v.clone()));
    }
    let Some((fid, _)) = result.first() else {
        return Ok(None);
    };
    let fid = *fid;
    match last(&result, fid).expect("field present") {
        ThriftValue::Struct(exc) => {
            let code = last(exc, 1).and_then(as_int);
            let message = last(exc, 2).map(as_text).unwrap_or_default();
            Err(NativeError {
                declared: true,
                result_field: Some(fid),
                raw: Some(exc.clone()),
                ..NativeError::new(method, code, message)
            })
        }
        other => Err(NativeError {
            declared: true,
            ..NativeError::new(method, Some(fid as i64), py_str(other))
        }),
    }
}

fn py_int(v: Option<String>) -> Option<i64> {
    let v = v?;
    let s = v.trim();
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse().ok()
}

type RefreshRequired = Arc<dyn Fn(Option<&str>) + Send + Sync>;

pub struct Transport {
    pub device: AndroidTabletDevice,
    pub host: String,
    pub client: H2Client,
    blocked_until: Mutex<HashMap<String, Instant>>,
    on_refresh_required: RwLock<Option<RefreshRequired>>,
}

impl Transport {
    pub fn new(device: AndroidTabletDevice) -> Self {
        let headers = device
            .headers()
            .into_iter()
            .filter(|(k, _)| !matches!(*k, "accept" | "connection"))
            .map(|(k, v)| (k.to_string(), v))
            .collect();
        Self::with_client(device, H2Client::new(headers))
    }

    pub fn with_client(device: AndroidTabletDevice, client: H2Client) -> Self {
        let host = device.host().trim_end_matches('/').to_string();
        Self {
            device,
            host,
            client,
            blocked_until: Mutex::new(HashMap::new()),
            on_refresh_required: RwLock::new(None),
        }
    }

    pub fn set_on_refresh_required(&self, f: impl Fn(Option<&str>) + Send + Sync + 'static) {
        *self.on_refresh_required.write().unwrap() = Some(Arc::new(f));
    }

    pub fn read_timeout(path: &str, timeout: Option<Duration>) -> Duration {
        if path == SQR_LP_PATH {
            timeout.unwrap_or(DEFAULT_CALL_TIMEOUT)
        } else {
            READ_TIMEOUT
        }
    }

    pub fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> Result<Option<ThriftValue>> {
        let body = compact::write_request(method, params, AndroidTabletDevice::THRIFT_SEQID);
        let content = self.post(path, method, &body, headers, timeout)?;
        if content.is_empty() {
            return Ok(None);
        }
        let result = compact::read_response(&content).map_err(|e| match e {
            ThriftError::Exception { message, code } => {
                let message = if message.is_empty() {
                    message
                } else {
                    py_bytes_repr(&message)
                };
                Error::Native(NativeError::new(method, Some(code), message))
            }
            other => Error::Thrift(other),
        })?;
        Ok(unwrap_result(method, result)?)
    }

    pub fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> Result<Vec<u8>> {
        self.post(path, method, body, headers, timeout)
    }

    fn post(
        &self,
        path: &str,
        method: &str,
        body: &[u8],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> Result<Vec<u8>> {
        {
            let mut blocked = self.blocked_until.lock().unwrap();
            if let Some(&until) = blocked.get(path) {
                if Instant::now() < until {
                    let message = format!("{path} refused until retry-after ends");
                    return Err(NativeError {
                        local: true,
                        ..NativeError::http(method, message, 503)
                    }
                    .into());
                }
                blocked.remove(path);
            }
        }
        let mut sent: Vec<(&str, &str)> = Vec::with_capacity(headers.len());
        let mut token = None;
        for &(k, v) in headers {
            if k.eq_ignore_ascii_case("x-line-access") {
                token = Some(v);
            } else {
                sent.push((k, v));
            }
        }
        if let Some(t) = token {
            sent.push(("x-line-access", t));
        }
        let url = format!("{}{path}", self.host);
        let r = self
            .client
            .post(&url, body, &sent, Some(Self::read_timeout(path, timeout)))?;
        let mut status = r.status as i64;
        if status == 503 {
            if let Some(secs) = py_int(r.header("retry-after")).filter(|&s| s > 0) {
                let until = Instant::now() + Duration::from_secs(secs as u64);
                self.blocked_until
                    .lock()
                    .unwrap()
                    .insert(path.to_string(), until);
                return Err(NativeError::http(
                    method,
                    format!("{path} refused for {secs} s (retry-after)"),
                    503,
                )
                .into());
            }
        }
        if r.header("x-line-access-refresh-required").is_some() {
            let callback = self.on_refresh_required.read().unwrap().clone();
            if let Some(f) = callback {
                f(token);
            }
        }
        if status == 200 {
            if let Some(lc) = py_int(r.header("x-lc")) {
                status = lc;
            }
        }
        if status != 200 {
            let message = if r.content.is_empty() {
                String::new()
            } else {
                r.text().chars().take(200).collect()
            };
            return Err(NativeError::http(method, message, status).into());
        }
        Ok(r.content)
    }

    pub fn close(&self) {
        self.client.close();
    }
}
