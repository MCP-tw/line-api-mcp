use line_store::chat_id_of;
use serde_json::{json, Map, Value};

use super::inflight::INFLIGHT_SENDS;
use super::ops::{created, param, param_int, param_raw, ReadEntry, ReadKind};
use super::raw::{json_int, json_str, json_truthy, py_int};
use super::{Event, Processor, Result, Talk, SYNC_REASON_OPERATION};

const UNSEND_MARK_KEY: &str = "function.chatroom.message.unsend.mark";
const NOT_COUNTED_STATUSES: [&str; 3] = ["BLOCKED", "BLOCKED_RECOMMENDED", "UNREGISTERED"];

pub fn counts_as_unread(message: &Value) -> bool {
    if json_int(message.get("contentType")) != 6 {
        return true;
    }
    let meta = metadata(message);
    let pick = |a: &str, b: &str| meta.get(a).or_else(|| meta.get(b)).cloned();
    let result = pick("RESULT", "voipResult");
    if result.as_ref().and_then(Value::as_str) != Some("INFO") {
        return result.as_ref().and_then(Value::as_str) != Some("NORMAL");
    }
    matches!(
        pick("GC_EVT_TYPE", "voipGcEventType")
            .as_ref()
            .and_then(Value::as_str),
        Some("I" | "S")
    )
}

