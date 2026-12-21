use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use line_core::thrift::{binary, CompactType, ThriftValue};
use md5::{Digest, Md5};
use serde_json::{Map, Value};

use super::{crypto, java, mime, MediaError};

pub const OBS_BASE: &str = "https://obs.line-apps.com";
pub const OBS_HOST: &str = "obs.line-apps.com";
pub const UPLOAD_OK: [u16; 2] = [200, 201];
pub const COPY_TIMEOUT_S: f64 = 120.0;
pub const FILE_MAX_BYTES: u64 = 1_073_741_824;
pub const V1_CACHE_TABLE: &str = "message_content_obs_id_cache";
pub const V2_CACHE_TABLE: &str = "message_content_encryption_cache";

pub const IMAGE: i32 = 1;
pub const VIDEO: i32 = 2;
pub const AUDIO: i32 = 3;
pub const FILE: i32 = 14;

pub const FLOW_V1: i32 = 1;
pub const FLOW_V2: i32 = 2;

pub fn v2_sid(content_type: i32) -> Option<&'static str> {
    match content_type {
        IMAGE => Some("emi"),
        VIDEO => Some("emv"),
        AUDIO => Some("ema"),
        FILE => Some("emf"),
        _ => None,
    }
}

pub type Params = Vec<(&'static str, Option<String>)>;
pub type Headers = Vec<(String, String)>;

pub struct Identity<'a> {
    pub token: &'a str,
    pub app: &'a str,
    pub ua: &'a str,
}

pub struct Relay<'a> {
    pub headers: &'a [(String, String)],
    pub params: &'a [(String, String)],
}

pub fn params_json(entries: &[(&str, Option<String>)]) -> Result<String, MediaError> {
    let keys: Vec<&str> = entries.iter().map(|(k, _)| *k).collect();
    let value = |key: &str| {
        entries
            .iter()
            .rev()
            .find(|(k, _)| *k == key)
            .and_then(|(_, v)| v.as_deref())
    };
    let pairs: Vec<(&str, &str)> = java::hashmap_order(&keys)?
        .into_iter()
        .filter_map(|k| value(k).map(|v| (k, v)))
        .collect();
    Ok(java::json_object(&pairs))
}

fn range(size: u64) -> Option<String> {
    Some(format!("bytes 0-{}/{size}", size as i64 - 1))
}

fn some(v: impl ToString) -> Option<String> {
    Some(v.to_string())
}

pub fn v1_image_params(
    name: &str,
    chat_mid: &str,
    local_id: i64,
    quality: i32,
    original: bool,
    size: u64,
) -> Params {
    vec![
        ("ver", some("1.0")),
        ("ver", some("1.0")),
        ("userid", None),
        ("name", some(name)),
        ("lang", None),
        ("cat", original.then(|| "original".to_string())),
        ("quality", some(quality)),
        ("type", some("IMAGE")),
        ("tomid", some(chat_mid)),
        ("oid", some("reqseq")),
        ("reqseq", some(local_id)),
        ("range", range(size)),
    ]
}

fn v1_timed_params(
    kind: &str,
    name: &str,
    chat_mid: &str,
    local_id: i64,
    duration_ms: Option<u64>,
    size: u64,
) -> Params {
    vec![
        ("ver", some("1.0")),
        ("ver", some("1.0")),
        ("userid", None),
        ("name", some(name)),
        ("lang", None),
        ("cat", None),
        ("type", some(kind)),
        ("tomid", some(chat_mid)),
        ("duration", duration_ms.map(|d| d.to_string())),
        ("oid", some("reqseq")),
        ("reqseq", some(local_id)),
        ("range", range(size)),
    ]
}

pub fn v1_audio_params(
    name: &str,
    chat_mid: &str,
    local_id: i64,
    duration_ms: u64,
    size: u64,
) -> Params {
    v1_timed_params("AUDIO", name, chat_mid, local_id, Some(duration_ms), size)
}

pub fn v1_video_params(
    name: &str,
    chat_mid: &str,
    local_id: i64,
    duration_ms: Option<u64>,
    size: u64,
) -> Params {
    v1_timed_params("VIDEO", name, chat_mid, local_id, duration_ms, size)
}

pub fn v1_file_params(name: &str, chat_mid: &str, local_id: i64, size: u64) -> Params {
    vec![
        ("ver", some("1.0")),
        ("ver", some("1.0")),
        ("userid", None),
        ("name", some(name)),
        ("lang", None),
        ("cat", None),
        ("type", some("FILE")),
        ("tomid", some(chat_mid)),
        ("oid", some("reqseq")),
        ("reqseq", some(local_id)),
        ("range", range(size)),
    ]
}

