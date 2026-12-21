use std::sync::Mutex;

use line_core::error::{LineError, Result};
use line_core::thrift::{CompactType, ThriftValue};
use serde::de::DeserializeOwned;
use serde_json::Value;

use super::lock;
use super::value::{s, text};
use crate::e2ee::{self, GroupSharedKey, KeyServer, Negotiation, PublicKey};
use crate::session::{self, Params, Session};
use crate::structs::convert_struct;

impl session::E2ee for Mutex<e2ee::E2ee> {
    fn own_key_usable(&self) -> bool {
        !lock(self).own_key_dropped()
    }
}

fn line_error(e: session::Error) -> LineError {
    match e.native().and_then(|n| n.code) {
        Some(code) => LineError::with_code(e.to_string(), code),
        None => LineError::new(e.to_string()),
    }
}

fn decode<T: DeserializeOwned>(v: Option<&ThriftValue>, name: &str) -> Result<T> {
    let value = v.map_or(Value::Null, |v| convert_struct(v, name));
    serde_json::from_value(value).map_err(|e| LineError::new(format!("{name}: {e}")))
}

impl Session {
    fn key_call(&self, method: &str, params: &Params) -> Result<Option<ThriftValue>> {
        self.call(method, params).map_err(line_error)
    }
}

impl KeyServer for Session {
    fn negotiate_e2ee_public_key(&self, mid: &str) -> Result<Negotiation> {
        decode(
            self.key_call("negotiateE2EEPublicKey", &[(2, s(mid))])?
                .as_ref(),
            "E2EENegotiationResult",
        )
    }

    fn get_e2ee_public_key(&self, mid: &str, key_version: i32, key_id: i32) -> Result<PublicKey> {
        let params = [
            (2, s(mid)),
            (3, ThriftValue::I32(key_version)),
            (4, ThriftValue::I32(key_id)),
        ];
        decode(
            self.key_call("getE2EEPublicKey", &params)?.as_ref(),
            "E2EEPublicKey",
        )
    }

    fn get_last_e2ee_public_keys(&self, chat_mid: &str) -> Result<Vec<(String, PublicKey)>> {
        let Some(ThriftValue::Map(_, _, entries)) =
            self.key_call("getLastE2EEPublicKeys", &[(2, s(chat_mid))])?
        else {
            return Ok(Vec::new());
        };
        entries
            .iter()
            .map(|(k, v)| {
                Ok((
                    text(Some(k)).unwrap_or_default(),
                    decode(Some(v), "E2EEPublicKey")?,
                ))
            })
            .collect()
    }

    fn get_last_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
    ) -> Result<Option<GroupSharedKey>> {
        let params = [(2, ThriftValue::I32(key_version)), (3, s(chat_mid))];
        self.key_call("getLastE2EEGroupSharedKey", &params)?
            .map(|v| decode(Some(&v), "E2EEGroupSharedKey"))
            .transpose()
    }

    fn get_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        group_key_id: i32,
    ) -> Result<GroupSharedKey> {
        let params = [
            (2, ThriftValue::I32(key_version)),
            (3, s(chat_mid)),
            (4, ThriftValue::I32(group_key_id)),
        ];
        decode(
            self.key_call("getE2EEGroupSharedKey", &params)?.as_ref(),
            "E2EEGroupSharedKey",
        )
    }

    fn register_e2ee_group_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        members: &[String],
        key_ids: &[i32],
        wrapped: &[Vec<u8>],
    ) -> Result<GroupSharedKey> {
        let params = [
            (2, ThriftValue::I32(key_version)),
            (3, s(chat_mid)),
            (
                4,
                ThriftValue::List(
                    CompactType::Binary,
                    members.iter().map(|m| s(m.as_str())).collect(),
                ),
            ),
            (
                5,
                ThriftValue::List(
                    CompactType::I32,
                    key_ids.iter().map(|&k| ThriftValue::I32(k)).collect(),
                ),
            ),
            (
                6,
                ThriftValue::List(
                    CompactType::Binary,
                    wrapped.iter().cloned().map(ThriftValue::Binary).collect(),
                ),
            ),
        ];
        decode(
            self.key_call("registerE2EEGroupKey", &params)?.as_ref(),
            "E2EEGroupSharedKey",
        )
    }
}
