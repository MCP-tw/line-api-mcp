mod keychain;
mod logout;
mod qr;
mod status;

use std::time::Duration;

use line_core::thrift::ThriftValue;
use line_store::{Store, Tokens};
use serde_json::{json, Value};
use thiserror::Error;

use crate::config::AndroidTabletDevice;
use crate::transport::{self, Transport};

pub use keychain::{channel_key_iv, key_chain_hash, unwrap_key_chain, CurveKey, KeyChainError};
pub use logout::{logout, LogoutResult};
pub use qr::{
    qr_url, token_v3_to_json, LoginEvents, LoginResult, QrLogin, DEFAULT_POLL_COUNT,
    DEFAULT_POLL_INTERVAL,
};
pub use status::{qr_png, LoginState, LoginStatus, SharedStatus};

pub const NO_MID: &str = "LINE for Android needs the account's mid (saved at login); log in again";

#[derive(Debug, Error)]
pub enum Error {
    #[error(transparent)]
    Transport(#[from] transport::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error("{0}")]
    Timeout(String),
    #[error("{0}")]
    MissingField(i16),
    #[error("{NO_MID}")]
    NoMid,
    #[error("Not logged in")]
    NotLoggedIn,
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

pub trait Rpc {
    fn device(&self) -> &AndroidTabletDevice;

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>>;
}

impl Rpc for Transport {
    fn device(&self) -> &AndroidTabletDevice {
        &self.device
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        Transport::call(self, path, method, params, headers, timeout)
    }
}

pub fn has_saved_login(store: &Store) -> Result<bool> {
    Ok(store.tokens()?.is_some())
}

pub fn saved_login(store: &Store) -> Result<Tokens> {
    store
        .tokens()?
        .filter(|t| t.auth_token.as_deref().is_some_and(|s| !s.is_empty()))
        .ok_or(Error::NotLoggedIn)
}

fn last(fields: &[(i16, ThriftValue)], id: i16) -> Option<&ThriftValue> {
    fields.iter().rev().find(|(f, _)| *f == id).map(|(_, v)| v)
}

fn as_int(v: &ThriftValue) -> Option<i64> {
    match v {
        ThriftValue::Byte(n) => Some(i64::from(*n)),
        ThriftValue::I16(n) => Some(i64::from(*n)),
        ThriftValue::I32(n) => Some(i64::from(*n)),
        ThriftValue::I64(n) => Some(*n),
        _ => None,
    }
}

fn int(fields: &[(i16, ThriftValue)], id: i16) -> Option<i64> {
    last(fields, id).and_then(as_int)
}

fn value_text(v: &ThriftValue) -> Option<String> {
    match v {
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        ThriftValue::String(s) => Some(s.clone()),
        _ => None,
    }
}

fn text(fields: &[(i16, ThriftValue)], id: i16) -> Option<String> {
    last(fields, id).and_then(value_text)
}

fn json_value(v: &ThriftValue) -> Value {
    match v {
        ThriftValue::Double(d) => json!(d),
        ThriftValue::Bool(b) => json!(b),
        other => as_int(other)
            .map(Value::from)
            .or_else(|| value_text(other).map(Value::String))
            .unwrap_or(Value::Null),
    }
}
