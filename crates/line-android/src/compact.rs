use serde_json::Value;
use std::collections::BTreeMap;
use thiserror::Error;

pub const PATH_PLAIN: &str = "/CA5";
pub const PATH_E2EE: &str = "/ECA5";

pub const NOT_COMPACT: i32 = -1;
pub const TEXT_V2: u8 = 2;
pub const STICKER_V2: u8 = 4;
pub const E2EE_TEXT_V1: u8 = 5;
pub const E2EE_LOCATION_V1: u8 = 6;

pub const CT_NONE: i32 = 0;
pub const CT_IMAGE: i32 = 1;
pub const CT_VIDEO: i32 = 2;
pub const CT_AUDIO: i32 = 3;
pub const CT_STICKER: i32 = 7;
pub const CT_FILE: i32 = 14;
pub const CT_LOCATION: i32 = 15;

pub const BOM_UTF8: &[u8] = &[0xEF, 0xBB, 0xBF];
pub const BOM_UTF16BE: &[u8] = &[0xFE, 0xFF];

#[derive(Debug, Error, PartialEq, Eq)]
pub enum CompactError {
    #[error("{0}")]
    Invalid(String),
}

pub fn varint32(mut n: u32) -> Vec<u8> {
    let mut out = Vec::new();
    while (n & !0x7F) != 0 {
        out.push(((n & 0x7F) | 0x80) as u8);
        n >>= 7;
    }
    out.push(n as u8);
    out
}

pub fn zigzag32(i: i32) -> u32 {
    ((i << 1) ^ (i >> 31)) as u32
}

pub fn write_i32(i: i32) -> Vec<u8> {
    varint32(zigzag32(i))
}

pub fn write_i16(s: i16) -> Vec<u8> {
    varint32(zigzag32(s as i32))
}

pub fn write_binary(b: &[u8]) -> Vec<u8> {
    let mut out = varint32(b.len() as u32);
    out.extend_from_slice(b);
    out
}

pub fn to_type(to: &str) -> u8 {
    match to.chars().next() {
        Some('c') => 2,
        Some('m') => 4,
        Some('p') => 5,
        Some('v') => 6,
        Some('r') => 1,
        Some('s') => 3,
        Some('t') => 7,
        _ => 0,
    }
}

pub fn mid_bytes(to: &str) -> Result<[u8; 16], CompactError> {
    let bytes = to.as_bytes();
    if bytes.len() < 33 {
        return Err(CompactError::Invalid(format!(
            "chat id {to:?} is not one letter + 32 hex digits"
        )));
    }
    let mut out = [0u8; 16];
    for (i, slot) in out.iter_mut().enumerate() {
        let start = i * 2 + 1;
        let pair = &to[start..start + 2];
        *slot = u8::from_str_radix(pair, 16).map_err(|_| {
            CompactError::Invalid(format!("chat id {to:?} is not one letter + 32 hex digits"))
        })?;
    }
    Ok(out)
}

pub fn encode_text(text: &str) -> Vec<u8> {
    let utf8 = text.as_bytes();
    let utf16_units: Vec<u16> = text.encode_utf16().collect();
    let utf16_len = utf16_units.len() * 2;
    if utf8.len() <= utf16_len {
        let mut out = Vec::with_capacity(BOM_UTF8.len() + utf8.len());
        out.extend_from_slice(BOM_UTF8);
        out.extend_from_slice(utf8);
        out
    } else {
        let mut out = Vec::with_capacity(BOM_UTF16BE.len() + utf16_len);
        out.extend_from_slice(BOM_UTF16BE);
        for u in utf16_units {
            out.extend_from_slice(&u.to_be_bytes());
        }
        out
    }
}

pub fn emoticon_version(meta: Option<&BTreeMap<String, String>>) -> i16 {
    if let Some(m) = meta {
        if let Some(v) = m.get("EMTVER") {
            if let Ok(n) = v.parse::<i16>() {
                if (1..=4).contains(&n) {
                    return n;
                }
            }
        }
    }
    1
}

pub fn text_emoticon_version(text: &str) -> Option<i16> {
    let has = |lo: u32, hi: u32| text.chars().any(|c| (lo..=hi).contains(&(c as u32)));
    if sticon_sequence(text, |c| {
        matches!(c, '\n' | '\r' | '\u{85}' | '\u{2028}' | '\u{2029}')
    }) {
        Some(4)
    } else if has(0x10008C, 0x1000FF) {
        Some(3)
    } else if has(0x100078, 0x10008B) {
        Some(2)
    } else if has(0x100000, 0x100077) {
        Some(1)
    } else {
        None
    }
}

