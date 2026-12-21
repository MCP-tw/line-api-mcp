use std::io;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use line_core::thrift::ThriftValue;
use line_store::ObsTable;
use serde::Serialize;
use serde_json::{Map, Value};

use super::download::Cache;
use super::obs::{self, Identity, Relay};
use super::os::{self, MediaBackend};
use super::MediaError;
use crate::session::{Clock, Session, SystemClock};
use crate::transport::http1::Http1Client;
use crate::transport::Response;

pub(super) type Result<T, E = MediaError> = std::result::Result<T, E>;
pub(super) type Pairs = Vec<(String, String)>;
pub(super) type CacheKey = (String, String);
type Row = Map<String, Value>;

const HTTP_TIMEOUT: Duration = Duration::from_secs(120);

pub struct MessageRequest<'a> {
    pub to: &'a str,
    pub content_type: i32,
    pub metadata: Pairs,
    pub seq: i64,
    pub forward_from: Option<&'a str>,
}

pub trait Messenger {
    fn send_encrypted(&self, request: MessageRequest<'_>) -> Result<Value>;
    fn v2_refusal(&self, to: &str, content_type: i32) -> Option<String>;
}

#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct Sent {
    pub id: Option<String>,
    pub flow: i32,
    pub content_type: i32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub local_id: Option<i64>,
    #[serde(rename = "createdTime", skip_serializing_if = "Option::is_none")]
    pub created_time: Option<Value>,
    #[serde(rename = "contentMetadata")]
    pub content_metadata: Map<String, Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub oid: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub gid: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub copied: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub obs_hash: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub duration_ms: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub size: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub preview_px: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub density_dpi: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub local_message: Option<Value>,
    pub notes: Vec<String>,
}

pub(super) enum Copy<T> {
    Done(T),
    Fallback(String),
}

type Random = Arc<dyn Fn(&mut [u8]) + Send + Sync>;

pub struct Media {
    pub(super) session: Arc<Session>,
    http: Http1Client,
    pub(super) backend: &'static dyn MediaBackend,
    pub(super) clock: Arc<dyn Clock>,
    random: Random,
    token: Mutex<Option<(String, Option<f64>)>>,
    pub(super) cache: Mutex<Cache>,
}

pub(super) fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

pub(super) fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
    }
}

pub(super) fn text(v: Option<&Value>) -> Option<String> {
    match v? {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        other => Some(other.to_string()),
    }
}

pub(super) fn pair(k: &str, v: impl Into<String>) -> (String, String) {
    (k.to_string(), v.into())
}

impl Media {
    pub fn new(session: Arc<Session>) -> Self {
        Self {
            session,
            http: Http1Client::new(HTTP_TIMEOUT),
            backend: os::system(),
            clock: Arc::new(SystemClock),
            random: Arc::new(|buf| getrandom::fill(buf).expect("OS random source")),
            token: Mutex::new(None),
            cache: Mutex::new(Cache::default()),
        }
    }

    pub fn with_http(mut self, http: Http1Client) -> Self {
        self.http = http;
        self
    }

    pub fn with_backend(mut self, backend: &'static dyn MediaBackend) -> Self {
        self.backend = backend;
        self
    }

    pub fn with_clock(mut self, clock: Arc<dyn Clock>) -> Self {
        self.clock = clock;
        self
    }

    pub fn with_random(mut self, random: impl Fn(&mut [u8]) + Send + Sync + 'static) -> Self {
        self.random = Arc::new(random);
        self
    }

    pub fn session(&self) -> &Session {
        &self.session
    }

    pub(super) fn key_material(&self) -> String {
        let mut key = [0u8; 32];
        (self.random)(&mut key);
        BASE64.encode(key)
    }

    pub(super) fn uuid(&self) -> uuid::Uuid {
        let mut bytes = [0u8; 16];
        (self.random)(&mut bytes);
        uuid::Builder::from_random_bytes(bytes).into_uuid()
    }

