use std::io;

use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Serialize;
use serde_json::ser::Formatter;
use serde_json::{Map, Value};

use super::crypto::{
    be4, decrypt_v1, decrypt_v2, encrypt_v1, encrypt_v2, random, shared_secret, v2_aad, v2_nonce,
};
use super::keys::{spec_or_default, KeyServer};
use super::state::E2ee;
use super::{
    E2eeError, Result, DECRYPTABLE_CONTENT_TYPES, DEFAULT_SPEC_VERSION, ENCRYPTABLE_CONTENT_TYPES,
    MEDIA_CONTENT_TYPES, STICKER_CONTENT_TYPE, TO_TYPE_USER,
};

const FILE_CONTENT_TYPE: i32 = 14;

impl E2ee {
    pub fn encrypt_message(&mut self, rpc: &impl KeyServer, message: &Value) -> Result<Value> {
        let Some(ctype) = content_type(message) else {
            return Ok(message.clone());
        };
        let mut meta = metadata(message);
        if message.get("chunks").is_some_and(truthy) {
            return Ok(message.clone());
        }
        if MEDIA_CONTENT_TYPES.contains(&ctype) {
            if !meta.get("ENC_KM").is_some_and(truthy) {
                return Ok(message.clone());
            }
        } else if ctype == STICKER_CONTENT_TYPE {
            self.pass_sticker(rpc, str_field(message, "to"))?;
            return Ok(message.clone());
        } else if !ENCRYPTABLE_CONTENT_TYPES.contains(&ctype) {
            return Ok(message.clone());
        }
        let to = str_field(message, "to");
        let Some(info) = self
            .negotiate(rpc, to, false)?
            .filter(|i| i.allowed_types.contains(&ctype))
        else {
            return Ok(message.clone());
        };
        let spec = spec_or_default(Some(info.spec_version));
        let my_key_id = self.latest_my_key_id();
        let (shared, receiver_key_id) = self.channel_secret_for_send(to, my_key_id)?;
        let plaintext = android_body(message, &meta, ctype);

        let mut chunks: Vec<Vec<u8>> = match spec {
            1 => {
                let salt = random::<8>();
                let (ct, mac) = encrypt_v1(&shared, plaintext.as_bytes(), &salt);
                vec![salt.to_vec(), ct, mac.to_vec()]
            }
            2 => {
                let nonce = v2_nonce(self.next_nonce_counter(to)?, random());
                let aad = v2_aad(
                    to,
                    str_field(message, "from"),
                    my_key_id,
                    receiver_key_id,
                    ctype,
                );
                let salt = random::<16>();
                let ct = encrypt_v2(&shared, plaintext.as_bytes(), &aad, &salt, &nonce);
                vec![salt.to_vec(), ct, nonce.to_vec()]
            }
            _ => {
                return Err(E2eeError::Failed(format!(
                    "Unsupported E2EE spec version {spec}"
                )))
            }
        };
        chunks.extend([be4(my_key_id).to_vec(), be4(receiver_key_id).to_vec()]);

        meta.shift_remove("REPLACE");
        if meta.get("ENC_KM").is_some_and(truthy) {
            meta.shift_remove("ENC_KM");
            meta.shift_remove("FILE_NAME");
        }
        meta.insert("e2eeVersion".into(), spec.to_string().into());
        let mut out = message.as_object().cloned().unwrap_or_default();
        out.insert("contentMetadata".into(), Value::Object(meta));
        out.insert(
            "chunks".into(),
            chunks.into_iter().map(Value::from).collect(),
        );
        out.shift_remove("text");
        out.shift_remove("location");
        Ok(Value::Object(out))
    }

    fn pass_sticker(&mut self, rpc: &impl KeyServer, to: &str) -> Result<()> {
        if let Some(info) = self.negotiate(rpc, to, false)? {
            if spec_or_default(Some(info.spec_version)) == 2 {
                self.next_nonce_counter(to)?;
            }
        }
        Ok(())
    }