pub fn sticon_sequence(text: &str, stop: fn(char) -> bool) -> bool {
    let sticon = |c: char| (0x100100..=0x10FFFE).contains(&(c as u32));
    let chars: Vec<char> = text.chars().collect();
    chars.windows(2).enumerate().any(|(i, w)| {
        sticon(w[0])
            && sticon(w[1])
            && chars[i + 2..]
                .iter()
                .take_while(|&&c| !stop(c))
                .any(|&c| c == '\u{10FFFF}')
    })
}

pub fn e2ee_version(meta: Option<&BTreeMap<String, String>>) -> Option<u8> {
    let v = meta?.get("e2eeVersion")?;
    if !v.is_empty() && v.bytes().all(|b| b.is_ascii_digit()) {
        match v.parse::<u8>().ok()? {
            1 => return Some(1),
            2 => return Some(2),
            _ => {}
        }
    }
    None
}

fn flag(meta: &BTreeMap<String, String>, key: &str) -> bool {
    meta.get(key)
        .map(|v| v.eq_ignore_ascii_case("true") || v == "1")
        .unwrap_or(false)
}

fn parse_bool(meta: &BTreeMap<String, String>, key: &str) -> bool {
    meta.get(key)
        .map(|v| v.eq_ignore_ascii_case("true"))
        .unwrap_or(false)
}

fn has_mention(meta: &BTreeMap<String, String>) -> Result<bool, CompactError> {
    let Some(v) = meta.get("MENTION") else {
        return Ok(false);
    };
    if v.is_empty() {
        return Ok(false);
    }
    let parsed: serde_json::Value = serde_json::from_str(v).map_err(|_| {
        CompactError::Invalid(
            "MENTION metadata is not {\"MENTIONEES\": [...]}; how the app routes it is unknown"
                .to_string(),
        )
    })?;
    let Some(obj) = parsed.as_object() else {
        return Err(CompactError::Invalid(
            "MENTION metadata is not {\"MENTIONEES\": [...]}; how the app routes it is unknown"
                .to_string(),
        ));
    };
    let Some(entries) = obj.get("MENTIONEES").and_then(|e| e.as_array()) else {
        return Err(CompactError::Invalid(
            "MENTION metadata MENTIONEES is not a list".to_string(),
        ));
    };
    for e in entries {
        let Some(eo) = e.as_object() else {
            return Err(CompactError::Invalid(
                "MENTION metadata has entries the app's parser was not checked for".to_string(),
            ));
        };
        if !eo.contains_key("M") && !eo.contains_key("A") {
            return Err(CompactError::Invalid(
                "MENTION metadata has entries the app's parser was not checked for".to_string(),
            ));
        }
    }
    Ok(!entries.is_empty())
}

fn has_sticon_ownership(meta: &BTreeMap<String, String>) -> Result<bool, CompactError> {
    let Some(v) = meta.get("STICON_OWNERSHIP") else {
        return Ok(false);
    };
    if v.is_empty() {
        return Ok(true);
    }
    let parsed: serde_json::Value = serde_json::from_str(v).map_err(|_| {
        CompactError::Invalid(
            "STICON_OWNERSHIP metadata is not a JSON array; how the app routes it is unknown"
                .to_string(),
        )
    })?;
    if parsed.is_array() {
        Ok(true)
    } else {
        Err(CompactError::Invalid(
            "STICON_OWNERSHIP metadata is not a JSON array; how the app routes it is unknown"
                .to_string(),
        ))
    }
}

pub fn classify(msg: &Value) -> Result<i32, CompactError> {
    let present = |key: &str| msg.get(key).is_some_and(|v| !v.is_null());
    if present("messageRelationType") || present("appExtensionType") {
        return Ok(NOT_COMPACT);
    }
    let meta: Option<BTreeMap<String, String>> = msg
        .get("contentMetadata")
        .and_then(Value::as_object)
        .map(|m| {
            m.iter()
                .map(|(k, v)| (k.clone(), v.as_str().unwrap_or_default().to_string()))
                .collect()
        });
    if let Some(meta) = &meta {
        if flag(meta, "RICHMENU_CHECK")
            || has_mention(meta)?
            || has_sticon_ownership(meta)?
            || parse_bool(meta, "NOTIFICATION_DISABLED")
            || flag(meta, "PREMIUM_MUTE_MESSAGE")
        {
            return Ok(NOT_COMPACT);
        }
    }
    let ct = msg
        .get("contentType")
        .and_then(Value::as_i64)
        .map(|c| c as i32);
    if e2ee_version(meta.as_ref()).is_some() {
        let ct = ct
            .ok_or_else(|| CompactError::Invalid("encrypted message without contentType".into()))?;
        if matches!(ct, CT_IMAGE | CT_VIDEO | CT_AUDIO | CT_FILE) {
            return Ok(NOT_COMPACT);
        }
        return Ok(i32::from(if ct == CT_LOCATION {
            E2EE_LOCATION_V1
        } else {
            E2EE_TEXT_V1
        }));
    }
    Ok(match ct.unwrap_or(CT_NONE) {
        CT_NONE if !present("location") => i32::from(TEXT_V2),
        CT_STICKER => i32::from(STICKER_V2),
        _ => NOT_COMPACT,
    })
}

