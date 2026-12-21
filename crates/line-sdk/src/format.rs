use std::collections::HashMap;

use chrono::{Local, TimeZone};
use line_android::talk::MentionPart;
use serde_json::{json, Map, Value};

use crate::{Error, Result};

pub type Names = HashMap<String, String>;

pub const CONTENT_TYPES: [&str; 23] = [
    "text",
    "image",
    "video",
    "audio",
    "html",
    "pdf",
    "call",
    "sticker",
    "presence",
    "gift",
    "groupboard",
    "applink",
    "link",
    "contact",
    "file",
    "location",
    "post",
    "rich",
    "chat_event",
    "music",
    "payment",
    "ext_image",
    "flex",
];
pub const MEDIA_TYPES: [i64; 4] = [1, 2, 3, 14];
pub const TEXT_EXTS: [&str; 11] = [
    ".txt", ".csv", ".json", ".md", ".log", ".xml", ".yaml", ".yml", ".sql", ".ini", ".tsv",
];
pub const IMAGE_EXTS: [&str; 6] = [".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"];
const MENTION_MIN: usize = 20;
const WIN_RESERVED: [&str; 4] = ["CON", "PRN", "AUX", "NUL"];

pub fn chat_kind(chat_id: &str) -> &'static str {
    match chat_id.chars().next().map(|c| c.to_ascii_uppercase()) {
        Some('U') => "user",
        Some('C') => "group",
        Some('R') => "room",
        Some('M') => "square",
        _ => "unknown",
    }
}

pub fn is_user(mid: &str) -> bool {
    mid.starts_with(['u', 'U'])
}

pub fn is_group(mid: &str) -> bool {
    mid.starts_with(['c', 'C'])
}

pub fn is_square(chat_id: &str) -> bool {
    chat_id.starts_with(['m', 't'])
}

pub fn to_type(chat_id: &str) -> i64 {
    match chat_id.chars().next().map(|c| c.to_ascii_uppercase()) {
        Some('R') => 1,
        Some('C') => 2,
        Some('M') => 4,
        _ => 0,
    }
}

pub fn content_type_name(ct: &Value) -> String {
    match ct.as_i64() {
        Some(n) if (0..CONTENT_TYPES.len() as i64).contains(&n) => {
            CONTENT_TYPES[n as usize].to_string()
        }
        _ => py_str(ct),
    }
}

pub fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

pub fn first_truthy<'a>(m: &'a Value, keys: &[&str]) -> Option<&'a Value> {
    keys.iter()
        .map(|k| m.get(*k))
        .find(|v| truthy(*v))
        .flatten()
}

pub fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

pub fn py_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => {
                out.push_str(&format!("\\x{:02x}", c as u32))
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

pub fn py_int(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(b) => Some(i64::from(*b)),
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f.trunc() as i64)),
        Value::String(s) => s.trim().replace('_', "").parse().ok(),
        _ => None,
    }
}

pub fn int_of(v: Option<&Value>) -> Result<i64> {
    match v.filter(|v| truthy(Some(v))) {
        None => Ok(0),
        Some(v) => py_int(v).ok_or_else(|| {
            Error::Value(format!(
                "invalid literal for int() with base 10: {}",
                py_repr(&py_str(v))
            ))
        }),
    }
}

pub fn msg_time(m: &Value) -> i64 {
    first_truthy(m, &["deliveredTime", "createdTime"])
        .and_then(py_int)
        .unwrap_or(0)
}

pub fn iso_time(ms: Option<&Value>) -> String {
    let Some(ms) = ms.and_then(py_int) else {
        return String::new();
    };
    Local
        .timestamp_opt(ms.div_euclid(1000), 0)
        .earliest()
        .map(|t| t.format("%Y-%m-%dT%H:%M:%S").to_string())
        .unwrap_or_default()
}

pub fn contact_name(c: Option<&Value>) -> String {
    c.and_then(|c| first_truthy(c, &["displayNameOverridden", "displayName"]))
        .map(py_str)
        .unwrap_or_default()
}

pub fn is_official(c: Option<&Value>) -> bool {
    c.filter(|c| truthy(Some(c))).is_some_and(|c| {
        c.get("type").and_then(Value::as_i64) == Some(8) || truthy(c.get("capableBuddy"))
    })
}

pub fn mentionees(m: &Value) -> Vec<Value> {
    let raw = m
        .get("contentMetadata")
        .and_then(|meta| meta.get("MENTION"));
    let parsed = match raw {
        Some(Value::String(s)) => match serde_json::from_str::<Value>(s) {
            Ok(v) => v,
            Err(_) => return Vec::new(),
        },
        Some(v) if truthy(Some(v)) => v.clone(),
        _ => json!({}),
    };
    parsed
        .get("MENTIONEES")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default()
}

