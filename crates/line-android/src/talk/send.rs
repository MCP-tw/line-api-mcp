use std::collections::BTreeMap;

use line_core::error::LineError;
use line_core::thrift::{CompactType, ThriftValue};
use line_store::{MediaFlow, FLOW_KEYS};
use serde_json::{json, Map, Value};

use super::value::{py_str, s, truthy};
use super::{Error, Result, Talk};
use crate::compact::{self, CompactError};
use crate::e2ee::{E2eeError, MEDIA_CONTENT_TYPES};
use crate::structs::{convert_struct, MESSAGE_WRITE};
use crate::transport::NativeError;

const MAX_ATTEMPTS: u32 = 3;
const RETRY_ENCRYPT: i64 = 82;
const UPDATE_SENDER_KEY: i64 = 83;
const SENDER_DISABLED: i64 = 87;
const SENDER_NOT_ALLOWED: i64 = 89;
const RETRY_PLAIN: i64 = 98;
const RECREATE_GROUP_KEY: i64 = 99;
const GROUP_TOO_MANY_MEMBERS: i64 = 100;
const REFRESH_MEDIA_FLOW: i64 = 122;
const NOT_STICKER_OWNER: i64 = 32;
const RELATION_FORWARD: i64 = 0;
const RELATION_REPLY: i64 = 3;
const SERVICE_TALK: i64 = 1;
const CONTENT_TEXT: i32 = 0;
const CONTENT_IMAGE: i32 = 1;
const CONTENT_STICKER: i32 = 7;

const ENCRYPTION_REQUIRED: &str =
    "this message carries media key material and could not be encrypted \
(E2EE off, or the chat does not allow this content type); not sent";

#[derive(Debug, Clone, Default)]
pub struct Outgoing {
    pub to: String,
    pub text: Option<String>,
    pub content_type: i32,
    pub metadata: Map<String, Value>,
    pub reply_to: Option<String>,
    pub plain: bool,
    pub require_encrypted: bool,
    pub seq: Option<i64>,
    pub forward_from: Option<String>,
    pub location: Option<Value>,
}

impl Outgoing {
    pub fn text(to: &str, text: &str) -> Self {
        Self {
            to: to.into(),
            text: Some(text.into()),
            ..Self::default()
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SendOutcome {
    Resend { force: bool, code: Option<i64> },
    Failed { code: Option<i64> },
}

pub trait InflightSends: Send + Sync {
    fn register(&self, mid: &str, seq: i64, to: &str) -> u64;
    fn drop_entry(&self, mid: &str, seq: i64, entry: u64);
    fn respond(&self, mid: &str, seq: i64, entry: u64) -> Option<SendOutcome>;
}

pub trait MediaForward: Send + Sync {
    fn forward(&self, talk: &Talk, message: &Value, to: &str) -> Result<Value>;
}

pub(super) fn is_square(chat: &str) -> bool {
    chat.starts_with(['m', 't'])
}

fn string_map(meta: Option<&Value>) -> Option<BTreeMap<String, String>> {
    meta.and_then(Value::as_object).map(|m| {
        m.iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap_or_default().to_string()))
            .collect()
    })
}

fn chunk_bytes(v: &Value) -> Vec<u8> {
    v.as_array()
        .map(|a| {
            a.iter()
                .filter_map(Value::as_u64)
                .map(|b| b as u8)
                .collect()
        })
        .unwrap_or_default()
}

fn location_fields(v: &Value) -> Vec<(i16, ThriftValue)> {
    let text = |k: &str| v.get(k).and_then(Value::as_str).map(s);
    let double = |k: &str| v.get(k).and_then(Value::as_f64).map(ThriftValue::Double);
    [
        (1, text("title")),
        (2, text("address")),
        (3, double("latitude")),
        (4, double("longitude")),
        (5, text("phone")),
        (6, text("categoryId")),
        (
            7,
            v.get("provider")
                .and_then(Value::as_i64)
                .map(|p| ThriftValue::I32(p as i32)),
        ),
    ]
    .into_iter()
    .filter_map(|(id, value)| value.map(|value| (id, value)))
    .collect()
}

pub(super) fn message_fields(msg: &Value) -> Vec<(i16, ThriftValue)> {
    MESSAGE_WRITE
        .iter()
        .filter_map(|&(key, ftype, fid)| {
            let v = msg.get(key).filter(|v| !v.is_null())?;
            let value = match ftype {
                13 => ThriftValue::Map(
                    CompactType::Binary,
                    CompactType::Binary,
                    v.as_object()?
                        .iter()
                        .map(|(k, x)| (s(k.as_str()), s(py_str(x))))
                        .collect(),
                ),
                15 if key == "chunks" => ThriftValue::List(
                    CompactType::Binary,
                    v.as_array()?
                        .iter()
                        .map(|c| ThriftValue::Binary(chunk_bytes(c)))
                        .collect(),
                ),
                15 => ThriftValue::List(CompactType::Struct, Vec::new()),
                12 => ThriftValue::Struct(location_fields(v)),
                2 => ThriftValue::Bool(truthy(v)),
                3 => ThriftValue::Byte(v.as_i64()? as i8),
                8 => ThriftValue::I32(v.as_i64()? as i32),
                10 => ThriftValue::I64(v.as_i64()?),
                _ => s(py_str(v)),
            };
            Some((fid, value))
        })
        .collect()
}

impl Talk {
    pub fn e2ee_send_enabled(&self) -> Result<bool> {
        Ok(self.session.e2ee_send_enabled()?)
    }