    pub fn decrypt_message(&mut self, rpc: &impl KeyServer, message: &Value) -> Result<Value> {
        let chunks = match message.get("chunks") {
            Some(Value::Array(a)) if !a.is_empty() => {
                a.iter().map(chunk_bytes).collect::<Result<Vec<_>>>()?
            }
            _ => return Ok(message.clone()),
        };
        let ctype = content_type(message)
            .filter(|c| DECRYPTABLE_CONTENT_TYPES.contains(c))
            .ok_or_else(|| {
                let shown = message
                    .get("contentType")
                    .map_or("None".into(), |v| v.to_string());
                E2eeError::Failed(format!("Not decryptable content type {shown}"))
            })?;
        if chunks.len() < 5 {
            return Err(E2eeError::Failed("Unsupported chunk layout".into()));
        }
        let sender_key_id = key_id(&chunks[3])?;
        let receiver_key_id = key_id(&chunks[4])?;
        let meta = metadata(message);
        let spec = spec_version(&meta)?;
        let (to, from) = (str_field(message, "to"), str_field(message, "from"));

        let to_user = message
            .get("toType")
            .is_none_or(|t| t.as_i64() == Some(TO_TYPE_USER));
        let shared = if to_user {
            let sent_by_me = from == self.mid();
            let (peer, my_key_id, peer_key_id) = if sent_by_me {
                (to, sender_key_id, receiver_key_id)
            } else {
                (from, receiver_key_id, sender_key_id)
            };
            let mine = *self.my_private(my_key_id)?;
            shared_secret(&mine, &self.fetch_public_key(rpc, peer, peer_key_id)?)?
        } else {
            let group = self.fetch_group_key(rpc, to, receiver_key_id)?;
            shared_secret(&group, &self.fetch_public_key(rpc, from, sender_key_id)?)?
        };

        let plaintext = match spec {
            1 => decrypt_v1(&shared, &chunks[0], &chunks[1], &chunks[2])?,
            2 => {
                let aad = v2_aad(to, from, sender_key_id, receiver_key_id, ctype);
                decrypt_v2(&shared, &chunks[0], &chunks[1], &chunks[2], &aad)?
            }
            _ => {
                return Err(E2eeError::Failed(format!(
                    "Unsupported E2EE spec version {spec}"
                )))
            }
        };
        apply_body(message, meta, &plaintext)
    }

    pub fn decrypt_messages(&mut self, rpc: &impl KeyServer, messages: &[Value]) -> Vec<Value> {
        messages
            .iter()
            .map(|m| {
                self.decrypt_message(rpc, m).unwrap_or_else(|e| {
                    let mut out = m.as_object().cloned().unwrap_or_default();
                    out.insert("_e2eeError".into(), e.to_string().into());
                    Value::Object(out)
                })
            })
            .collect()
    }
}

pub fn android_body(message: &Value, meta: &Map<String, Value>, content_type: i32) -> String {
    let key_material = meta.get("ENC_KM");
    let with_name = key_material.is_some_and(truthy) && content_type == FILE_CONTENT_TYPE;
    let replace = meta.get("REPLACE").and_then(|r| match r {
        Value::String(s) => serde_json::from_str(s).ok(),
        other => Some(other.clone()),
    });
    let mut body = Map::new();
    let fields = [
        ("location", message.get("location").cloned()),
        ("text", message.get("text").cloned()),
        ("keyMaterial", key_material.cloned()),
        (
            "fileName",
            meta.get("FILE_NAME").filter(|_| with_name).cloned(),
        ),
        ("REPLACE", replace),
    ];
    for (k, v) in fields {
        if let Some(v) = v.filter(|v| !v.is_null()) {
            body.insert(k.into(), v);
        }
    }
    Value::Object(body)
        .to_string()
        .replace('/', "\\/")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029")
}