pub fn readers(message_id: &str, ranges: &Map<String, Value>) -> Option<Vec<String>> {
    let id: i64 = message_id.trim().parse().ok()?;
    let mut out = Vec::new();
    for (member, rs) in ranges {
        let mut read = false;
        for r in rs.as_array().into_iter().flatten() {
            let start = py_int_or_zero(r.get("startMessageId"))?;
            let end = py_int_or_zero(r.get("endMessageId"))?;
            if start < id && id <= end {
                read = true;
                break;
            }
        }
        if read {
            out.push(member.clone());
        }
    }
    Some(out)
}

fn py_int_or_zero(v: Option<&Value>) -> Option<i64> {
    if truthy(v) {
        v.and_then(py_int)
    } else {
        Some(0)
    }
}

fn mention_token(text: &str, square: bool) -> Option<(usize, String)> {
    let rest = text.strip_prefix("{@")?;
    let len = rest
        .find(|c: char| !(c.is_ascii_alphanumeric() || c == '_' || c == '-'))
        .unwrap_or(rest.len());
    let token = &rest[..len];
    if !rest[len..].starts_with('}') {
        return None;
    }
    let first = token.chars().next()?.to_ascii_uppercase();
    let prefixed = if square {
        first == 'P'
    } else {
        matches!(first, 'U' | 'R' | 'C')
    };
    let ok = token.eq_ignore_ascii_case("all") || (prefixed && token.len() > MENTION_MIN);
    ok.then(|| (len + 3, token.to_string()))
}

pub fn parse_mentions(text: &str, square: bool) -> Vec<MentionPart> {
    let mut parts = Vec::new();
    let (mut pos, mut i) = (0, 0);
    while i < text.len() {
        if let Some((len, token)) = mention_token(&text[i..], square) {
            if i > pos {
                parts.push(MentionPart::Text(text[pos..i].to_string()));
            }
            parts.push(if token.eq_ignore_ascii_case("all") {
                MentionPart::All
            } else {
                MentionPart::Mention(token)
            });
            pos = i + len;
            if text[pos..].starts_with(' ') {
                pos += 1;
            }
            i = pos;
            continue;
        }
        i += text[i..].chars().next().map_or(1, char::len_utf8);
    }
    if pos < text.len() {
        parts.push(MentionPart::Text(text[pos..].to_string()));
    }
    parts
}

fn name_of(names: &Names, mid: Option<&Value>) -> String {
    mid.and_then(Value::as_str)
        .and_then(|m| names.get(m))
        .cloned()
        .unwrap_or_default()
}

