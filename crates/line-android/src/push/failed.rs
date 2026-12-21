use std::sync::LazyLock;

use chrono::{Local, TimeZone};
use serde_json::{json, Map, Value};

use super::inflight::{Decision, INFLIGHT_SENDS, LH8_E2EE_CODES};
use super::ops::{created, param_int, param_raw};
use super::raw::{json_int, json_truthy};
use super::{Error, Event, Processor, Result, Talk};

const FAILED_RESEND_CONTENT_TYPES: [i64; 10] = [0, 1, 2, 3, 7, 13, 14, 15, 19, 22];
const OBS_CONTENT_TYPES: [i64; 4] = [1, 2, 3, 14];
const CT_CALL: i64 = 6;
const CT_CHATEVENT: i64 = 18;

static FAILED_COPY_CREATED_MS: LazyLock<i64> = LazyLock::new(|| {
    Local
        .with_ymd_and_hms(4900, 1, 31, 0, 0, 0)
        .earliest()
        .map_or(0, |t| t.timestamp_millis())
});

pub fn failed_copy_created_ms() -> i64 {
    *FAILED_COPY_CREATED_MS
}

fn normal_message(kind: Option<&str>, content_type: i64, params: &Map<String, Value>) -> bool {
    if kind.is_some_and(|k| !k.is_empty()) {
        return false;
    }
    if content_type == CT_CALL {
        let state = params
            .get("GC_EVT_TYPE")
            .or_else(|| params.get("voipGcEventType"));
        return state.and_then(Value::as_str) != Some("E");
    }
    content_type != CT_CHATEVENT
}

impl<T: Talk> Processor<T> {
    fn failed_target_chat_ok(&self, chat: &str) -> Result<bool> {
        if self.account.messages().chat(chat)?.is_none() {
            return Ok(true);
        }
        let local = self.account.local();
        Ok(match chat.chars().next().map(|c| c.to_ascii_lowercase()) {
            Some('u') => {
                if json_truthy(local.get("unregistered", chat)?.as_ref()) {
                    return Ok(false);
                }
                !matches!(local.get("contacts", chat)?, Some(Value::Object(c))
                    if json_truthy(c.get("capableBuddy")) || c.get("contactStatus").and_then(Value::as_str) == Some("UNREGISTERED"))
            }
            Some('r') => {
                matches!(local.get("rooms", chat)?, Some(Value::Object(r)) if json_truthy(r.get("memberMids")))
            }
            Some('c') => self.membership(chat)?.as_deref() == Some("MEMBER"),
            _ => true,
        })
    }

    pub(super) fn failed_delivery_message(&mut self, op: &Value) -> Result<Option<Event>> {
        let chat = param_raw(op, "param1").unwrap_or_default();
        let sid = param_raw(op, "param2").unwrap_or_default();
        let resendable = param_raw(op, "param3").unwrap_or_default();
        if chat.trim().is_empty() || sid.trim().is_empty() || created(op) < 0 {
            return Ok(None);
        }
        if !matches!(resendable, "1" | "2") {
            return Ok(None);
        }
        let messages = self.account.messages();
        let Some(row) = messages.row(sid)? else {
            return Ok(None);
        };
        let kind = row.kind.as_deref();
        let content_type = row.content_type.unwrap_or(0);
        let msg = messages.message(sid)?.unwrap_or_else(|| json!({}));
        let mut params = match row.parameter.as_deref().map(serde_json::from_str::<Value>) {
            Some(Ok(Value::Object(p))) => p,
            _ => Map::new(),
        };
        let sender = row.from_mid.as_deref().unwrap_or_default();
        if !sender.is_empty()
            && sender != self.account.mid
            && normal_message(kind, content_type, &params)
        {
            return Ok(None);
        }
        if kind == Some("UNSENT") {
            return Ok(None);
        }
        if !((resendable == "2" && content_type == CT_CALL)
            || FAILED_RESEND_CONTENT_TYPES.contains(&content_type))
        {
            return Ok(None);
        }
        if !self.failed_target_chat_ok(&row.chat_id)? {
            return Ok(None);
        }
        params.insert("FAILED_MESSAGE_ID".into(), json!(sid));
        params.insert("FAILED_MESSAGE_RESENDABLE".into(), json!(resendable));
        params.insert(
            "FAILED_MESSAGE_CREATED_TIME_MILLIS".into(),
            json!(row.created_time.unwrap_or(0).to_string()),
        );
        if OBS_CONTENT_TYPES.contains(&content_type) && kind != Some("UNSENT_SILENT") {
            params.insert("OBSCOPY_ID".into(), json!(sid));
            params.insert("OBSCOPY_FROM".into(), json!("LINE"));
        }
        let mut copy = msg.as_object().cloned().unwrap_or_default();
        copy.insert("id".into(), Value::Null);
        copy.insert("from".into(), json!(self.account.mid));
        copy.insert("createdTime".into(), json!(failed_copy_created_ms()));
        copy.insert("contentMetadata".into(), Value::Object(params.clone()));
        copy.insert("_status".into(), json!("FAILED"));
        copy.insert("_failedMessageId".into(), json!(sid));
        let key = format!("failed:{sid}");
        let params = Value::Object(params);
        if !messages.replace_with_failed(
            sid,
            &key,
            &Value::Object(copy),
            &params,
            failed_copy_created_ms(),
        )? {
            return Ok(None);
        }
        Ok(Some(Event::MessageFailed {
            chat_id: row.chat_id,
            message_id: sid.to_string(),
            resendable: resendable == "2",
        }))
    }

    pub(super) fn failed_send_message(&mut self, op: &Value) -> Result<Option<Event>> {
        if !param_raw(op, "param1")
            .unwrap_or_default()
            .eq_ignore_ascii_case("ANDROID")
        {
            return Ok(None);
        }
        let Some(entry) = INFLIGHT_SENDS.get(&self.account.mid, json_int(op.get("reqSeq"))) else {
            return Ok(None);
        };
        if !entry.claim() {
            return Ok(None);
        }
        let Some(code) = param_int(op, "param2") else {
            entry.decide(None);
            return Err(Error::Invalid(format!(
                "invalid literal for int(): {:?}",
                op.get("param2")
            )));
        };
        let force = if LH8_E2EE_CODES.contains(&code) {
            self.account.talk.handle_e2ee_error(code, &entry.to)
        } else {
            None
        };
        entry.decide(Some(match force {
            Some(force) => Decision::Resend { force, code },
            None => Decision::Failed { code },
        }));
        Ok(Some(Event::SendFailed {
            chat_id: entry.to.clone(),
            seq: entry.seq,
            code,
            resend: force.is_some(),
        }))
    }
}