pub fn v2_params(name: &str, size: u64) -> Params {
    vec![
        ("ver", some("1.0")),
        ("ver", some("2.0")),
        ("userid", None),
        ("name", some(name)),
        ("lang", None),
        ("cat", None),
        ("type", some("FILE")),
        ("tomid", None),
        ("oid", None),
        ("range", range(size)),
    ]
}

fn pair(k: &str, v: &str) -> (String, String) {
    (k.to_string(), v.to_string())
}

pub fn upload_headers(
    params_json: &str,
    content_type: &str,
    lal: &str,
    id: &Identity<'_>,
    meta: &[(String, String)],
) -> Headers {
    let mut h = vec![
        pair("x-obs-params", &BASE64.encode(params_json)),
        pair("content-type", content_type),
        pair("accept", "*/*"),
        pair("connection", "keep-alive"),
        pair("cache-control", "no-cache"),
        pair("x-lal", lal),
    ];
    h.extend(meta.iter().cloned());
    h.extend([
        pair("x-line-access", id.token),
        pair("x-line-application", id.app),
        pair("user-agent", id.ua),
    ]);
    h
}

pub fn copy_body(svc: &str, sid: &str, oid: &str, src: &Relay<'_>, dst: &Relay<'_>) -> String {
    let relay = |r: &Relay<'_>| {
        format!(
            r#"{{"headers":{},"params":{},"commonHeaders":["x-real-ip"]}}"#,
            java::json_object(r.headers),
            java::json_object(r.params)
        )
    };
    format!(
        r#"{{"src":{{"svcCode":{},"sid":{},"oid":{},"relay":{}}},"dst":{{"relay":{}}},"options":{{}}}}"#,
        java::json_string(svc),
        java::json_string(sid),
        java::json_string(oid),
        relay(src),
        relay(dst)
    )
}

pub fn copy_headers(body_len: usize, id: &Identity<'_>, meta: &[(String, String)]) -> Headers {
    let mut h = vec![
        pair("x-obs-channeltype", "legy"),
        pair("x-obs-host", OBS_HOST),
    ];
    h.extend(meta.iter().map(|(k, v)| (k.to_lowercase(), v.clone())));
    h.extend([
        pair("x-line-access", id.token),
        pair("x-line-application", id.app),
        pair("user-agent", id.ua),
        pair("content-type", "application/json"),
        pair("content-length", &body_len.to_string()),
        pair("accept-encoding", "gzip"),
    ]);
    h
}

fn empty_message_tail() -> Vec<(i16, ThriftValue)> {
    vec![
        (19, ThriftValue::Byte(0)),
        (27, ThriftValue::List(CompactType::Struct, Vec::new())),
    ]
}

