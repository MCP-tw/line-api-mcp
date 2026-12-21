#![allow(dead_code)]

use std::collections::VecDeque;
use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use line_android::config::AndroidConfig;
use line_android::session::{Clock, Params, RefreshRequired, Rpc, Session};
use line_android::talk::Talk;
use line_android::transport::{self, unwrap_result, NativeError, Response};
use line_core::thrift::{compact, MessageType, ThriftValue};
use line_store::{Store, Tokens};
use serde_json::{json, Map, Value};
use tempfile::TempDir;

pub const ME: &str = "u0123456789abcdef0123456789abcdef";
pub const NOW: f64 = 1_766_000_000.0;

#[derive(Debug, Clone, PartialEq)]
pub struct Sent {
    pub kind: &'static str,
    pub target: String,
    pub method: String,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl Sent {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k == name)
            .map(|(_, v)| v.as_str())
    }

    pub fn header_names(&self) -> Vec<&str> {
        self.headers.iter().map(|(k, _)| k.as_str()).collect()
    }

    pub fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap()
    }
}

pub enum Reply {
    Http(u16, Vec<(String, String)>, Vec<u8>),
    Thrift(Vec<u8>),
}

impl Reply {
    pub fn json(v: Value) -> Self {
        Self::Http(200, Vec::new(), serde_json::to_vec(&v).unwrap())
    }

    pub fn ok(result: Value) -> Self {
        Self::json(json!({"code": 0, "message": "success", "result": result}))
    }

    pub fn success(value: ThriftValue) -> Self {
        let mut w = compact::CompactWriter::new();
        w.write_message_begin("", MessageType::Reply, 1);
        w.write_struct_begin();
        w.write_field_begin(value.compact_type(), 0);
        w.write_value(&value);
        w.write_field_stop();
        Self::Thrift(w.into_bytes())
    }
}

#[derive(Default)]
pub struct Scripted {
    pub config: AndroidConfig,
    pub replies: Mutex<VecDeque<Reply>>,
    pub sent: Mutex<Vec<Sent>>,
}

impl Scripted {
    pub fn new(replies: Vec<Reply>) -> Arc<Self> {
        Arc::new(Self {
            replies: Mutex::new(replies.into()),
            ..Self::default()
        })
    }

    pub fn sent(&self) -> Vec<Sent> {
        self.sent.lock().unwrap().clone()
    }

    fn record(
        &self,
        kind: &'static str,
        target: &str,
        method: &str,
        headers: &[(&str, &str)],
        body: &[u8],
    ) -> Reply {
        self.sent.lock().unwrap().push(Sent {
            kind,
            target: target.to_string(),
            method: method.to_string(),
            headers: headers
                .iter()
                .map(|(k, v)| (k.to_string(), v.to_string()))
                .collect(),
            body: body.to_vec(),
        });
        self.replies
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| panic!("unexpected request {kind} {target} {method}"))
    }

    fn thrift(&self, path: &str, method: &str, headers: &[(&str, &str)], body: &[u8]) -> Vec<u8> {
        match self.record("thrift", path, method, headers, body) {
            Reply::Thrift(b) => b,
            Reply::Http(status, ..) => panic!("HTTP {status} reply for a thrift call"),
        }
    }

    fn rest(
        &self,
        kind: &'static str,
        url: &str,
        headers: &[(&str, &str)],
        body: &[u8],
    ) -> io::Result<Response> {
        match self.record(kind, url, "", headers, body) {
            Reply::Http(status, headers, content) => Ok(Response {
                status,
                headers,
                content,
            }),
            Reply::Thrift(_) => panic!("thrift reply for a REST call"),
        }
    }
}

impl Rpc for Scripted {
    fn config(&self) -> &AndroidConfig {
        &self.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        _timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        let body = self.thrift(
            path,
            method,
            headers,
            &compact::write_request(method, params, 1),
        );
        if body.is_empty() {
            return Ok(None);
        }
        let result = compact::read_response(&body)
            .map_err(|e| transport::Error::Native(NativeError::new(method, None, e.to_string())))?;
        Ok(unwrap_result(method, result)?)
    }

    fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        Ok(self.thrift(path, method, headers, body))
    }

    fn on_refresh_required(&self, _f: RefreshRequired) {}

    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        self.rest("get", url, headers, b"")
    }

    fn post_exact(
        &self,
        url: &str,
        body: &[u8],
        headers: &[(&str, &str)],
        _: Duration,
    ) -> io::Result<Response> {
        self.rest("post", url, headers, body)
    }
}

pub struct FixedClock;

impl Clock for FixedClock {
    fn now(&self) -> f64 {
        NOW
    }

    fn sleep(&self, _secs: f64) {}

    fn uniform(&self, low: f64, _high: f64) -> f64 {
        low
    }
}

pub struct Account {
    _dir: TempDir,
    pub path: PathBuf,
    pub store: Store,
    pub rpc: Arc<Scripted>,
}

impl Account {
    pub fn new(replies: Vec<Reply>) -> Self {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("line.db");
        let store = Store::open_with_key(&path, &[7; 32]).unwrap();
        Self {
            _dir: dir,
            path,
            store,
            rpc: Scripted::new(replies),
        }
    }

    pub fn session(&self) -> Session {
        let tokens = Tokens {
            mid: Some(ME.into()),
            auth_token: Some("TOKEN".into()),
            ..Tokens::default()
        };
        Session::new(self.store.clone(), self.rpc.clone(), tokens)
            .unwrap()
            .with_clock(Arc::new(FixedClock))
    }

    pub fn talk(&self) -> Talk {
        Talk::open(self.session()).unwrap()
    }

    pub fn seed_channels(&self, ids: &[&str]) {
        let local = self.store.local(ME);
        for id in ids {
            let token = json!({
                "channel_access_token": format!("CT-{id}"),
                "expiration": (NOW as i64 + 3600) * 1000,
            });
            local.put("channelTokens", id, Some(&token)).unwrap();
        }
        let mut profile = Map::new();
        profile.insert("regionCode".into(), "TW".into());
        local.save_profile(&profile).unwrap();
    }
}

pub fn legy_headers(channel: &str, extra: &[(&str, &str)]) -> Vec<(String, String)> {
    let config = AndroidConfig::default();
    let mut h: Vec<(String, String)> = [
        ("x-line-mid", ME.to_string()),
        ("user-agent", config.note_user_agent(None)),
        ("x-line-channeltoken", format!("CT-{channel}")),
        ("x-lsr", "TW".into()),
        ("content-type", "application/json; charset=UTF-8".into()),
        ("accept-encoding", "gzip".into()),
        ("x-line-bdbtemplateversion", "v1".into()),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_string(), v))
    .collect();
    h.extend(extra.iter().map(|(k, v)| (k.to_string(), v.to_string())));
    h.extend(
        [
            ("x-line-access", "TOKEN".to_string()),
            ("x-line-application", config.app_name()),
            ("x-lal", config.lal(None)),
            ("x-lpv", "1".into()),
        ]
        .map(|(k, v)| (k.to_string(), v)),
    );
    h
}