    pub fn next_local_message_id(&self) -> Result<i64> {
        Ok(self.session.next_local_message_id()?)
    }

    pub fn send_mute_metadata(&self) -> Map<String, Value> {
        let config = self.session.config();
        let mut meta = Map::new();
        if config.flag("function.premium.common.service")
            && config.flag("function.premium.common.mute_message")
        {
            meta.insert("PREMIUM_MUTE_MESSAGE".into(), "false".into());
        }
        meta.insert("NOTIFICATION_DISABLED".into(), "null".into());
        meta
    }

    pub fn file_extension_whitelist(&self) -> String {
        self.session
            .config()
            .current()
            .get("function.file.extension.whitelist")
            .cloned()
            .unwrap_or_default()
    }

    pub fn video_transcoding_policy(&self) -> Option<String> {
        self.session
            .config()
            .current()
            .get("function.video.transcoding.policy")
            .cloned()
    }

    pub fn media_message_flow(&self, chat: &str, content_type: i32) -> Result<i64> {
        let key = FLOW_KEYS
            .iter()
            .find(|(ct, _)| *ct == content_type)
            .map(|(_, k)| *k);
        if !key.is_some_and(|k| self.session.config().flag(k)) || !chat.starts_with(['u', 'c', 'r'])
        {
            return Ok(1);
        }
        let now = self.now_ms();
        let cached = self.session.config().media_flow(chat, Some(now))?;
        if let Some(row) = cached {
            return Ok(row
                .for_content_type(content_type)
                .filter(|&v| v != 0)
                .unwrap_or(1));
        }
        let answer = self.session.call(
            "determineMediaMessageFlow",
            &[(1, ThriftValue::Struct(vec![(1, s(chat))]))],
        );
        let res = match answer {
            Ok(Some(v)) => convert_struct(&v, "DetermineMediaMessageFlowResponse"),
            Ok(None) => {
                self.session.config().delete_media_flow(chat)?;
                return Err(Error::MediaFlow(
                    "determineMediaMessageFlow returned nothing; the app fails the message here"
                        .into(),
                ));
            }
            Err(e) if e.is_request_failure() => {
                self.session.config().delete_media_flow(chat)?;
                return Err(Error::MediaFlow(format!(
                    "determineMediaMessageFlow failed ({e}); the app fails the message here"
                )));
            }
            Err(e) => return Err(e.into()),
        };
        let flow_of = |ct: i32| {
            res["flowMap"]
                .get(ct.to_string())
                .and_then(Value::as_i64)
                .filter(|v| matches!(v, 1 | 2))
                .unwrap_or(1)
        };
        let flow = MediaFlow {
            image: flow_of(1),
            video: flow_of(2),
            audio: flow_of(3),
            file: flow_of(14),
            expires_at: now + res["cacheTtlMillis"].as_i64().unwrap_or(0),
        };
        self.session.config().save_media_flow(chat, &flow)?;
        Ok(flow.for_content_type(content_type).unwrap_or(1))
    }