    pub(super) fn obs_token(&self) -> Result<String> {
        let mut slot = lock(&self.token);
        if let Some((token, expires)) = slot.as_ref() {
            if expires.is_none_or(|at| self.clock.now() < at) {
                return Ok(token.clone());
            }
        }
        let raw = match self
            .session
            .call("acquireEncryptedAccessToken", &[(2, ThriftValue::I32(2))])?
        {
            Some(ThriftValue::String(s)) => s,
            Some(ThriftValue::Binary(b)) => String::from_utf8_lossy(&b).into_owned(),
            _ => "None".to_string(),
        };
        let (ttl, token) = obs::parse_obs_token(&raw)?;
        let expires = ttl
            .filter(|&t| t > 0)
            .map(|t| self.clock.now() + obs::token_lifetime(t as i64));
        *slot = Some((token.clone(), expires));
        Ok(token)
    }

    pub(super) fn drop_token(&self) {
        *lock(&self.token) = None;
    }

    pub(super) fn identity(&self) -> (String, String) {
        let config = self.session.rpc().config();
        (config.app_name(), config.user_agent())
    }

    pub(super) fn http_request(
        &self,
        method: &str,
        url: &str,
        headers: &[(String, String)],
        body: &[u8],
    ) -> Result<Response> {
        Ok(self.http.request(method, url, &borrowed(headers), body)?)
    }

    pub(super) fn get(&self, url: &str, headers: &[(String, String)]) -> Result<Response> {
        let r = self.http.request("GET", url, &borrowed(headers), &[])?;
        if r.status == 401 {
            self.drop_token();
            return Err(MediaError::Denied(
                "OBS rejected the access token (401); the token was dropped, try again later"
                    .into(),
            ));
        }
        Ok(r)
    }

    pub(super) fn upload(
        &self,
        path: &str,
        params_json: &str,
        content_type: &str,
        body: &[u8],
        meta: &[(String, String)],
    ) -> Result<Response> {
        let (app, ua) = self.identity();
        let lal = self.session.rpc().config().lal(None);
        let url = format!("{}{path}", obs::OBS_BASE);
        let mut r = None;
        for _ in 0..2 {
            let token = self.obs_token()?;
            let id = Identity {
                token: &token,
                app: &app,
                ua: &ua,
            };
            let headers = obs::upload_headers(params_json, content_type, &lal, &id, meta);
            let resp = self.http.request("POST", &url, &borrowed(&headers), body)?;
            let denied = resp.status == 401;
            r = Some(resp);
            if !denied {
                break;
            }
            self.drop_token();
        }
        let r = r.expect("at least one attempt");
        if r.status == 401 {
            return Err(MediaError::Denied(
                "OBS rejected the upload twice (401); the token was dropped".into(),
            ));
        }
        if !obs::UPLOAD_OK.contains(&r.status) {
            return Err(MediaError::Failed(format!(
                "OBS upload failed: HTTP {}",
                r.status
            )));
        }
        Ok(r)
    }

    pub(super) fn upload_v2(
        &self,
        sid: &str,
        object: &str,
        name: &str,
        body: &[u8],
    ) -> Result<Response> {
        let params = obs::params_json(&obs::v2_params(name, body.len() as u64))?;
        self.upload(
            &obs::v2_upload_path(sid, object),
            &params,
            &obs::content_type(name, "FILE"),
            body,
            &[],
        )
    }

    pub(super) fn obs_lookup(
        &self,
        table: ObsTable,
        body: &[u8],
        sid: &str,
    ) -> Result<(Option<CacheKey>, Option<Row>)> {
        let Some(sampled) = obs::sampled_hash(body) else {
            return Ok((None, None));
        };
        let key = (sampled, obs::file_hash(body));
        let row = self
            .session
            .config()
            .obs_cache_find(table, &key.0, &key.1)?
            .filter(|row| {
                table == ObsTable::ObsId || row.get("space_id").and_then(Value::as_str) == Some(sid)
            });
        Ok((Some(key), row))
    }

    pub(super) fn obs_store(
        &self,
        table: ObsTable,
        key: Option<&CacheKey>,
        row: Row,
    ) -> Result<()> {
        let Some((sampled, file_hash)) = key else {
            return Ok(());
        };
        let mut full = Map::new();
        full.insert("file_hash".into(), file_hash.clone().into());
        full.insert("sampled_data_hash".into(), sampled.clone().into());
        full.extend(row);
        Ok(self.session.config().obs_cache_put(table, &full)?)
    }

