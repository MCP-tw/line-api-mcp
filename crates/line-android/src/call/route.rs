use line_core::thrift::{CompactType, ThriftValue};
use serde_json::Value;

use super::planet::crypto::{decode_mp_key, sha256};
use super::Error;
use crate::session::Session;

pub const CALL_PATH: &str = "/V4";
const CALL_TYPE_AUDIO: i32 = 1;
const OP_NOTIFIED_RECEIVED_CALL: i64 = 50;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Route {
    pub host: String,
    pub port: u16,
    pub peer_pub: [u8; 33],
    pub to_mid: String,
    pub from_token: String,
    pub from_zone: Option<String>,
    pub to_zone: Option<String>,
    pub stid: Option<String>,
    pub fake_call: bool,
}

fn comm_mpkey(comm_param: &str) -> Result<[u8; 33], Error> {
    let comm: Value = serde_json::from_str(if comm_param.is_empty() {
        "{}"
    } else {
        comm_param
    })
    .map_err(|e| Error::Protocol(format!("CallRoute.commParam: {e}")))?;
    let mpkey = comm
        .get("mpkey")
        .and_then(Value::as_str)
        .ok_or_else(|| Error::Protocol("CallRoute.commParam.mpkey missing".into()))?;
    decode_mp_key(mpkey)
}

fn field(v: &ThriftValue, id: i16) -> Option<&ThriftValue> {
    match v {
        ThriftValue::Struct(f) => f.iter().rev().find(|(i, _)| *i == id).map(|(_, v)| v),
        _ => None,
    }
}

fn text(v: &ThriftValue, id: i16) -> Option<String> {
    match field(v, id)? {
        ThriftValue::String(s) => Some(s.clone()),
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        _ => None,
    }
}

impl Route {
    pub fn from_thrift(v: &ThriftValue) -> Result<Self, Error> {
        let address = text(v, 3).unwrap_or_default();
        let host = address.split(',').next().unwrap_or_default().to_string();
        if host.is_empty() {
            return Err(Error::Protocol("CallRoute: no voipAddress".into()));
        }
        let port = match field(v, 4) {
            Some(ThriftValue::I32(p)) => u16::try_from(*p).ok().filter(|&p| p > 0),
            _ => None,
        }
        .ok_or_else(|| Error::Protocol("CallRoute: no voipUdpPort".into()))?;
        Ok(Self {
            host,
            port,
            peer_pub: comm_mpkey(&text(v, 12).unwrap_or_default())?,
            to_mid: text(v, 10).unwrap_or_default(),
            from_token: text(v, 1).unwrap_or_default(),
            from_zone: text(v, 6),
            to_zone: text(v, 7),
            stid: text(v, 13),
            fake_call: matches!(field(v, 8), Some(ThriftValue::Bool(true))),
        })
    }
}

pub fn acquire(session: &Session, to: &str) -> Result<Route, Error> {
    let env = ThriftValue::Map(
        CompactType::Binary,
        CompactType::Binary,
        vec![(
            ThriftValue::String("devname".into()),
            ThriftValue::String("Android".into()),
        )],
    );
    let params = [
        (2, ThriftValue::String(to.into())),
        (3, ThriftValue::I32(CALL_TYPE_AUDIO)),
        (4, env),
    ];
    let res = session.call_path(CALL_PATH, "acquireCallRoute", &params)?;
    Route::from_thrift(&res.unwrap_or(ThriftValue::Struct(Vec::new())))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct IncomingCall {
    pub call_id: String,
    pub caller: String,
    pub local_mid: String,
    pub created_at: i64,
    pub route: Route,
    pub credential: [u8; 32],
}

fn user_mid(s: &str) -> bool {
    s.len() == 33
        && s.starts_with('u')
        && s[1..]
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn token(v: Option<&Value>) -> Option<&str> {
    v?.as_str().filter(|s| {
        (1..=128).contains(&s.len())
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    })
}

fn hosts(s: &str) -> bool {
    s.len() <= 1024
        && s.split(',').all(|h| {
            (1..=253).contains(&h.len())
                && h.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b":.-".contains(&b))
        })
}

fn absent(v: Option<&Value>) -> bool {
    matches!(v, None | Some(Value::Null)) || v.and_then(Value::as_str) == Some("")
}

fn json_object(v: Option<&Value>) -> Option<serde_json::Map<String, Value>> {
    let s = v?.as_str().filter(|s| s.len() <= 32768)?;
    match serde_json::from_str(s).ok()? {
        Value::Object(m) => Some(m),
        _ => None,
    }
}

impl IncomingCall {
    pub fn parse(op: &Value, local_mid: &str) -> Option<Self> {
        let caller = op.get("param1")?.as_str()?;
        let is_call = match op.get("type")? {
            Value::Number(n) => n.as_i64() == Some(OP_NOTIFIED_RECEIVED_CALL),
            Value::String(s) => s == "NOTIFIED_RECEIVED_CALL",
            _ => false,
        };
        if !is_call || !user_mid(caller) || !user_mid(local_mid) || caller == local_mid {
            return None;
        }
        let from_token = token(op.get("param2"))?;
        let p = json_object(op.get("param3"))?;
        if p.get("k")?.as_str()? != "CA"
            || !absent(p.get("g"))
            || !absent(p.get("sei"))
            || p.get("n")?.as_str()? != from_token
        {
            return None;
        }
        let call_id = token(p.get("vs"))?;
        let from_zone = token(p.get("vfz"))?;
        let to_zone = token(p.get("vtz"))?;
        let host_list = p.get("h")?.as_str().filter(|h| hosts(h))?;
        let host6 = p.get("hv6");
        if !absent(host6) && !host6.and_then(Value::as_str).is_some_and(hosts) {
            return None;
        }
        let port = match p.get("p")? {
            Value::Number(n) => n.as_u64(),
            Value::String(s)
                if (1..=5).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit()) =>
            {
                s.parse().ok()
            }
            _ => None,
        }
        .and_then(|p| u16::try_from(p).ok())
        .filter(|&p| p > 0)?;
        let mpkey = json_object(p.get("vc"))?
            .get("mpkey")?
            .as_str()
            .map(decode_mp_key)?
            .ok()?;
        let created_at = op.get("createdTime")?.as_i64().filter(|&t| t > 0)?;
        Some(Self {
            call_id: call_id.to_string(),
            caller: caller.to_string(),
            local_mid: local_mid.to_string(),
            created_at,
            route: Route {
                host: host_list.split(',').next()?.to_string(),
                port,
                peer_pub: mpkey,
                to_mid: caller.to_string(),
                from_token: from_token.to_string(),
                from_zone: Some(from_zone.to_string()),
                to_zone: Some(to_zone.to_string()),
                stid: None,
                fake_call: false,
            },
            credential: credential(caller, local_mid, from_token, call_id),
        })
    }
}

pub fn credential(initiator: &str, responder: &str, token: &str, cid: &str) -> [u8; 32] {
    sha256(format!("{initiator}::{responder}::{token}::{cid}").as_bytes())
}