    pub fn v2_media_refusal(&self, chat: &str, content_type: i32) -> Result<Option<String>> {
        let Some(e2ee) = self.e2ee() else {
            return Ok(Some("no E2EE keys are loaded for this account".into()));
        };
        if !self.session.config().e2ee_send_enabled()? {
            return Ok(Some(
                "E2EE is off for this account: getSettings e2eeEnable and the server configuration \
function.e2ee == \"Y\" are both needed"
                    .into(),
            ));
        }
        Ok(match e2ee.chat_state(chat) {
            Some(None) => Some("the chat negotiated as not encrypted".into()),
            Some(Some(info)) if !info.allowed_types.contains(&content_type) => Some(format!(
                "the chat's E2EE negotiation does not allow content type {content_type}"
            )),
            _ => None,
        })
    }

    pub(super) fn build_message(&self, out: &Outgoing) -> Value {
        let mut meta: Map<String, Value> = out
            .metadata
            .iter()
            .filter(|(_, v)| !v.is_null() && v.as_str() != Some(""))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        if out.content_type == CONTENT_STICKER {
            meta.extend(self.send_mute_metadata());
        }
        if out.content_type == CONTENT_TEXT {
            let mut ordered = Map::new();
            for key in ["MENTION", "REPLACE", "STICON_OWNERSHIP"] {
                if let Some(v) = meta.shift_remove(key) {
                    ordered.insert(key.into(), v);
                }
            }
            ordered.extend(self.send_mute_metadata());
            ordered.extend(meta);
            meta = ordered;
            if let Some(text) = &out.text {
                match compact::text_emoticon_version(text) {
                    Some(v) => {
                        meta.insert("EMTVER".into(), v.to_string().into());
                    }
                    None => {
                        meta.shift_remove("EMTVER");
                    }
                }
            }
        }
        let mut msg = json!({
            "from": self.mid(),
            "to": out.to,
            "createdTime": 0,
            "deliveredTime": 0,
            "text": out.text,
            "hasContent": out.content_type == CONTENT_IMAGE,
            "contentType": out.content_type,
            "contentMetadata": meta,
            "sessionId": 0,
            "reactions": [],
        });
        let relation = match (&out.forward_from, &out.reply_to) {
            (Some(id), _) if !id.is_empty() => Some((id, RELATION_FORWARD)),
            (_, Some(id)) if !id.is_empty() => Some((id, RELATION_REPLY)),
            _ => None,
        };
        if let Some(location) = &out.location {
            msg["location"] = location.clone();
        }
        if let Some((id, kind)) = relation {
            let m = msg.as_object_mut().expect("object");
            m.insert("relatedMessageId".into(), id.as_str().into());
            m.insert("messageRelationType".into(), kind.into());
            m.insert("relatedMessageServiceCode".into(), SERVICE_TALK.into());
        }
        msg
    }