fn message_header(fields: Vec<(i16, ThriftValue)>) -> String {
    let mut buf = Vec::new();
    binary::write_fields(&mut buf, &fields);
    buf.push(0);
    let text = format!(r#"{{"message":"{}"}}"#, BASE64.encode(buf)).replace('/', "\\/");
    BASE64.encode(text)
}

pub fn talk_meta(message_id: &str) -> String {
    let mut fields = vec![
        (4, ThriftValue::String(message_id.to_string())),
        (5, ThriftValue::I64(0)),
        (6, ThriftValue::I64(0)),
        (14, ThriftValue::Bool(false)),
    ];
    fields.extend(empty_message_tail());
    message_header(fields)
}

pub fn group_meta(gid: &str, total: u32, seq: u32, square: bool) -> (String, String) {
    let entries = [
        ("GID", gid.to_string()),
        ("GTOTAL", total.to_string()),
        ("GSEQ", seq.to_string()),
    ]
    .into_iter()
    .map(|(k, v)| (ThriftValue::String(k.into()), ThriftValue::String(v)))
    .collect();
    let mut fields = vec![
        (5, ThriftValue::I64(0)),
        (6, ThriftValue::I64(0)),
        (14, ThriftValue::Bool(false)),
        (
            18,
            ThriftValue::Map(CompactType::Binary, CompactType::Binary, entries),
        ),
    ];
    fields.extend(empty_message_tail());
    let name = if square {
        "X-Square-Meta"
    } else {
        "X-Talk-Meta"
    };
    (name.to_string(), message_header(fields))
}

pub fn is_square(chat_mid: &str) -> bool {
    chat_mid.starts_with(['m', 't'])
}

pub fn v1_upload_path(chat_mid: &str) -> String {
    format!(
        "/r/{}/m/reqseq",
        if is_square(chat_mid) { "g2" } else { "talk" }
    )
}

pub fn v2_upload_path(sid: &str, object_name: &str) -> String {
    format!("/r/talk/{sid}/{object_name}")
}

pub fn v2_reqid(id: uuid::Uuid) -> String {
    format!("reqid-{id}")
}

pub fn parse_obs_token(raw: &str) -> Result<(Option<u64>, String), MediaError> {
    let Some((head, token)) = raw.split_once('\u{1e}') else {
        let shown: String = raw.chars().take(60).collect();
        return Err(MediaError::Failed(format!(
            "unexpected acquireEncryptedAccessToken response: {}",
            py_repr(&shown)
        )));
    };
    if token.is_empty() {
        return Err(MediaError::Failed(
            "acquireEncryptedAccessToken returned an empty token".into(),
        ));
    }
    let head = head.trim();
    let ttl = if !head.is_empty() && head.bytes().all(|b| b.is_ascii_digit()) {
        head.parse().ok()
    } else {
        None
    };
    Ok((ttl, token.to_string()))
}

pub(super) fn py_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || (0x7f..0xa0).contains(&(c as u32)) => {
                out.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

pub fn token_lifetime(ttl: i64) -> f64 {
    let ttl = ttl as f64;
    ttl - (ttl / 20.0).clamp(30.0, 600.0)
}

fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

fn text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

pub fn media_path(
    message_id: &str,
    content_type: i32,
    meta: &Map<String, Value>,
    preview: bool,
) -> Result<String, MediaError> {
    if truthy(meta.get("e2eeVersion")) && truthy(meta.get("ENC_KM")) {
        let (sid, oid) = match (meta.get("SID"), meta.get("OID")) {
            (Some(s), Some(o)) if truthy(Some(s)) && truthy(Some(o)) => (text(s), text(o)),
            _ => {
                return Err(MediaError::Invalid(
                    "encrypted media message without SID / OID".into(),
                ))
            }
        };
        if !preview {
            return Ok(format!("/r/talk/{sid}/{oid}"));
        }
        if matches!(content_type, IMAGE | VIDEO) {
            return Ok(format!("/r/talk/{sid}/{oid}/ud-preview"));
        }
        return Err(MediaError::Unsupported(
            "the preview of encrypted media is disabled here except for images and videos; open the original instead"
                .into(),
        ));
    }
    if preview && !matches!(content_type, IMAGE | VIDEO) {
        return Err(MediaError::Unsupported(
            "previews exist only for images and videos: LINE for Android builds thumbnail requests only for image \
             and video messages, none for audio or files; open the original instead"
                .into(),
        ));
    }
    let pop = meta.get("OBS_POP").filter(|v| truthy(Some(v))).map(text);
    let path = format!("/r/talk/m/{message_id}");
    if preview {
        let suffix = pop.map(|p| format!("&p={p}")).unwrap_or_default();
        return Ok(format!("{path}/preview.500x500?q=70{suffix}"));
    }
    Ok(match pop {
        Some(p) if !matches!(content_type, IMAGE | FILE) => format!("{path}?p={p}"),
        _ => path,
    })
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

pub fn sampled_hash(data: &[u8]) -> Option<String> {
    let n = data.len();
    match n {
        0 => None,
        1..64 => Some(format!("{}{n}", hex(data))),
        _ => {
            let step = n / 10;
            let picked: String = (0..10).map(|k| data[k * step].to_string()).collect();
            Some(format!("{picked}{n}"))
        }
    }
}

pub fn file_hash(data: &[u8]) -> String {
    format!(
        "{}{}{}",
        hex(&Md5::digest(data)),
        hex(&Md5::digest(b"")),
        data.len()
    )
}

pub fn chunk_hashes(encrypted: &[u8]) -> Vec<u8> {
    crypto::chunk_hashes(&encrypted[..encrypted.len().saturating_sub(32)])
}

pub fn content_type(name: &str, obs_type: &str) -> String {
    let found = java::split(name, ".")
        .last()
        .and_then(|ext| mime::from_extension(ext));
    match found {
        Some(m) if !m.is_empty() => m.to_string(),
        _ => match obs_type {
            "IMAGE" => "image/jpeg",
            "VIDEO" => "video/mp4",
            "AUDIO" => "audio/mp3",
            _ => "",
        }
        .to_string(),
    }
}

pub fn file_extension(name: &str) -> String {
    name.rsplit_once('.')
        .map(|(_, ext)| ext.to_lowercase())
        .unwrap_or_default()
}

pub fn whitelist_allows(name: &str, whitelist: &str, square: bool) -> bool {
    let ext = file_extension(name);
    (!square && ext.is_empty()) || whitelist.split(',').any(|e| e == ext)
}