pub(super) fn metadata(message: &Value) -> Map<String, Value> {
    message
        .get("contentMetadata")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

fn is_room(chat: &str) -> bool {
    chat.starts_with(['r', 'R'])
}

impl<T: Talk> Processor<T> {
    pub(super) fn message(&mut self, op: &Value, received: bool) -> Result<Option<Event>> {
        let me = self.account.mid.clone();
        let Some(msg) = op
            .get("message")
            .filter(|m| m.is_object() && json_truthy(m.get("id")))
        else {
            return Ok(None);
        };
        let Some(chat) = chat_id_of(msg, &me).filter(|c| !c.is_empty()) else {
            return Ok(None);
        };
        if received {
            self.sender_contact(
                json_str(msg, "from").unwrap_or_default(),
                json_int(msg.get("toType")),
            )?;
            if is_room(&chat) {
                self.unknown_room(&chat)?;
            }
        } else if let Some(entry) = INFLIGHT_SENDS.get(&me, json_int(op.get("reqSeq"))) {
            if entry.claim() {
                entry.decide(None);
            }
        }
        self.background_negotiation(msg)?;
        let msg = self.decrypt(msg);
        let from_other = received && json_str(&msg, "from") != Some(me.as_str());
        let unsent = metadata(&msg).contains_key("UNSENT");
        let count = from_other && !unsent && counts_as_unread(&msg);
        let new = self
            .account
            .messages()
            .add_message(&chat, &msg, count, !unsent)?;
        Ok(new.then_some(Event::Message {
            chat_id: chat,
            message: msg,
            received,
        }))
    }

    fn sender_contact(&self, mid: &str, to_type: i64) -> Result<()> {
        if mid.is_empty() || mid == self.account.mid || !mid.starts_with(['u', 'U']) {
            return Ok(());
        }
        let mids = [mid.to_string()];
        if !self.account.contact_stored(mid)? {
            self.account.sync_contacts(&mids, SYNC_REASON_OPERATION)?;
        }
        let contact = self.account.local().get("contacts", mid)?;
        let status = contact
            .as_ref()
            .filter(|c| c.is_object())
            .and_then(|c| json_str(c, "contactStatus"));
        if !json_truthy(contact.as_ref())
            || (to_type == 0 && status.is_some_and(|s| NOT_COUNTED_STATUSES.contains(&s)))
        {
            self.account.sync_contacts(&mids, SYNC_REASON_OPERATION)?;
        }
        Ok(())
    }

    fn unknown_room(&self, room: &str) -> Result<()> {
        if self.account.messages().chat(room)?.is_none() {
            self.account
                .sync_rooms(&[room.to_string()], SYNC_REASON_OPERATION)?;
        }
        Ok(())
    }

    pub(super) fn decrypt(&self, message: &Value) -> Value {
        if !json_truthy(message.get("chunks")) {
            return message.clone();
        }
        let Some(e2ee) = &self.e2ee else {
            let mut out = message.as_object().cloned().unwrap_or_default();
            out.insert("_e2eeError".into(), json!("no E2EE keys loaded"));
            return Value::Object(out);
        };
        let mut e2ee = e2ee.lock().unwrap();
        e2ee.decrypt_messages(&*self.account.talk, std::slice::from_ref(message))
            .remove(0)
    }

    pub(super) fn background_negotiation(&self, message: &Value) -> Result<()> {
        let me = self.account.mid.as_str();
        let meta = metadata(message);
        let Some(e2ee) = self.e2ee.clone() else {
            return Ok(());
        };
        if meta.contains_key("ORGCONTP")
            || meta.contains_key("E2EE_INDICATOR_EXEMPT")
            || me.is_empty()
        {
            return Ok(());
        }
        let chat = if json_str(message, "from") == Some(me) {
            json_str(message, "to").map(String::from)
        } else {
            chat_id_of(message, me)
        };
        let Some(chat) = chat.filter(|c| !c.is_empty()) else {
            return Ok(());
        };
        let mut guard = e2ee.lock().unwrap();
        let state = guard.chat_state(&chat).flatten();
        let enabled = state.is_some();
        let content_type = json_int(message.get("contentType"));
        if state.is_some_and(|s| {
            !s.allowed_types
                .iter()
                .any(|&t| i64::from(t) == content_type)
        }) {
            return Ok(());
        }
        let version = meta.get("e2eeVersion");
        let is_e2ee = matches!(version.and_then(Value::as_str), Some("1" | "2"))
            || matches!(version.and_then(Value::as_i64), Some(1 | 2));
        if !(is_e2ee || ![1, 2, 3, 14].contains(&content_type)) || enabled == is_e2ee {
            return Ok(());
        }
        if !is_e2ee {
            guard.mark_plain(&chat)?;
            return Ok(());
        }
        drop(guard);
        let talk = self.account.talk.clone();
        (self.background)(Box::new(move || {
            let mut e2ee = e2ee.lock().unwrap();
            if e2ee.chat_state(&chat).flatten().is_none() {
                let _ = e2ee.negotiate(&*talk, &chat, true);
            }
        }));
        Ok(())
    }

    pub(super) fn chat_checked(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(message_id)) = (param(op, "param1"), param_raw(op, "param2")) else {
            return Ok(None);
        };
        self.account
            .messages()
            .clear_unread(chat, Some(message_id))?;
        Ok(Some(Event::Read {
            chat_id: chat.to_string(),
            message_id: message_id.to_string(),
        }))
    }

    pub(super) fn destroy_message(&mut self, op: &Value) -> Result<Option<Event>> {
        let sid = param_raw(op, "param2").unwrap_or_default();
        let kind = if param_int(op, "param3").unwrap_or(0) > 0 {
            "UNSENT_SILENT"
        } else if self.account.config()?.flag(UNSEND_MARK_KEY) {
            "UNSENT"
        } else {
            "UNSENT_NO_MARK"
        };
        if sid.is_empty() {
            return Ok(None);
        }
        let Some(old) = self.account.messages().unsend_message(sid, kind)? else {
            return Ok(None);
        };
        Ok(Some(Event::Unsend {
            chat_id: chat_id_of(&old, &self.account.mid),
            message_id: sid.to_string(),
            kind,
        }))
    }

    pub(super) fn chat_removed(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        let messages = self.account.messages();
        if messages.chat(chat)?.is_some() && !is_room(chat) {
            messages.delete_chat(chat)?;
        } else {
            messages.clear_chat_history(chat)?;
        }
        Ok(Some(Event::ChatRemoved {
            chat_id: chat.to_string(),
        }))
    }

    pub(super) fn remove_all_messages(&mut self) -> Result<Option<Event>> {
        self.account.messages().remove_all_messages()?;
        Ok(Some(Event::AllMessagesRemoved))
    }

    pub(super) fn notified_read(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(member), Some(id)) = (
            param(op, "param1"),
            param(op, "param2"),
            param_int(op, "param3"),
        ) else {
            return Ok(None);
        };
        self.read_queue.push(ReadEntry {
            kind: ReadKind::Read,
            created: created(op),
            chat: chat.to_string(),
            member: member.to_string(),
            value: id,
        });
        Ok(Some(Event::ReadBy {
            chat_id: chat.to_string(),
            member: member.to_string(),
            message_id: id.to_string(),
        }))
    }

    pub(super) fn chat_hidden(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(flag @ ("0" | "1")), Some(id)) = (
            param(op, "param1"),
            param_raw(op, "param3"),
            param_int(op, "param2"),
        ) else {
            return Ok(None);
        };
        let messages = self.account.messages();
        if messages.latest_server_id(chat)? > id {
            return Ok(None);
        }
        let hidden = flag == "1";
        Ok(messages
            .set_archived(chat, hidden)?
            .then(|| Event::ChatHidden {
                chat_id: chat.to_string(),
                hidden,
            }))
    }

    fn edit(&self, msg: &Value) -> Result<Option<Event>> {
        let sid = server_id(msg);
        if sid.is_empty() {
            return Ok(None);
        }
        let messages = self.account.messages();
        let Some(old) = messages.message(&sid)? else {
            return Ok(None);
        };
        let (meta_new, meta_old) = (metadata(msg), metadata(&old));
        let updated = |m: &Map<String, Value>| {
            m.get("UPDATED_TIME")
                .and_then(Value::as_str)
                .and_then(py_int)
                .unwrap_or(0)
        };
        if updated(&meta_new) < updated(&meta_old) {
            return Ok(None);
        }
        let dec = self.decrypt(msg);
        let mut merged = meta_old;
        for k in ["IS_EDITED_MESSAGE", "UPDATED_TIME"] {
            if let Some(v) = meta_new.get(k) {
                merged.insert(k.into(), v.clone());
            }
        }
        let mut new = old.as_object().cloned().unwrap_or_default();
        new.insert(
            "text".into(),
            dec.get("text").cloned().unwrap_or(Value::Null),
        );
        new.insert("contentMetadata".into(), Value::Object(merged));
        if json_truthy(dec.get("_e2eeError")) {
            new.insert("_e2eeError".into(), dec["_e2eeError"].clone());
        }
        let new = Value::Object(new);
        messages.replace_message(&sid, &new, true)?;
        Ok(Some(Event::Edit {
            chat_id: chat_id_of(&new, &self.account.mid),
            message_id: sid,
            message: new,
        }))
    }

    pub(super) fn edit_message(&mut self, op: &Value) -> Result<Option<Event>> {
        let msg = op.get("message").cloned().unwrap_or(json!({}));
        if json_str(&msg, "from") != Some(self.account.mid.as_str()) {
            return Ok(None);
        }
        self.edit(&msg)
    }

    pub(super) fn notified_edit_message(&mut self, op: &Value) -> Result<Option<Event>> {
        let msg = op.get("message").cloned().unwrap_or(json!({}));
        if json_int(msg.get("toType")) == 0
            && json_str(&msg, "to") != Some(self.account.mid.as_str())
        {
            return Ok(None);
        }
        self.edit(&msg)
    }

    pub(super) fn update_message(&mut self, op: &Value) -> Result<Option<Event>> {
        let msg = op.get("message").cloned().unwrap_or(json!({}));
        let sid = server_id(&msg);
        if sid.is_empty() {
            return Ok(None);
        }
        let messages = self.account.messages();
        let Some(old) = messages.message(&sid)? else {
            return Ok(None);
        };
        let mut meta = metadata(&old);
        meta.extend(metadata(&msg));
        let mut new = old.as_object().cloned().unwrap_or_default();
        new.insert("contentMetadata".into(), Value::Object(meta));
        messages.replace_message(&sid, &Value::Object(new), false)?;
        Ok(Some(Event::MessageUpdated { message_id: sid }))
    }

    pub(super) fn chat_bgm(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        if is_room(chat) {
            self.unknown_room(chat)?;
        } else {
            self.account
                .messages()
                .create_chat_if_missing(chat, Some(created(op)))?;
        }
        Ok(None)
    }

    pub(super) fn video_thumbnail_revision(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(sid) = param(op, "param3") else {
            return Ok(None);
        };
        let messages = self.account.messages();
        if messages
            .row(sid)?
            .is_some_and(|r| r.content_type == Some(2))
        {
            let revision = op
                .get("revision")
                .map_or("None".to_string(), Value::to_string);
            messages.set_parameter(sid, "video_thumbnail_server_operation_revision", &revision)?;
        }
        Ok(None)
    }
}

fn server_id(msg: &Value) -> String {
    match msg.get("id") {
        Some(Value::String(s)) => s.clone(),
        Some(v) if json_truthy(Some(v)) => v.to_string(),
        _ => String::new(),
    }
}
