use serde_json::{Map, Value};

use crate::pyjson::{repr, type_name};

enum Kind {
    Str,
    Int,
    Float,
    Bool,
    List(Box<Kind>),
    Optional(Box<Kind>),
    Union(Vec<(String, Kind)>),
}

impl Kind {
    fn of(schema: &Value) -> Kind {
        if let Some(any) = schema.get("anyOf").and_then(Value::as_array) {
            let kinds: Vec<&Value> = any
                .iter()
                .filter(|s| s.get("type") != Some(&Value::from("null")))
                .collect();
            if kinds.len() < any.len() {
                return Kind::Optional(Box::new(Kind::of(kinds[0])));
            }
            return Kind::Union(
                kinds
                    .into_iter()
                    .map(|s| (Kind::of(s).tag(), Kind::of(s)))
                    .collect(),
            );
        }
        match schema.get("type").and_then(Value::as_str) {
            Some("integer") => Kind::Int,
            Some("number") => Kind::Float,
            Some("boolean") => Kind::Bool,
            Some("array") => Kind::List(Box::new(Kind::of(&schema["items"]))),
            _ => Kind::Str,
        }
    }

    fn tag(&self) -> String {
        match self {
            Kind::Str => "str".into(),
            Kind::Int => "int".into(),
            Kind::Float => "float".into(),
            Kind::Bool => "bool".into(),
            Kind::List(item) => format!("list[{}]", item.tag()),
            Kind::Optional(inner) => format!("{} | None", inner.tag()),
            Kind::Union(kinds) => kinds
                .iter()
                .map(|(t, _)| t.as_str())
                .collect::<Vec<_>>()
                .join(" | "),
        }
    }
}

struct Issue {
    loc: String,
    kind: &'static str,
    message: &'static str,
    input: Value,
}

pub fn validate(
    tool: &str,
    schema: &Value,
    arguments: &Map<String, Value>,
) -> Result<Map<String, Value>, String> {
    let empty = Map::new();
    let properties = schema["properties"].as_object().unwrap_or(&empty);
    let required: Vec<&str> = schema["required"]
        .as_array()
        .map_or(vec![], |r| r.iter().filter_map(Value::as_str).collect());
    let mut parsed = arguments.clone();
    for (name, value) in parsed.iter_mut() {
        if let (Some(prop), Value::String(s)) = (properties.get(name), &*value) {
            if prop.get("type").and_then(Value::as_str) != Some("string")
                || prop.get("anyOf").is_some()
            {
                if let Ok(v @ (Value::Null | Value::Array(_) | Value::Object(_))) =
                    serde_json::from_str::<Value>(s)
                {
                    *value = v;
                }
            }
        }
    }
    let mut out = Map::new();
    let mut issues = Vec::new();
    for (name, prop) in properties {
        match parsed.get(name) {
            Some(value) => {
                if let Some(v) = check(&Kind::of(prop), value, name, &mut issues) {
                    out.insert(name.clone(), v);
                }
            }
            None if required.contains(&name.as_str()) => issues.push(Issue {
                loc: name.clone(),
                kind: "missing",
                message: "Field required",
                input: Value::Object(parsed.clone()),
            }),
            None => {
                out.insert(
                    name.clone(),
                    prop.get("default").cloned().unwrap_or(Value::Null),
                );
            }
        }
    }
    if issues.is_empty() {
        return Ok(out);
    }
    for issue in issues.iter_mut() {
        hide_secret(issue);
    }
    let mut text = format!(
        "Error executing tool {tool}: {} validation error{} for {tool}Arguments",
        issues.len(),
        if issues.len() == 1 { "" } else { "s" }
    );
    for i in issues {
        text.push_str(&format!(
            "\n{}\n  {} [type={}, input_value={}, input_type={}]\n    For further information visit https://errors.pydantic.dev/2.14/v/{}",
            i.loc,
            i.message,
            i.kind,
            truncate(&repr(&i.input)),
            type_name(&i.input),
            i.kind
        ));
    }
    Err(text)
}

fn hide_secret(issue: &mut Issue) {
    const SECRET: &str = "password";
    const HIDDEN: &str = "********";
    if issue.loc == SECRET || issue.loc.starts_with("password.") {
        issue.input = HIDDEN.into();
    } else if let Value::Object(args) = &mut issue.input {
        if let Some(v) = args.get_mut(SECRET) {
            *v = HIDDEN.into();
        }
    }
}

fn truncate(s: &str) -> String {
    let chars: Vec<char> = s.chars().collect();
    if chars.len() <= 50 {
        return s.to_string();
    }
    let head: String = chars[..25].iter().collect();
    let tail: String = chars[chars.len() - 24..].iter().collect();
    format!("{head}...{tail}")
}