    pub fn send_message(&self, out: &Outgoing) -> Result<Value> {
        if is_square(&out.to) {
            return self.send_square_message(out);
        }
        let to = out.to.as_str();
        let msg = self.build_message(out);
        let seq = match out.seq {
            Some(seq) => seq,
            None => self.next_local_message_id()?,
        };
        let mut force = false;
        let mut last_error: Option<Error> = None;
        for attempt in 1..=MAX_ATTEMPTS {
            let e2ee = if out.plain || !self.e2ee_send_enabled()? {
                None
            } else {
                self.e2ee()
            };
            let sent_msg = match e2ee {
                Some(mut e2ee) => {
                    if force {
                        e2ee.negotiate(&*self.session, to, true)?;
                    }
                    e2ee.encrypt_message(&*self.session, &msg)?
                }
                None => msg.clone(),
            };
            let encrypted = sent_msg != msg;
            if out.require_encrypted && !encrypted {
                return Err(last_error
                    .unwrap_or_else(|| Error::EncryptionRequired(ENCRYPTION_REQUIRED.into())));
            }
            let entry = self
                .inflight
                .as_ref()
                .map(|i| i.register(self.mid(), seq, to));
            let sent = match self.send_routed(seq, &sent_msg) {
                Ok(sent) => sent,
                Err(e) => {
                    if let (Some(inflight), Some(entry)) = (&self.inflight, entry) {
                        inflight.drop_entry(self.mid(), seq, entry);
                    }
                    let Some(code) = e.native().map(|n| n.code) else {
                        return Err(e);
                    };
                    if matches!(code, Some(RETRY_PLAIN | REFRESH_MEDIA_FLOW)) {
                        self.session.config().delete_media_flow(to)?;
                    }
                    if code == Some(REFRESH_MEDIA_FLOW)
                        && MEDIA_CONTENT_TYPES.contains(&out.content_type)
                    {
                        return Err(e);
                    }
                    if attempt >= MAX_ATTEMPTS || out.plain {
                        return Err(e);
                    }
                    match self.handle_e2ee_error(code, to, 0)? {
                        Some(f) => {
                            force = f;
                            last_error = Some(e);
                            continue;
                        }
                        None => return Err(e),
                    }
                }
            };
            let decision = match (&self.inflight, entry) {
                (Some(inflight), Some(entry)) => inflight.respond(self.mid(), seq, entry),
                _ => None,
            };
            match decision {
                Some(SendOutcome::Resend { force: f, code })
                    if attempt < MAX_ATTEMPTS && !out.plain =>
                {
                    force = f;
                    last_error = Some(
                        NativeError::new("sendMessage", code, "FAILED_SEND_MESSAGE (op 54)").into(),
                    );
                    continue;
                }
                Some(SendOutcome::Resend { code, .. } | SendOutcome::Failed { code }) => {
                    return Err(NativeError {
                        declared: true,
                        ..NativeError::new(
                            "sendMessage",
                            code,
                            "FAILED_SEND_MESSAGE (op 54): the server failed this message; the app marks it FAILED",
                        )
                    }
                    .into());
                }
                None => {}
            }
            let mut res = msg.as_object().cloned().unwrap_or_default();
            res.extend(sent);
            let version = encrypted
                .then(|| sent_msg["contentMetadata"].get("e2eeVersion").cloned())
                .flatten()
                .filter(truthy);
            if let Some(version) = version {
                let meta = res.entry("contentMetadata").or_insert_with(|| json!({}));
                if let Some(m) = meta.as_object_mut() {
                    m.insert("e2eeVersion".into(), version);
                }
            }
            return Ok(Value::Object(res));
        }
        unreachable!()
    }

    pub fn resend_after_e2ee_error(&self, code: i64, to: &str) -> Option<bool> {
        self.handle_e2ee_error(Some(code), to, 0).ok().flatten()
    }

