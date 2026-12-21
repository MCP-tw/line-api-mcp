use line_store::Reaction;
use serde_json::Value;

use super::ops::{created, param_raw};
use super::raw::py_int;
use super::{Error, Event, Processor, Result, Talk};

const PREDEFINED_REACTION: [(i64, &str); 6] = [
    (2, "nice"),
    (3, "love"),
    (4, "fun"),
    (5, "amazing"),
    (6, "sad"),
    (7, "omg"),
];
const NULL_BY_PROTOCOL: &str = "This should not be null by server protocol.";

impl<T: Talk> Processor<T> {
    pub(super) fn send_reaction(&mut self, op: &Value) -> Result<Option<Event>> {
        if self.account.mid.is_empty() {
            return Ok(None);
        }
        let me = self.account.mid.clone();
        self.reaction(op, &me)
    }

    pub(super) fn notified_send_reaction(&mut self, op: &Value) -> Result<Option<Event>> {
        let reactor =
            param_raw(op, "param3").ok_or_else(|| Error::Invalid(NULL_BY_PROTOCOL.into()))?;
        self.reaction(op, reactor)
    }

    fn reaction(&self, op: &Value, reactor: &str) -> Result<Option<Event>> {
        let data = param_raw(op, "param2")
            .filter(|s| !s.is_empty())
            .and_then(|s| serde_json::from_str::<Value>(s).ok());
        let chat = data
            .as_ref()
            .and_then(|d| d.get("chatMid"))
            .and_then(Value::as_str);
        let null = || Error::Invalid(NULL_BY_PROTOCOL.into());
        let chat = chat.ok_or_else(null)?.to_string();
        let sid = param_raw(op, "param1").and_then(py_int).ok_or_else(null)?;
        if sid == -1 || sid == 0 {
            return Ok(None);
        }
        let event = |removed, reaction, custom| Event::Reaction {
            chat_id: chat.clone(),
            message_id: sid.to_string(),
            member: reactor.to_string(),
            removed,
            reaction,
            custom,
        };
        let messages = self.account.messages();
        let Some(curr) = data
            .as_ref()
            .and_then(|d| d.get("curr"))
            .filter(|c| c.is_object())
        else {
            messages.delete_reaction(sid, reactor)?;
            return Ok(Some(event(Some(true), None, None)));
        };
        let code = org_json_opt_int(curr, "predefinedReactionType");
        let kind = PREDEFINED_REACTION
            .iter()
            .find(|(c, _)| *c == code)
            .map(|(_, k)| *k);
        let custom = kind.is_none().then(|| org_json(curr));
        messages.put_reaction(
            sid,
            &chat,
            &Reaction {
                member_id: reactor.to_string(),
                reaction_time_millis: created(op),
                reaction_type: kind.unwrap_or_default().to_string(),
                custom_reaction: custom.clone(),
            },
        )?;
        Ok(Some(event(
            None,
            Some(kind.unwrap_or("custom").to_string()),
            custom,
        )))
    }
}

pub fn org_json_opt_int(obj: &Value, key: &str) -> i64 {
    match obj.get(key) {
        Some(Value::Number(n)) => n
            .as_i64()
            .unwrap_or_else(|| n.as_f64().map_or(0, |f| f as i64)),
        Some(Value::String(s)) => s
            .trim()
            .parse::<f64>()
            .ok()
            .filter(|f| f.is_finite())
            .map_or(0, |f| f as i64),
        _ => 0,
    }
}

pub fn org_json(v: &Value) -> String {
    let mut out = String::new();
    write_org_json(&mut out, v);
    out
}

fn write_org_json(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => match (n.as_i64(), n.as_u64(), n.as_f64()) {
            (Some(i), _, _) => out.push_str(&i.to_string()),
            (_, Some(u), _) => out.push_str(&u.to_string()),
            (_, _, Some(f)) => out.push_str(&number(f)),
            _ => out.push_str(&n.to_string()),
        },
        Value::String(s) => write_str(out, s),
        Value::Array(items) => {
            out.push('[');
            for (i, x) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_org_json(out, x);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (k, x)) in map.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_str(out, k);
                out.push(':');
                write_org_json(out, x);
            }
            out.push('}');
        }
    }
}

fn number(f: f64) -> String {
    if f.is_finite() && f == f.trunc() {
        return format!("{f:.0}");
    }
    let exp = format!("{f:e}");
    let (mantissa, e) = exp.split_once('e').unwrap_or((&exp, "0"));
    let e: i32 = e.parse().unwrap_or(0);
    if (-4..16).contains(&e) {
        f.to_string()
    } else {
        format!("{mantissa}e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs())
    }
}

fn write_str(out: &mut String, s: &str) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' | '\\' | '/' => {
                out.push('\\');
                out.push(ch);
            }
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\u{c}' => out.push_str("\\f"),
            c if c <= '\u{1f}' || c == '\u{2028}' || c == '\u{2029}' => {
                out.push_str(&format!("\\u{:04x}", c as u32))
            }
            c => out.push(c),
        }
    }
    out.push('"');
}
