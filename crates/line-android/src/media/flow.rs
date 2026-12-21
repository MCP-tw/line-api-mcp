use line_core::thrift::ThriftValue;
use line_store::{AccountConfig, MediaFlow, FLOW_KEYS};
use serde_json::Value;

use super::client::{pair, Pairs, Result};
use super::obs::{AUDIO, FILE, FLOW_V1, IMAGE, VIDEO};
use super::{Media, MediaError};
use crate::e2ee::E2ee;
use crate::structs;

pub const WHITELIST_KEY: &str = "function.file.extension.whitelist";

impl Media {
    pub fn message_flow(&self, chat_mid: &str, content_type: i32) -> Result<i32> {
        let key = FLOW_KEYS.iter().find(|(ct, _)| *ct == content_type).map(|(_, k)| *k);
        let enabled = key.is_some_and(|k| self.session.config().flag(k));
        if !enabled || !chat_mid.starts_with(['u', 'c', 'r']) {
            return Ok(FLOW_V1);
        }
        let now_ms = (self.clock.now() * 1000.0) as i64;
        if let Some(row) = self.session.config().media_flow(chat_mid, Some(now_ms))? {
            return Ok(row.for_content_type(content_type).filter(|&f| f != 0).unwrap_or(1) as i32);
        }
        let request = ThriftValue::Struct(vec![(1, ThriftValue::String(chat_mid.to_string()))]);
        let answer = match self.session.call("determineMediaMessageFlow", &[(1, request)]) {
            Ok(answer) => answer,
            Err(e) if e.is_request_failure() => {
                self.session.config().delete_media_flow(chat_mid)?;
                return Err(MediaError::FlowFailed(format!(
                    "determineMediaMessageFlow failed ({e}); the app fails the message here"
                )));
            }
            Err(e) => return Err(e.into()),
        };
        let res = answer.map(|v| structs::convert_struct(&v, "DetermineMediaMessageFlowResponse"));
        let Some(Value::Object(res)) = res else {
            self.session.config().delete_media_flow(chat_mid)?;
            return Err(MediaError::FlowFailed(
                "determineMediaMessageFlow returned nothing; the app fails the message here".into(),
            ));
        };
        let flow_map = res.get("flowMap").and_then(Value::as_object);
        let flow = |ct: i32| {
            flow_map
                .and_then(|m| m.get(&ct.to_string()))
                .and_then(Value::as_i64)
                .filter(|f| matches!(f, 1 | 2))
                .unwrap_or(1)
        };
        let ttl = res.get("cacheTtlMillis").and_then(Value::as_i64).unwrap_or(0);
        let row = MediaFlow {
            image: flow(IMAGE),
            video: flow(VIDEO),
            audio: flow(AUDIO),
            file: flow(FILE),
            expires_at: now_ms + ttl,
        };
        self.session.config().save_media_flow(chat_mid, &row)?;
        Ok(row.for_content_type(content_type).unwrap_or(1) as i32)
    }

    pub fn mute_metadata(&self) -> Pairs {
        mute_metadata(&self.session.config())
    }

    pub fn file_extension_whitelist(&self) -> String {
        self.session.config().current().get(WHITELIST_KEY).cloned().unwrap_or_default()
    }

    pub fn video_transcoding_policy(&self) -> Option<String> {
        self.session.config().current().get(super::video::POLICY_KEY).cloned()
    }
}

pub fn mute_metadata(config: &AccountConfig) -> Pairs {
    let mut meta = Vec::new();
    if config.flag("function.premium.common.service") && config.flag("function.premium.common.mute_message") {
        meta.push(pair("PREMIUM_MUTE_MESSAGE", "false"));
    }
    meta.push(pair("NOTIFICATION_DISABLED", "null"));
    meta
}

pub fn v2_refusal(e2ee: Option<&E2ee>, send_enabled: bool, chat_mid: &str, content_type: i32) -> Option<String> {
    let Some(e2ee) = e2ee else {
        return Some("no E2EE keys are loaded for this account".into());
    };
    if !send_enabled {
        return Some("E2EE is off for this account".into());
    }
    match e2ee.chat_state(chat_mid)? {
        None => Some("the chat negotiated as not encrypted".into()),
        Some(state) if !state.allowed_types.contains(&content_type) => {
            Some(format!("the chat's E2EE negotiation does not allow content type {content_type}"))
        }
        Some(_) => None,
    }
}