    fn legy_copy(
        &self,
        path: &str,
        body_json: &str,
        meta: &[(String, String)],
    ) -> Result<Response> {
        let body: Vec<u8> = body_json
            .chars()
            .map(|c| if c.is_ascii() { c as u8 } else { b'?' })
            .collect();
        let (app, ua) = self.identity();
        let token = self.obs_token()?;
        let id = Identity {
            token: &token,
            app: &app,
            ua: &ua,
        };
        let headers = obs::copy_headers(body.len(), &id, meta);
        let timeout = Duration::from_secs_f64(obs::COPY_TIMEOUT_S);
        let host = self
            .session
            .rpc()
            .config()
            .host
            .trim_end_matches('/')
            .to_string();
        self.session
            .rpc()
            .post_exact(&format!("{host}/oa{path}"), &body, &borrowed(&headers), timeout)
            .map_err(|e| match e.kind() {
                io::ErrorKind::Unsupported => MediaError::Unsupported(
                    "the OBS copy goes over the legy HTTP/2 connection; this client's transport cannot send it"
                        .into(),
                ),
                _ => e.into(),
            })
    }

    fn copy(&self, build: impl Fn() -> Result<(String, String, Pairs)>) -> Result<Copy<Response>> {
        for _ in 0..2 {
            let (path, body, meta) = build()?;
            let r = self.legy_copy(&path, &body, &meta)?;
            match r.status {
                200 => return Ok(Copy::Done(r)),
                401 => self.drop_token(),
                status => return Ok(Copy::Fallback(format!("copy.obs answered HTTP {status}"))),
            }
        }
        Ok(Copy::Fallback("copy.obs answered 401 twice".into()))
    }

    pub(super) fn copy_v2(
        &self,
        src_oid: &str,
        server_message_id: &str,
        sid: &str,
    ) -> Result<Copy<String>> {
        let copied = self.copy(|| {
            let token = self.obs_token()?;
            let dst_oid = obs::v2_reqid(self.uuid());
            let meta = vec![pair("X-Talk-Meta", obs::talk_meta(server_message_id))];
            let mut relay = vec![pair("X-Line-Access", token)];
            relay.extend(meta.iter().cloned());
            let src = [
                pair("srcSvcCode", "talk"),
                pair("srcOid", src_oid),
                pair("srcSid", sid),
            ];
            let dst = [
                pair("dstSvcCode", "talk"),
                pair("dstOid", dst_oid.as_str()),
                pair("dstSid", sid),
            ];
            let body = obs::copy_body(
                "talk",
                sid,
                src_oid,
                &Relay {
                    headers: &relay,
                    params: &src,
                },
                &Relay {
                    headers: &relay,
                    params: &dst,
                },
            );
            Ok((
                format!("{}/copy.obs", obs::v2_upload_path(sid, &dst_oid)),
                body,
                meta,
            ))
        })?;
        Ok(match copied {
            Copy::Done(r) => Copy::Done(r.header("x-obs-oid").unwrap_or_default()),
            Copy::Fallback(reason) => Copy::Fallback(reason),
        })
    }

    pub(super) fn copy_v1(
        &self,
        src: &V1Source<'_>,
        to: &str,
        local_id: i64,
        meta: &[(String, String)],
    ) -> Result<Copy<Response>> {
        let mid = self.session.mid();
        self.copy(|| {
            let relay = vec![
                pair("X-Line-Access", self.obs_token()?),
                pair("X-Line-Mid", mid),
            ];
            let mut dst_headers = relay.clone();
            dst_headers.extend(meta.iter().cloned());
            let mut params = vec![
                pair("reqseq", local_id.to_string()),
                pair("oid", "reqseq"),
                pair("tomid", to),
                pair("type", src.obs_type),
            ];
            params.extend(src.extra.iter().cloned());
            let svc = if src.chat_type == 1 { "g2" } else { "talk" };
            let body = obs::copy_body(
                svc,
                "m",
                src.obs_id,
                &Relay {
                    headers: &relay,
                    params: &[],
                },
                &Relay {
                    headers: &dst_headers,
                    params: &params,
                },
            );
            Ok((
                format!("{}/copy.obs", obs::v1_upload_path(to)),
                body,
                meta.to_vec(),
            ))
        })
    }
}

pub(super) struct V1Source<'a> {
    pub obs_id: &'a str,
    pub chat_type: i64,
    pub obs_type: &'a str,
    pub extra: Pairs,
}

fn borrowed(headers: &[(String, String)]) -> Vec<(&str, &str)> {
    headers
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_str()))
        .collect()
}