pub fn apply_body(
    message: &Value,
    mut meta: Map<String, Value>,
    plaintext: &[u8],
) -> Result<Value> {
    let text = escape_raw_controls(&String::from_utf8_lossy(plaintext));
    let body: Value = serde_json::from_str(&text).map_err(|e| E2eeError::Failed(e.to_string()))?;
    let body = body
        .as_object()
        .ok_or_else(|| E2eeError::Failed("E2EE plaintext is not a JSON object".into()))?;
    let get = |k: &str| body.get(k).filter(|v| truthy(v));
    let mut out = message.as_object().cloned().unwrap_or_default();
    out.insert("chunks".into(), Value::Array(Vec::new()));
    if let Some(v) = get("text") {
        out.insert("text".into(), v.clone());
    }
    if let Some(v) = get("REPLACE") {
        meta.insert("REPLACE".into(), python_dumps(v).into());
    }
    if let Some(v) = get("location") {
        out.insert("location".into(), v.clone());
    }
    if let Some(v) = get("keyMaterial") {
        meta.insert("ENC_KM".into(), v.clone());
    }
    if let Some(v) = get("fileName") {
        meta.insert("FILE_NAME".into(), v.clone());
    }
    out.insert("contentMetadata".into(), Value::Object(meta));
    Ok(Value::Object(out))
}

pub fn python_dumps(v: &Value) -> String {
    let mut out = Vec::new();
    v.serialize(&mut serde_json::Serializer::with_formatter(
        &mut out,
        PythonFormatter,
    ))
    .expect("JSON value serializes");
    String::from_utf8(out).expect("serde_json writes UTF-8")
}

struct PythonFormatter;

impl Formatter for PythonFormatter {
    fn begin_array_value<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            w.write_all(b", ")
        }
    }

    fn begin_object_key<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            w.write_all(b", ")
        }
    }

    fn begin_object_value<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        w.write_all(b": ")
    }
}

fn escape_raw_controls(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let (mut in_string, mut escaped) = (false, false);
    for c in text.chars() {
        if in_string {
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                in_string = false;
            } else if c < ' ' {
                out.push_str(&format!("\\u{:04x}", c as u32));
                continue;
            }
        } else if c == '"' {
            in_string = true;
        }
        out.push(c);
    }
    out
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn content_type(message: &Value) -> Option<i32> {
    match message.get("contentType") {
        None => Some(0),
        Some(v) => v.as_i64().and_then(|c| i32::try_from(c).ok()),
    }
}

fn metadata(message: &Value) -> Map<String, Value> {
    message
        .get("contentMetadata")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

fn str_field<'a>(message: &'a Value, key: &str) -> &'a str {
    message.get(key).and_then(Value::as_str).unwrap_or_default()
}

fn spec_version(meta: &Map<String, Value>) -> Result<i32> {
    match meta.get("e2eeVersion").filter(|v| truthy(v)) {
        None => Ok(DEFAULT_SPEC_VERSION),
        Some(Value::Number(n)) => n
            .as_i64()
            .and_then(|n| i32::try_from(n).ok())
            .ok_or_else(|| E2eeError::Failed(format!("Unsupported E2EE spec version {n}"))),
        Some(v) => {
            let s = v.as_str().unwrap_or_default();
            s.trim().parse().map_err(|_| {
                E2eeError::Failed(format!("invalid literal for int() with base 10: '{s}'"))
            })
        }
    }
}

fn chunk_bytes(v: &Value) -> Result<Vec<u8>> {
    let bad = || E2eeError::Failed("Invalid chunk encoding".into());
    match v {
        Value::String(s) => STANDARD.decode(s).map_err(|_| bad()),
        Value::Array(a) => a
            .iter()
            .map(|b| b.as_u64().and_then(|b| u8::try_from(b).ok()))
            .collect::<Option<_>>()
            .ok_or_else(bad),
        _ => Err(bad()),
    }
}

fn key_id(chunk: &[u8]) -> Result<i32> {
    let sign = if chunk.first().is_some_and(|&b| b & 0x80 != 0) {
        -1i64
    } else {
        0
    };
    chunk
        .iter()
        .try_fold(sign, |acc, &b| Some(acc.checked_mul(256)? | i64::from(b)))
        .and_then(|n| i32::try_from(n).ok())
        .ok_or_else(|| E2eeError::Failed("int too big to convert".into()))
}
