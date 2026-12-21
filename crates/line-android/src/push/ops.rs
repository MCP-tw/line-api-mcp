use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::Duration;

use line_core::thrift::ThriftValue;
use serde_json::{json, Map, Value};

use super::contact::ContactRetry;
use super::raw::{json_int, now_ms, py_int, strings};
use super::{Account, Error, Event, Result, Talk, SYNC_REASON_OPERATION};
use crate::call::{IncomingCall, INCOMING_CALLS};
use crate::e2ee::E2ee;
use crate::structs::convert_struct;

pub const OP_SEND_MESSAGE: i64 = 25;
pub const OP_RECEIVE_MESSAGE: i64 = 26;
pub const OP_SEND_CHAT_CHECKED: i64 = 40;
pub const OP_REGISTER_E2EE_PUBLICKEY: i64 = 72;
const OP_RETRY_BASE_MS: f64 = 5000.0;
const OP_RETRY_MAX_MS: f64 = 30000.0;
const SEP: char = '\u{1e}';

pub type Job = Box<dyn FnOnce() + Send>;
pub type Runner = Arc<dyn Fn(Job) + Send + Sync>;
pub type Sleep = Arc<dyn Fn(Duration) + Send + Sync>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum ReadKind {
    Join,
    Read,
}

pub(super) struct ReadEntry {
    pub kind: ReadKind,
    pub created: i64,
    pub chat: String,
    pub member: String,
    pub value: i64,
}

pub struct Processor<T: Talk> {
    pub(super) account: Account<T>,
    pub(super) e2ee: Option<Arc<Mutex<E2ee>>>,
    pub(super) read_queue: Vec<ReadEntry>,
    pub(super) contact_retry: ContactRetry<T>,
    pub(super) background: Runner,
    pub(super) sleep: Sleep,
}

fn worker() -> &'static Mutex<Sender<Job>> {
    static WORKER: OnceLock<Mutex<Sender<Job>>> = OnceLock::new();
    WORKER.get_or_init(|| {
        let (tx, rx) = mpsc::channel::<Job>();
        thread::spawn(move || rx.into_iter().for_each(|job| job()));
        Mutex::new(tx)
    })
}

pub fn background_worker() -> Runner {
    Arc::new(|job| {
        let _ = worker().lock().unwrap().send(job);
    })
}

impl<T: Talk> Processor<T> {
    pub fn new(account: Account<T>, e2ee: Option<Arc<Mutex<E2ee>>>) -> Self {
        Self {
            contact_retry: ContactRetry::new(account.clone()),
            account,
            e2ee,
            read_queue: Vec::new(),
            background: background_worker(),
            sleep: Arc::new(thread::sleep),
        }
    }

    pub fn with_sleep(mut self, sleep: impl Fn(Duration) + Send + Sync + 'static) -> Self {
        self.sleep = Arc::new(sleep);
        self
    }

    pub fn with_background(mut self, run: impl Fn(Job) + Send + Sync + 'static) -> Self {
        self.background = Arc::new(run);
        self
    }

    pub fn with_contact_retry(mut self, retry: ContactRetry<T>) -> Self {
        self.contact_retry = retry;
        self
    }

    pub fn account(&self) -> &Account<T> {
        &self.account
    }

    pub fn apply(&mut self, ops: &[Value]) -> Result<Vec<Event>> {
        let mut events = Vec::new();
        for op in ops {
            let rev = json_int(op.get("revision"));
            if rev <= self.account.messages().sync_state()?.local_revision {
                continue;
            }
            let mut errors = 0;
            loop {
                match self.handle(op) {
                    Ok(ev) => {
                        events.extend(ev);
                        break;
                    }
                    Err(Error::ForcedLogout) => return Err(Error::ForcedLogout),
                    Err(_) => {
                        errors += 1;
                        if errors > 1 {
                            break;
                        }
                        let ms = (OP_RETRY_BASE_MS * 1.5f64.powi(errors)).min(OP_RETRY_MAX_MS);
                        (self.sleep)(Duration::from_secs_f64(ms / 1000.0));
                    }
                }
            }
            if self.flush_read_counts().is_err() {
                continue;
            }
            self.account
                .messages()
                .update_sync_state(|s| s.local_revision = rev)?;
        }
        Ok(events)
    }