    fn handle_e2ee_error(&self, code: Option<i64>, to: &str, depth: u32) -> Result<Option<bool>> {
        if depth > 3 {
            return Ok(None);
        }
        let Some(code) = code else { return Ok(None) };
        match code {
            82 | 84 | 86 | 88 | 90 => {
                if code == RETRY_ENCRYPT {
                    {
                        let mut config = self.session.config();
                        if !config.e2ee_send_enabled()? {
                            if !config.e2ee_enable()? {
                                config.set_e2ee_enable(true)?;
                            }
                            if !config.flag("function.e2ee") {
                                config.set_enable_e2ee(true)?;
                            }
                        }
                    }
                    if self.e2ee().is_none_or(|e| e.own_key_dropped()) {
                        return Ok(None);
                    }
                }
                Ok(Some(true))
            }
            UPDATE_SENDER_KEY => {
                if let Some(mut e2ee) = self.e2ee() {
                    e2ee.drop_own_key();
                }
                Ok(None)
            }
            SENDER_DISABLED => {
                self.session.config().set_e2ee_enable(false)?;
                Ok(Some(false))
            }
            SENDER_NOT_ALLOWED => {
                self.session.config().set_enable_e2ee(false)?;
                Ok(Some(false))
            }
            RETRY_PLAIN | GROUP_TOO_MANY_MEMBERS => {
                if let Some(mut e2ee) = self.e2ee() {
                    e2ee.mark_plain(to)?;
                }
                Ok(Some(false))
            }
            RECREATE_GROUP_KEY => {
                let Some(mut e2ee) = self.e2ee() else {
                    return Ok(None);
                };
                match e2ee.register_group_key(&*self.session, to) {
                    Ok(_) => Ok(Some(false)),
                    Err(E2eeError::OwnKeyMissing(_)) => {
                        e2ee.drop_own_key();
                        Ok(None)
                    }
                    Err(e @ E2eeError::Talk(_)) => {
                        drop(e2ee);
                        match e.code() {
                            Some(c) => self.handle_e2ee_error(Some(c), to, depth + 1),
                            None => Ok(None),
                        }
                    }
                    Err(_) => Ok(None),
                }
            }
            _ => Ok(None),
        }
    }

    fn send_routed(&self, seq: i64, out: &Value) -> Result<Map<String, Value>> {
        let kind = compact::classify(out)?;
        let meta = string_map(out.get("contentMetadata"));
        let to = out["to"].as_str().unwrap_or_default();
        let compact_seq = seq as i32;
        let body = if kind == i32::from(compact::TEXT_V2) {
            let text = out["text"]
                .as_str()
                .ok_or_else(|| CompactError::Invalid("TEXT_V2 needs a text".into()))?;
            Some((
                compact::PATH_PLAIN,
                compact::text_v2_body(compact_seq, to, text, meta.as_ref())?,
            ))
        } else if kind == i32::from(compact::E2EE_TEXT_V1)
            || kind == i32::from(compact::E2EE_LOCATION_V1)
        {
            let chunks: Vec<Vec<u8>> = out["chunks"]
                .as_array()
                .map(|a| a.iter().map(chunk_bytes).collect())
                .unwrap_or_default();
            Some((
                compact::PATH_E2EE,
                compact::e2ee_body(kind as u8, compact_seq, to, meta.as_ref(), &chunks)?,
            ))
        } else {
            None
        };
        if let Some((path, body)) = body {
            let (id, created_time) = self.session.send_compact(path, &body, seq)?;
            let mut sent = Map::new();
            sent.insert("id".into(), id.into());
            sent.insert("createdTime".into(), created_time.into());
            return Ok(sent);
        }
        let params = [
            (1, ThriftValue::I32(compact_seq)),
            (2, ThriftValue::Struct(message_fields(out))),
        ];
        let res = self.session.call("sendMessage", &params)?;
        let message = res
            .map(|v| convert_struct(&v, "Message"))
            .unwrap_or(Value::Null);
        let mut sent = Map::new();
        for key in ["id", "createdTime"] {
            if let Some(v) = message.get(key) {
                sent.insert(key.into(), v.clone());
            }
        }
        if let Some(meta) = message
            .get("contentMetadata")
            .and_then(Value::as_object)
            .filter(|m| !m.is_empty())
        {
            let meta: Map<String, Value> = meta
                .iter()
                .map(|(k, v)| (k.clone(), Value::from(py_str(v))))
                .collect();
            sent.insert("responseContentMetadata".into(), meta.into());
        }
        Ok(sent)
    }