pub fn text_v2_body(
    seq: i32,
    to: &str,
    text: &str,
    meta: Option<&BTreeMap<String, String>>,
) -> Result<Vec<u8>, CompactError> {
    let mut out = Vec::new();
    out.push(TEXT_V2);
    out.push(to_type(to));
    out.extend_from_slice(&write_i32(seq));
    out.extend_from_slice(&mid_bytes(to)?);
    out.extend_from_slice(&write_binary(&encode_text(text)));
    out.extend_from_slice(&write_i16(emoticon_version(meta)));
    Ok(out)
}

fn key_id(chunk: &[u8]) -> Result<i32, CompactError> {
    if chunk.len() < 4 {
        return Err(CompactError::Invalid(
            "key id chunk shorter than 4 bytes".to_string(),
        ));
    }
    Ok(i32::from_be_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]))
}

pub fn e2ee_body(
    type_id: u8,
    seq: i32,
    to: &str,
    meta: Option<&BTreeMap<String, String>>,
    chunks: &[Vec<u8>],
) -> Result<Vec<u8>, CompactError> {
    if type_id != E2EE_TEXT_V1 && type_id != E2EE_LOCATION_V1 {
        return Err(CompactError::Invalid(format!(
            "type {type_id} is not an E2EE compact type"
        )));
    }
    let version = e2ee_version(meta)
        .ok_or_else(|| CompactError::Invalid("no e2eeVersion 1 / 2 in the metadata".to_string()))?;
    if chunks.len() < 5 {
        return Err(CompactError::Invalid(
            "an encrypted message has 5 chunks".to_string(),
        ));
    }
    let mut out = Vec::new();
    out.push(type_id);
    out.push(to_type(to));
    out.extend_from_slice(&write_i32(seq));
    out.extend_from_slice(&mid_bytes(to)?);
    out.push(version);
    out.extend_from_slice(&write_binary(&chunks[0]));
    out.extend_from_slice(&write_binary(&chunks[1]));
    out.extend_from_slice(&write_binary(&chunks[2]));
    out.extend_from_slice(&write_i32(key_id(&chunks[3])?));
    out.extend_from_slice(&write_i32(key_id(&chunks[4])?));
    Ok(out)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CompactReply {
    Ok { id: String, created_time: i64 },
    Err { code: i32 },
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn byte(&mut self) -> Result<u8, CompactError> {
        if self.pos >= self.data.len() {
            return Err(CompactError::Invalid(
                "compact reply ended early".to_string(),
            ));
        }
        let b = self.data[self.pos];
        self.pos += 1;
        Ok(b)
    }

    fn varint(&mut self) -> Result<u64, CompactError> {
        let mut n: u64 = 0;
        let mut shift: u32 = 0;
        loop {
            let b = self.byte()?;
            n |= ((b & 0x7F) as u64) << shift;
            if (b & 0x80) == 0 {
                return Ok(n);
            }
            shift += 7;
            if shift > 63 {
                return Err(CompactError::Invalid(
                    "compact reply varint too long".to_string(),
                ));
            }
        }
    }

    fn i32(&mut self) -> Result<i32, CompactError> {
        let n = self.varint()? as u32;
        Ok(((n >> 1) as i32) ^ -((n & 1) as i32))
    }

    fn i64(&mut self) -> Result<i64, CompactError> {
        let n = self.varint()?;
        Ok(((n >> 1) as i64) ^ -((n & 1) as i64))
    }
}

pub fn parse_reply(data: &[u8]) -> Result<CompactReply, CompactError> {
    let mut r = Reader::new(data);
    if r.byte()? != 1 {
        return Ok(CompactReply::Err { code: r.i32()? });
    }
    let _discard = r.i32()?;
    let msg_id = r.i64()?;
    let created_time = r.i64()?;
    Ok(CompactReply::Ok {
        id: msg_id.to_string(),
        created_time,
    })
}