    pub fn handle(&mut self, op: &Value) -> Result<Option<Event>> {
        match json_int(op.get("type")) {
            OP_REGISTER_E2EE_PUBLICKEY => Err(Error::ForcedLogout),
            t @ (OP_SEND_MESSAGE | OP_RECEIVE_MESSAGE) => self.message(op, t == OP_RECEIVE_MESSAGE),
            OP_SEND_CHAT_CHECKED => self.chat_checked(op),
            1 => self.update_profile(op),
            2 => self.notified_update_profile(op),
            3 => self.register_userid(),
            4 => self.add_contact(op),
            6 | 7 => self.block_contact(op),
            20 => self.create_room(op),
            21 => self.invite_into_room(op),
            22 => self.room_sync(op),
            23 => self.leave_room(op),
            24 => self.notified_leave_room(op),
            33 => self.unregister_user(op),
            36 => self.update_settings(op),
            41 => self.chat_removed(op),
            45 => self.video_thumbnail_revision(op),
            46 => self.remove_all_messages(),
            49 => self.update_contact(op),
            54 => self.failed_send_message(op),
            55 => self.notified_read(op),
            59 => self.notified_noti_center(op),
            60 => self.notified_join_chat(op),
            61 => self.notified_leave_chat(op),
            64 | 65 => self.destroy_message(op),
            80 => self.update_room(op),
            99 => self.update_message(op),
            100 | 101 => self.chat_bgm(op),
            120..=122 => self.group_sync(op),
            123 => self.invite_into_chat(op),
            124 => self.notified_invite_into_chat(op),
            125 => self.cancel_chat_invitation(op, "param2", true),
            126 => self.cancel_chat_invitation(op, "param3", false),
            127 | 131 => self.delete_self_from_chat(op),
            128 => self.notified_delete_self_from_chat(op),
            129 => self.accept_chat_invitation(op),
            130 => self.notified_accept_chat_invitation(op),
            132 => self.delete_other_from_chat(op, "param2"),
            133 => self.delete_other_from_chat(op, "param3"),
            137 => self.chat_hidden(op),
            138 => self.chat_meta_sync_all(),
            139 => self.send_reaction(op),
            140 => self.notified_send_reaction(op),
            142 => self.failed_delivery_message(op),
            153 => self.force_key_backup_header_validation(),
            155 | 156 => self.message_request_box(op),
            158 => self.edit_message(op),
            159 => self.notified_edit_message(op),
            50 => Ok(self.received_call(op)),
            51 => Ok(self.cancelled_call(op)),
            _ => Ok(None),
        }
    }

    fn received_call(&self, op: &Value) -> Option<Event> {
        let call = IncomingCall::parse(op, &self.account.mid)?;
        let event = Event::IncomingCall {
            call_id: call.call_id.clone(),
            caller: call.caller.clone(),
        };
        INCOMING_CALLS.offer(call);
        Some(event)
    }

    fn cancelled_call(&self, op: &Value) -> Option<Event> {
        let call = INCOMING_CALLS.cancel(op).pop()?;
        Some(Event::CallCancelled {
            call_id: call.call_id,
            caller: call.caller,
        })
    }

    fn flush_read_counts(&mut self) -> Result<()> {
        let queue = std::mem::take(&mut self.read_queue);
        if queue.is_empty() {
            return Ok(());
        }
        let local = self.account.local();
        for e in &queue {
            if e.chat.starts_with(['u', 'c', 'r', 'U', 'C', 'R'])
                && local.read_ranges(&e.chat)?.is_none()
            {
                let params = [
                    (2, strings(&[&e.chat])),
                    (3, ThriftValue::I32(SYNC_REASON_OPERATION)),
                ];
                let res = self.account.call("getMessageReadRange", &params)?;
                let mut ranges = json!({});
                for r in super::raw::items(res.as_ref()) {
                    let r = convert_struct(r, "TMessageReadRange");
                    if r.get("chatId").and_then(Value::as_str).unwrap_or(&e.chat) == e.chat {
                        ranges = r
                            .get("ranges")
                            .filter(|v| super::raw::json_truthy(Some(v)))
                            .cloned()
                            .unwrap_or(json!({}));
                    }
                }
                local.save_read_ranges(&e.chat, &ranges)?;
            }
        }
        for e in &queue {
            let row = local.read_ranges(&e.chat)?;
            let mut ranges = row
                .as_ref()
                .and_then(|r| r.ranges.as_object())
                .cloned()
                .unwrap_or_default();
            let mut list: Vec<Value> = ranges
                .get(&e.member)
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let ok = list.last().is_none_or(|last| {
                json_int(last.get("endMessageId")) <= e.value
                    && json_int(last.get("_opTime")) < e.created
            });
            if !ok {
                continue;
            }
            match (e.kind, list.last_mut()) {
                (ReadKind::Join, _) => list.push(range(e.value, e.value, e.created)),
                (ReadKind::Read, None) => list.push(range(0, e.value, e.created)),
                (ReadKind::Read, Some(Value::Object(last))) => {
                    last.insert("endMessageId".into(), json!(e.value));
                    last.insert("_opTime".into(), json!(e.created));
                }
                (ReadKind::Read, Some(_)) => {}
            }
            ranges.insert(e.member.clone(), Value::Array(list));
            let synced_at = row
                .as_ref()
                .map(|r| r.synced_at)
                .filter(|&t| t != 0)
                .unwrap_or_else(now_ms);
            local.put(
                "readRanges",
                &e.chat,
                Some(&json!({"syncedAt": synced_at, "ranges": ranges})),
            )?;
        }
        Ok(())
    }
}

fn range(start: i64, end: i64, op_time: i64) -> Value {
    Value::Object(Map::from_iter([
        ("startMessageId".to_string(), json!(start)),
        ("endMessageId".to_string(), json!(end)),
        ("_opTime".to_string(), json!(op_time)),
    ]))
}

pub(super) fn param_raw<'a>(op: &'a Value, key: &str) -> Option<&'a str> {
    op.get(key).and_then(Value::as_str)
}

pub(super) fn param<'a>(op: &'a Value, key: &str) -> Option<&'a str> {
    param_raw(op, key).filter(|s| !s.is_empty())
}

pub(super) fn param_int(op: &Value, key: &str) -> Option<i64> {
    param_raw(op, key).and_then(py_int)
}

pub(super) fn created(op: &Value) -> i64 {
    json_int(op.get("createdTime"))
}

pub(super) fn mids(op: &Value, key: &str) -> Vec<String> {
    param_raw(op, key)
        .unwrap_or_default()
        .split(SEP)
        .filter(|m| !m.is_empty())
        .map(String::from)
        .collect()
}
