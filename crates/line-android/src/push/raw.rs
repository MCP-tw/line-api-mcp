use std::time::{SystemTime, UNIX_EPOCH};

use line_core::thrift::{CompactType, ThriftValue};
use serde_json::{Map, Value};

pub fn field(v: &ThriftValue, id: i16) -> Option<&ThriftValue> {
    match v {
        ThriftValue::Struct(fields) => fields
            .iter()
            .rev()
            .find(|(fid, _)| *fid == id)
            .map(|(_, v)| v),
        _ => None,
    }
}

pub fn text(v: &ThriftValue) -> Option<String> {
    match v {
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        ThriftValue::String(s) => Some(s.clone()),
        _ => None,
    }
}

pub fn field_text(v: &ThriftValue, id: i16) -> Option<String> {
    field(v, id).and_then(text)
}

pub fn items(v: Option<&ThriftValue>) -> &[ThriftValue] {
    match v {
        Some(ThriftValue::List(_, items) | ThriftValue::Set(_, items)) => items,
        _ => &[],
    }
}

pub fn int(v: &ThriftValue) -> Option<i64> {
    match *v {
        ThriftValue::Bool(b) => Some(i64::from(b)),
        ThriftValue::Byte(n) => Some(n.into()),
        ThriftValue::I16(n) => Some(n.into()),
        ThriftValue::I32(n) => Some(n.into()),
        ThriftValue::I64(n) => Some(n),
        _ => None,
    }
}

pub fn truthy(v: Option<&ThriftValue>) -> bool {
    match v {
        None => false,
        Some(ThriftValue::Bool(b)) => *b,
        Some(ThriftValue::Double(d)) => *d != 0.0,
        Some(ThriftValue::Binary(b)) => !b.is_empty(),
        Some(ThriftValue::String(s)) => !s.is_empty(),
        Some(ThriftValue::List(_, i) | ThriftValue::Set(_, i)) => !i.is_empty(),
        Some(ThriftValue::Map(_, _, e)) => !e.is_empty(),
        Some(ThriftValue::Struct(f)) => !f.is_empty(),
        Some(other) => int(other) != Some(0),
    }
}

pub fn is_struct(v: Option<&ThriftValue>) -> bool {
    matches!(v, Some(ThriftValue::Struct(_)))
}

pub fn to_json(v: &ThriftValue) -> Value {
    match v {
        ThriftValue::Bool(b) => Value::Bool(*b),
        ThriftValue::Double(d) => Value::from(*d),
        ThriftValue::Binary(_) | ThriftValue::String(_) => {
            Value::String(text(v).unwrap_or_default())
        }
        ThriftValue::List(_, items) | ThriftValue::Set(_, items) => {
            Value::Array(items.iter().map(to_json).collect())
        }
        ThriftValue::Map(_, _, entries) => Value::Object(
            entries
                .iter()
                .map(|(k, v)| {
                    (
                        text(k).unwrap_or_else(|| int(k).unwrap_or_default().to_string()),
                        to_json(v),
                    )
                })
                .collect(),
        ),
        ThriftValue::Struct(fields) => Value::Object(
            fields
                .iter()
                .map(|(id, v)| (id.to_string(), to_json(v)))
                .collect::<Map<_, _>>(),
        ),
        other => int(other).map_or(Value::Null, Value::from),
    }
}

pub fn strings<S: AsRef<str>>(items: &[S]) -> ThriftValue {
    ThriftValue::List(
        CompactType::Binary,
        items
            .iter()
            .map(|s| ThriftValue::String(s.as_ref().to_string()))
            .collect(),
    )
}

pub fn mid_structs<S: AsRef<str>>(mids: &[S]) -> ThriftValue {
    ThriftValue::List(
        CompactType::Struct,
        mids.iter()
            .map(|m| ThriftValue::Struct(vec![(1, ThriftValue::String(m.as_ref().to_string()))]))
            .collect(),
    )
}

pub fn py_int(s: &str) -> Option<i64> {
    let s = s.trim();
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    let valid = !digits.is_empty()
        && !digits.starts_with('_')
        && !digits.ends_with('_')
        && !digits.contains("__")
        && digits.bytes().all(|b| b.is_ascii_digit() || b == b'_');
    if !valid {
        return None;
    }
    let n: i64 = digits.replace('_', "").parse().ok()?;
    Some(if s.starts_with('-') { -n } else { n })
}

pub fn json_truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

pub fn json_int(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f as i64))
            .unwrap_or(0),
        Some(Value::String(s)) => py_int(s).unwrap_or(0),
        Some(Value::Bool(b)) => i64::from(*b),
        _ => 0,
    }
}

pub fn json_str<'a>(v: &'a Value, key: &str) -> Option<&'a str> {
    v.get(key).and_then(Value::as_str)
}

pub fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as i64)
}