fn check(kind: &Kind, value: &Value, loc: &str, issues: &mut Vec<Issue>) -> Option<Value> {
    let fail = |issues: &mut Vec<Issue>, kind, message| {
        issues.push(Issue {
            loc: loc.to_string(),
            kind,
            message,
            input: value.clone(),
        });
        None
    };
    match kind {
        Kind::Str => match value {
            Value::String(_) => Some(value.clone()),
            _ => fail(issues, "string_type", "Input should be a valid string"),
        },
        Kind::Int => match int(value) {
            Ok(i) => Some(Value::from(i)),
            Err((kind, message)) => fail(issues, kind, message),
        },
        Kind::Float => match float(value) {
            Ok(f) => Some(Value::from(f)),
            Err((kind, message)) => fail(issues, kind, message),
        },
        Kind::Bool => match boolean(value) {
            Ok(b) => Some(Value::Bool(b)),
            Err((kind, message)) => fail(issues, kind, message),
        },
        Kind::List(item) => match value {
            Value::Array(items) => {
                let before = issues.len();
                let out: Vec<Value> = items
                    .iter()
                    .enumerate()
                    .filter_map(|(i, v)| check(item, v, &format!("{loc}.{i}"), issues))
                    .collect();
                (issues.len() == before).then_some(Value::Array(out))
            }
            _ => fail(issues, "list_type", "Input should be a valid list"),
        },
        Kind::Optional(inner) => match value {
            Value::Null => Some(Value::Null),
            _ => check(inner, value, loc, issues),
        },
        Kind::Union(kinds) => {
            let mut tried = Vec::new();
            for (tag, k) in kinds {
                let mut own = Vec::new();
                if let Some(v) = check(k, value, &format!("{loc}.{tag}"), &mut own) {
                    return Some(v);
                }
                tried.extend(own);
            }
            issues.extend(tried);
            None
        }
    }
}

type Failure = (&'static str, &'static str);

fn int(value: &Value) -> Result<i64, Failure> {
    const FRACTION: Failure = (
        "int_from_float",
        "Input should be a valid integer, got a number with a fractional part",
    );
    const SIZE: Failure = (
        "int_parsing_size",
        "Unable to parse input string as an integer, exceeded maximum size",
    );
    match value {
        Value::Bool(b) => Ok(*b as i64),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                return Ok(i);
            }
            let f = n.as_f64().unwrap_or(f64::NAN);
            if !f.is_finite() {
                Err(("finite_number", "Input should be a finite number"))
            } else if f.fract() != 0.0 {
                Err(FRACTION)
            } else if f.abs() >= 9.223_372_036_854_776e18 {
                Err(SIZE)
            } else {
                Ok(f as i64)
            }
        }
        Value::String(s) => {
            let t = s.trim();
            let (whole, fraction) = t.split_once('.').unwrap_or((t, ""));
            let digits = whole.strip_prefix(['+', '-']).unwrap_or(whole);
            if digits.is_empty()
                || !digits.bytes().all(|b| b.is_ascii_digit())
                || !fraction.bytes().all(|b| b == b'0')
            {
                return Err((
                    "int_parsing",
                    "Input should be a valid integer, unable to parse string as an integer",
                ));
            }
            whole.parse().map_err(|_| SIZE)
        }
        _ => Err(("int_type", "Input should be a valid integer")),
    }
}

fn float(value: &Value) -> Result<f64, Failure> {
    const PARSING: Failure = (
        "float_parsing",
        "Input should be a valid number, unable to parse string as a number",
    );
    let f = match value {
        Value::Bool(b) => f64::from(u8::from(*b)),
        Value::Number(n) => n.as_f64().unwrap_or(f64::NAN),
        Value::String(s) => s.trim().parse().map_err(|_| PARSING)?,
        _ => return Err(("float_type", "Input should be a valid number")),
    };
    if f.is_finite() {
        Ok(f)
    } else {
        Err(("finite_number", "Input should be a finite number"))
    }
}

fn boolean(value: &Value) -> Result<bool, Failure> {
    const PARSING: Failure = (
        "bool_parsing",
        "Input should be a valid boolean, unable to interpret input",
    );
    const TYPE: Failure = ("bool_type", "Input should be a valid boolean");
    match value {
        Value::Bool(b) => Ok(*b),
        Value::Number(n) => match (n.as_i64(), n.as_f64()) {
            (Some(0), _) => Ok(false),
            (Some(1), _) => Ok(true),
            (Some(_), _) => Err(PARSING),
            (None, Some(0.0)) => Ok(false),
            (None, Some(1.0)) => Ok(true),
            _ => Err(TYPE),
        },
        Value::String(s) => match s.to_lowercase().as_str() {
            "0" | "off" | "f" | "false" | "n" | "no" => Ok(false),
            "1" | "on" | "t" | "true" | "y" | "yes" => Ok(true),
            _ => Err(PARSING),
        },
        _ => Err(TYPE),
    }
}
