use line_core::thrift::{CompactType, ThriftValue};
use serde_json::Value;

pub fn s(v: impl Into<String>) -> ThriftValue {
    ThriftValue::String(v.into())
}

pub fn st(fields: Vec<(i16, ThriftValue)>) -> ThriftValue {
    ThriftValue::Struct(fields)
}

pub fn strings<'a>(items: impl IntoIterator<Item = &'a str>) -> ThriftValue {
    ThriftValue::List(CompactType::Binary, items.into_iter().map(s).collect())
}

pub fn field(v: Option<&ThriftValue>, id: i16) -> Option<&ThriftValue> {
    match v? {
        ThriftValue::Struct(fields) => fields.iter().rev().find(|(f, _)| *f == id).map(|(_, v)| v),
        _ => None,
    }
}

pub fn has(v: Option<&ThriftValue>, id: i16) -> bool {
    field(v, id).is_some()
}

pub fn is_struct(v: Option<&ThriftValue>) -> bool {
    matches!(v, Some(ThriftValue::Struct(_)))
}

pub fn non_empty_struct(v: Option<&ThriftValue>) -> bool {
    matches!(v, Some(ThriftValue::Struct(f)) if !f.is_empty())
}

pub fn text(v: Option<&ThriftValue>) -> Option<String> {
    match v? {
        ThriftValue::String(s) => Some(s.clone()),
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        _ => None,
    }
}

pub fn int(v: Option<&ThriftValue>) -> Option<i64> {
    match v? {
        ThriftValue::Byte(n) => Some(i64::from(*n)),
        ThriftValue::I16(n) => Some(i64::from(*n)),
        ThriftValue::I32(n) => Some(i64::from(*n)),
        ThriftValue::I64(n) => Some(*n),
        ThriftValue::Bool(b) => Some(i64::from(*b)),
        _ => None,
    }
}

pub fn items(v: Option<&ThriftValue>) -> &[ThriftValue] {
    match v {
        Some(ThriftValue::List(_, items) | ThriftValue::Set(_, items)) => items,
        _ => &[],
    }
}

pub fn raw(v: Option<&ThriftValue>) -> Value {
    match v {
        Some(ThriftValue::Bool(b)) => Value::Bool(*b),
        Some(ThriftValue::String(_) | ThriftValue::Binary(_)) => text(v).into(),
        Some(other) => int(Some(other)).map_or(Value::Null, Value::from),
        None => Value::Null,
    }
}

pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

pub fn first_truthy<'a>(
    candidates: impl IntoIterator<Item = Option<&'a Value>>,
) -> Option<&'a Value> {
    candidates.into_iter().flatten().find(|v| truthy(v))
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

pub fn str_or_empty(v: Option<&Value>) -> String {
    v.filter(|v| truthy(v)).map(py_str).unwrap_or_default()
}

pub fn py_int(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .unwrap_or_else(|| n.as_f64().map_or(0, |f| f as i64)),
        Some(Value::Bool(b)) => i64::from(*b),
        Some(Value::String(s)) => s.trim().parse().unwrap_or(0),
        _ => 0,
    }
}

pub fn py_repr(s: &str) -> String {
    if s.contains('\'') && !s.contains('"') {
        format!("\"{s}\"")
    } else {
        format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'"))
    }
}

pub fn object(v: Option<&Value>) -> &serde_json::Map<String, Value> {
    static EMPTY: std::sync::OnceLock<serde_json::Map<String, Value>> = std::sync::OnceLock::new();
    v.and_then(Value::as_object)
        .unwrap_or_else(|| EMPTY.get_or_init(serde_json::Map::new))
}