pub fn format_message(
    m: &Value,
    names: &Names,
    me: &str,
    describe: &dyn Fn(&str, &str) -> Option<String>,
) -> Value {
    let ct = m.get("contentType").cloned().unwrap_or(json!(0));
    let ct_num = ct.as_i64();
    let meta = m
        .get("contentMetadata")
        .filter(|v| truthy(Some(v)))
        .cloned()
        .unwrap_or(json!({}));
    let from = m.get("from");
    let mut out = Map::new();
    out.insert("id".into(), m.get("id").cloned().unwrap_or(Value::Null));
    out.insert(
        "time".into(),
        iso_time(first_truthy(m, &["deliveredTime", "createdTime"])).into(),
    );
    out.insert("from".into(), from.cloned().unwrap_or(Value::Null));
    out.insert("from_name".into(), name_of(names, from).into());
    out.insert(
        "is_me".into(),
        (from.and_then(Value::as_str) == Some(me)).into(),
    );
    out.insert("type".into(), content_type_name(&ct).into());
    out.insert("encrypted".into(), truthy(meta.get("e2eeVersion")).into());
    if truthy(m.get("_unsent")) {
        out.remove("encrypted");
        out.insert("unsent".into(), true.into());
        return Value::Object(out);
    }
    if let Some(err) = m.get("_e2eeError").filter(|v| truthy(Some(v))) {
        out.insert(
            "error".into(),
            format!("decrypt failed: {}", py_str(err)).into(),
        );
    }
    if let Some(rs) = m
        .get("_reactions")
        .filter(|v| truthy(Some(v)))
        .and_then(Value::as_array)
    {
        let list = rs.iter().map(|r| {
            let mut item = Map::new();
            item.insert(
                "from".into(),
                r.get("member_id").cloned().unwrap_or(Value::Null),
            );
            item.insert(
                "from_name".into(),
                name_of(names, r.get("member_id")).into(),
            );
            let kind = r
                .get("reaction_type")
                .filter(|v| truthy(Some(v)))
                .cloned()
                .unwrap_or(json!("custom"));
            item.insert("type".into(), kind);
            if let Some(custom) = r.get("custom_reaction").filter(|v| truthy(Some(v))) {
                item.insert("custom".into(), custom.clone());
            }
            item.insert(
                "time".into(),
                iso_time(r.get("reaction_time_millis")).into(),
            );
            Value::Object(item)
        });
        out.insert("reactions".into(), Value::Array(list.collect()));
    }
    let text = m.get("text");
    match ct_num {
        Some(0) if text.is_some_and(|t| !t.is_null()) => {
            out.insert("text".into(), text.cloned().unwrap_or(Value::Null));
        }
        Some(7) => {
            let field = |k: &str| meta.get(k).map_or_else(String::new, py_str);
            let (pkg, sid) = (field("STKPKGID"), field("STKID"));
            let desc = describe(&pkg, &sid);
            let label = match &desc {
                Some(d) => format!("[sticker: {d}]"),
                None => format!("[sticker {pkg}/{sid}]"),
            };
            out.insert("text".into(), label.into());
            let mut sticker = Map::new();
            sticker.insert("package_id".into(), pkg.into());
            sticker.insert("sticker_id".into(), sid.into());
            match desc {
                Some(d) => sticker.insert("description".into(), d.into()),
                None => sticker.insert("described".into(), false.into()),
            };
            out.insert("sticker".into(), Value::Object(sticker));
        }
        Some(14) => {
            let name = meta.get("FILE_NAME").map_or_else(String::new, py_str);
            out.insert("text".into(), format!("[file {name}]").into());
        }
        Some(15) if truthy(m.get("location")) => {
            let loc = &m["location"];
            let label = first_truthy(loc, &["title", "address"])
                .map(py_str)
                .unwrap_or_default();
            out.insert("text".into(), format!("[location {label}]").into());
        }
        _ if truthy(text) => {
            out.insert("text".into(), text.cloned().unwrap_or(Value::Null));
        }
        _ => {}
    }
    if ct_num.is_some_and(|c| MEDIA_TYPES.contains(&c)) {
        out.insert("media".into(), true.into());
    }
    if let Some(related) = m.get("relatedMessageId").filter(|v| truthy(Some(v))) {
        let forward = m.get("messageRelationType").and_then(Value::as_i64) == Some(0);
        out.insert(
            if forward {
                "forwarded_from"
            } else {
                "reply_to"
            }
            .into(),
            related.clone(),
        );
    }
    let ms = mentionees(m);
    if !ms.is_empty() {
        let labels = ms.iter().map(|x| {
            if x.get("A").is_some() {
                return json!("@all");
            }
            let mid = x.get("M").cloned().unwrap_or(Value::Null);
            mid.as_str()
                .and_then(|m| names.get(m))
                .map_or(mid.clone(), |n| json!(n))
        });
        out.insert("mentions".into(), Value::Array(labels.collect()));
        let me_mentioned = ms
            .iter()
            .any(|x| x.get("A").is_some() || x.get("M").and_then(Value::as_str) == Some(me));
        out.insert("mentions_me".into(), me_mentioned.into());
    }
    Value::Object(out)
}

pub fn sniff_ext(data: &[u8]) -> Option<&'static str> {
    const SIGS: [(&[u8], &str); 4] = [
        (b"\x89PNG", ".png"),
        (b"\xff\xd8\xff", ".jpg"),
        (b"GIF8", ".gif"),
        (b"%PDF", ".pdf"),
    ];
    if let Some((_, ext)) = SIGS.iter().find(|(sig, _)| data.starts_with(sig)) {
        return Some(ext);
    }
    if data.get(..4) == Some(b"RIFF") && data.get(8..12) == Some(b"WEBP") {
        return Some(".webp");
    }
    (data.get(4..8) == Some(b"ftyp")).then_some(".mp4")
}

pub fn ext_by_mime(mime: &str) -> Option<&'static str> {
    Some(match mime {
        "image/jpeg" => ".jpg",
        "image/png" => ".png",
        "image/gif" => ".gif",
        "image/webp" => ".webp",
        "video/mp4" => ".mp4",
        "audio/mp4" => ".m4a",
        "audio/aac" => ".aac",
        "audio/mpeg" => ".mp3",
        "application/pdf" => ".pdf",
        _ => return None,
    })
}

pub fn safe_name(name: &str) -> String {
    let limit = if cfg!(windows) { 80 } else { 120 };
    let strip = |s: &str| s.trim_matches([' ', '.']).to_string();
    let keep: String = name
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || " ._-()[]".contains(c) {
                c
            } else {
                '_'
            }
        })
        .collect();
    let keep = strip(&strip(&keep).chars().take(limit).collect::<String>());
    let keep = if keep.is_empty() {
        "file".to_string()
    } else {
        keep
    };
    let stem = keep.split('.').next().unwrap_or_default().to_uppercase();
    let reserved = WIN_RESERVED.contains(&stem.as_str())
        || ["COM", "LPT"].iter().any(|p| {
            stem.strip_prefix(p)
                .is_some_and(|d| matches!(d, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9"))
        });
    if reserved {
        format!("_{keep}")
    } else {
        keep
    }
}