    pub fn send_sticker(
        &self,
        chat: &str,
        meta: Map<String, Value>,
        reply_to: Option<&str>,
    ) -> Result<Value> {
        if is_square(chat) {
            return Err(LineError::new("stickers are not sent to Square chats").into());
        }
        let out = Outgoing {
            to: chat.into(),
            content_type: CONTENT_STICKER,
            metadata: meta,
            reply_to: reply_to.map(String::from),
            ..Outgoing::default()
        };
        self.send_message(&out).map_err(|e| match e {
            e if e.native().is_some_and(|n| n.code == Some(NOT_STICKER_OWNER)) => LineError::new(
                "USER_NOT_STICKER_OWNER: this account does not own that sticker package (not sent, not retried)",
            )
            .into(),
            Error::Compact(e) => LineError::new(e.to_string()).into(),
            Error::Unsupported(m) => LineError::new(m).into(),
            e => e,
        })
    }

    pub fn send_location(&self, chat: &str, location: Value) -> Result<Value> {
        if is_square(chat) {
            return Err(LineError::new("locations are not sent to Square chats").into());
        }
        let out = Outgoing {
            to: chat.into(),
            content_type: compact::CT_LOCATION,
            location: Some(location),
            ..Outgoing::default()
        };
        self.send_message(&out)
    }

    pub fn forward_message(&self, from_chat: &str, message: &Value, to: &str) -> Result<Value> {
        if is_square(from_chat) || is_square(to) {
            return Err(
                LineError::new("forwarding to or from Square chats is not supported").into(),
            );
        }
        let ct = message
            .get("contentType")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let src_id = message
            .get("id")
            .filter(|v| truthy(v))
            .map(py_str)
            .unwrap_or_default();
        let valid = !src_id.is_empty()
            && src_id.chars().all(|c| c.is_ascii_digit())
            && !src_id.trim_start_matches('0').is_empty();
        if !valid {
            return Err(LineError::new(format!(
                "source message has no valid server id: {}",
                super::value::py_repr(&src_id)
            ))
            .into());
        }
        match ct {
            0 => {
                let Some(text) = message.get("text").and_then(Value::as_str) else {
                    return Err(LineError::new(
                        "cannot forward text message with empty/undecrypted text",
                    )
                    .into());
                };
                let out = Outgoing {
                    forward_from: Some(src_id.clone()),
                    ..Outgoing::text(to, text)
                };
                let res = self.send_message(&out).map_err(|e| match e {
                    Error::Compact(e) => LineError::new(e.to_string()).into(),
                    Error::Unsupported(m) => LineError::new(m).into(),
                    e => e,
                })?;
                let mut res = res.as_object().cloned().unwrap_or_default();
                let local = json!({
                    "from": self.mid(),
                    "to": to,
                    "contentType": 0,
                    "text": text,
                    "contentMetadata": res.get("contentMetadata").filter(|v| truthy(v)).cloned().unwrap_or(json!({})),
                    "relatedMessageId": src_id,
                    "messageRelationType": RELATION_FORWARD,
                    "relatedMessageServiceCode": SERVICE_TALK,
                });
                res.insert("content_type".into(), 0.into());
                res.insert("text".into(), text.into());
                res.insert("local_message".into(), local);
                Ok(Value::Object(res))
            }
            7 => Err(LineError::new(
                "forwarding sticker messages is not supported on LINE for Android",
            )
            .into()),
            1 | 2 | 14 => match &self.media_forward {
                Some(media) => media.forward(self, message, to).map_err(|e| match e {
                    Error::Compact(e) => LineError::new(e.to_string()).into(),
                    Error::Unsupported(m) => LineError::new(m).into(),
                    e => e,
                }),
                None => Err(LineError::new(format!(
                    "forwarding content type {ct} is not supported"
                ))
                .into()),
            },
            _ => {
                Err(LineError::new(format!("forwarding content type {ct} is not supported")).into())
            }
        }
    }

    pub fn is_e2ee_chat(&self, chat: &str) -> bool {
        if is_square(chat) || !self.e2ee_send_enabled().unwrap_or(false) {
            return false;
        }
        self.e2ee()
            .and_then(|mut e| e.negotiate(&*self.session, chat, false).ok())
            .flatten()
            .is_some()
    }
}
