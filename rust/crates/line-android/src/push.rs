//! Push operation processor (`src/android/push.py::OperationProcessor`).
//!
//! Applies incoming operations to `InMemoryLocalDb` / `AndroidLocalStore` matching the
//! Android app's handlers for the MCP-visible subset.

use crate::local_db::InMemoryLocalDb;
use crate::local_store::AndroidLocalStore;
use line_core::{LineResult, Message, MessageStore};
use std::sync::Arc;

// OperationType constants (LINE Thrift IDL / `push.py`)
pub const OP_UPDATE_PROFILE: i32 = 1;
pub const OP_UPDATE_SETTINGS: i32 = 2;
pub const OP_NOTIFIED_UPDATE_PROFILE: i32 = 3;
pub const OP_ADD_CONTACT: i32 = 4;
pub const OP_BLOCK_CONTACT: i32 = 6;
pub const OP_UNBLOCK_CONTACT: i32 = 7;
pub const OP_CREATE_ROOM: i32 = 20;
pub const OP_INVITE_INTO_ROOM: i32 = 21;
pub const OP_NOTIFIED_INVITE_INTO_ROOM: i32 = 22;
pub const OP_LEAVE_ROOM: i32 = 23;
pub const OP_NOTIFIED_LEAVE_ROOM: i32 = 24;
pub const OP_SEND_MESSAGE: i32 = 25;
pub const OP_RECEIVE_MESSAGE: i32 = 26;
pub const OP_UPDATE_SETTINGS_ATTRIBUTE: i32 = 36;
pub const OP_SEND_CHAT_REMOVED: i32 = 41;
pub const OP_NOTIFIED_UPDATE_CONTENT_PREVIEW: i32 = 45;
pub const OP_REMOVE_ALL_MESSAGES: i32 = 46;
pub const OP_UPDATE_CONTACT: i32 = 49;
pub const OP_SEND_MESSAGE_RECEIPT: i32 = 54;
pub const OP_NOTIFIED_READ_MESSAGE: i32 = 55;
pub const OP_NOTIFIED_UPDATE_PROFILE_CONTENT: i32 = 59;
pub const OP_NOTIFIED_JOIN_CHAT: i32 = 60;
pub const OP_DESTROY_MESSAGE: i32 = 64;
pub const OP_NOTIFIED_DESTROY_MESSAGE: i32 = 65;
pub const OP_NOTIFIED_REGISTER_E2EE_PUBLIC_KEY: i32 = 72;
pub const OP_NOTIFIED_UPDATE_CHAT: i32 = 80;
pub const OP_NOTIFIED_E2EE_KEY_EXCHANGE_REQ: i32 = 100;
pub const OP_NOTIFIED_E2EE_KEY_EXCHANGE_RESP: i32 = 101;
pub const OP_CREATE_CHAT: i32 = 120;
pub const OP_UPDATE_CHAT: i32 = 121;
pub const OP_NOTIFIED_UPDATE_CHAT_NAME: i32 = 122;
pub const OP_INVITE_INTO_CHAT: i32 = 123;
pub const OP_NOTIFIED_INVITE_INTO_CHAT: i32 = 124;
pub const OP_ACCEPT_CHAT_INVITATION: i32 = 129;
pub const OP_NOTIFIED_ACCEPT_CHAT_INVITATION: i32 = 130;
pub const OP_CANCEL_CHAT_INVITATION: i32 = 125;
pub const OP_NOTIFIED_CANCEL_CHAT_INVITATION: i32 = 126;
pub const OP_DELETE_SELF_FROM_CHAT: i32 = 127;
pub const OP_NOTIFIED_DELETE_SELF_FROM_CHAT: i32 = 128;
pub const OP_DELETE_OTHER_FROM_CHAT: i32 = 131;
pub const OP_NOTIFIED_DELETE_OTHER_FROM_CHAT: i32 = 132;
pub const OP_NOTIFIED_REJECT_CHAT_INVITATION: i32 = 133;
pub const OP_SEND_CHAT_HIDDEN: i32 = 137;
pub const OP_NOTIFIED_UPDATE_CHAT_EXTRA: i32 = 138;
pub const OP_SEND_REACTION: i32 = 139;
pub const OP_NOTIFIED_SEND_REACTION: i32 = 140;
pub const OP_NOTIFIED_MESSAGE_FAILED: i32 = 142;
pub const OP_VALIDATE_LIFETIME_KEY_BACKUP: i32 = 153;
pub const OP_EDIT_MESSAGE: i32 = 158;
pub const OP_NOTIFIED_EDIT_MESSAGE: i32 = 159;

#[derive(Debug, Clone, Default)]
pub struct Operation {
    pub revision: i64,
    pub op_type: i32,
    pub created_time: i64,
    pub param1: Option<String>,
    pub param2: Option<String>,
    pub param3: Option<String>,
    pub message: Option<Message>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OpOutcome {
    Applied,
    Ignored,
    ForceLogout,
}

pub struct OperationProcessor {
    my_mid: String,
    db: Arc<InMemoryLocalDb>,
    store: Arc<AndroidLocalStore>,
}

impl OperationProcessor {
    pub fn new(
        my_mid: impl Into<String>,
        db: Arc<InMemoryLocalDb>,
        store: Arc<AndroidLocalStore>,
    ) -> Self {
        Self {
            my_mid: my_mid.into(),
            db,
            store,
        }
    }

    pub fn apply(&self, op: &Operation) -> LineResult<OpOutcome> {
        let outcome = match op.op_type {
            OP_SEND_MESSAGE | OP_RECEIVE_MESSAGE => {
                if let Some(ref msg) = op.message {
                    let chat_id = if msg.to_mid == self.my_mid {
                        &msg.from_mid
                    } else {
                        &msg.to_mid
                    };
                    let count_unread = op.op_type == OP_RECEIVE_MESSAGE && msg.from_mid != self.my_mid;
                    self.db.add_message(chat_id, msg.clone(), count_unread)?;
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_DESTROY_MESSAGE | OP_NOTIFIED_DESTROY_MESSAGE => {
                if let (Some(chat_id), Some(msg_id)) = (&op.param1, &op.param2) {
                    self.db.mark_unsent(chat_id, msg_id);
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_SEND_CHAT_REMOVED | OP_REMOVE_ALL_MESSAGES => {
                if let Some(chat_id) = &op.param1 {
                    self.db.remove_all_messages(chat_id);
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_SEND_CHAT_HIDDEN => {
                if let Some(chat_id) = &op.param1 {
                    self.db.hide_chat(chat_id);
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_EDIT_MESSAGE | OP_NOTIFIED_EDIT_MESSAGE => {
                if let Some(ref msg) = op.message {
                    if let Some(ref text) = msg.text {
                        let chat_id = if msg.to_mid == self.my_mid {
                            &msg.from_mid
                        } else {
                            &msg.to_mid
                        };
                        self.db.edit_message(chat_id, &msg.id, text);
                        OpOutcome::Applied
                    } else {
                        OpOutcome::Ignored
                    }
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_NOTIFIED_REGISTER_E2EE_PUBLIC_KEY => {
                self.db.clear_all();
                self.store.clear();
                OpOutcome::ForceLogout
            }
            OP_NOTIFIED_READ_MESSAGE => {
                if let (Some(chat_id), Some(msg_id)) = (&op.param1, &op.param3) {
                    let _ = self.db.mark_read(chat_id, msg_id);
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_NOTIFIED_UPDATE_CHAT_NAME => {
                if let (Some(chat_id), Some(name)) = (&op.param1, &op.param2) {
                    if let Some(mut g) = self.store.group(chat_id) {
                        g.chat_name = name.clone();
                        self.store.upsert_group(g);
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_SEND_REACTION | OP_NOTIFIED_SEND_REACTION => {
                if let (Some(chat_id), Some(msg_id_str)) = (&op.param1, &op.param2) {
                    if let Ok(sid) = msg_id_str.parse::<i64>() {
                        match op.param3.as_deref() {
                            Some(r) if !r.is_empty() => {
                                self.db.put_reaction(sid, &self.my_mid, chat_id, r, op.created_time);
                            }
                            _ => self.db.delete_reaction(sid, &self.my_mid),
                        }
                    }
                }
                OpOutcome::Applied
            }
            OP_ADD_CONTACT => {
                if let Some(mid) = &op.param1 {
                    if self.store.contact(mid).is_none() {
                        self.store.upsert_contact(line_core::Contact {
                            mid: mid.clone(),
                            display_name: op.param2.clone().unwrap_or_default(),
                            ..Default::default()
                        });
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_CREATE_CHAT | OP_ACCEPT_CHAT_INVITATION | OP_NOTIFIED_ACCEPT_CHAT_INVITATION => {
                if let Some(chat_id) = &op.param1 {
                    if self.store.group(chat_id).is_none() {
                        self.store.upsert_group(line_core::Group {
                            chat_mid: chat_id.clone(),
                            chat_name: op.param2.clone().unwrap_or_default(),
                            ..Default::default()
                        });
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_INVITE_INTO_CHAT | OP_NOTIFIED_INVITE_INTO_CHAT => {
                if let (Some(chat_id), Some(invitee)) = (&op.param1, &op.param2) {
                    if let Some(mut g) = self.store.group(chat_id) {
                        let extra = g.extra.group_extra.get_or_insert_with(Default::default);
                        for mid in invitee.split('\u{1e}').filter(|s| !s.is_empty()) {
                            extra.invitee_mids.insert(mid.to_string(), op.created_time);
                        }
                        self.store.upsert_group(g);
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_CANCEL_CHAT_INVITATION | OP_NOTIFIED_CANCEL_CHAT_INVITATION => {
                if let (Some(chat_id), Some(invitee)) = (&op.param1, &op.param2) {
                    if let Some(mut g) = self.store.group(chat_id) {
                        if let Some(ref mut extra) = g.extra.group_extra {
                            for mid in invitee.split('\u{1e}').filter(|s| !s.is_empty()) {
                                extra.invitee_mids.remove(mid);
                            }
                        }
                        self.store.upsert_group(g);
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_DELETE_SELF_FROM_CHAT | OP_NOTIFIED_DELETE_SELF_FROM_CHAT => {
                if let Some(chat_id) = &op.param1 {
                    self.db.hide_chat(chat_id);
                    if let Some(mut g) = self.store.group(chat_id) {
                        if let Some(ref mut extra) = g.extra.group_extra {
                            extra.member_mids.remove(&self.my_mid);
                        }
                        self.store.upsert_group(g);
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_DELETE_OTHER_FROM_CHAT | OP_NOTIFIED_DELETE_OTHER_FROM_CHAT => {
                if let (Some(chat_id), Some(target)) = (&op.param1, &op.param2) {
                    if let Some(mut g) = self.store.group(chat_id) {
                        if let Some(ref mut extra) = g.extra.group_extra {
                            for mid in target.split('\u{1e}').filter(|s| !s.is_empty()) {
                                extra.member_mids.remove(mid);
                            }
                        }
                        self.store.upsert_group(g);
                    }
                    OpOutcome::Applied
                } else {
                    OpOutcome::Ignored
                }
            }
            OP_NOTIFIED_JOIN_CHAT
            | OP_UPDATE_PROFILE
            | OP_UPDATE_SETTINGS
            | OP_NOTIFIED_UPDATE_PROFILE
            | OP_BLOCK_CONTACT
            | OP_UNBLOCK_CONTACT
            | OP_UPDATE_CONTACT
            | OP_NOTIFIED_UPDATE_PROFILE_CONTENT
            | OP_UPDATE_SETTINGS_ATTRIBUTE
            | OP_NOTIFIED_UPDATE_CONTENT_PREVIEW
            | OP_SEND_MESSAGE_RECEIPT
            | OP_NOTIFIED_MESSAGE_FAILED
            | OP_VALIDATE_LIFETIME_KEY_BACKUP
            | OP_CREATE_ROOM
            | OP_INVITE_INTO_ROOM
            | OP_NOTIFIED_INVITE_INTO_ROOM
            | OP_LEAVE_ROOM
            | OP_NOTIFIED_LEAVE_ROOM
            | OP_NOTIFIED_UPDATE_CHAT
            | OP_NOTIFIED_E2EE_KEY_EXCHANGE_REQ
            | OP_NOTIFIED_E2EE_KEY_EXCHANGE_RESP
            | OP_UPDATE_CHAT
            | OP_NOTIFIED_REJECT_CHAT_INVITATION
            | OP_NOTIFIED_UPDATE_CHAT_EXTRA => OpOutcome::Applied,
            _ => OpOutcome::Ignored,
        };

        if op.revision > self.db.local_revision()? {
            self.db.set_local_revision(op.revision)?;
        }
        Ok(outcome)
    }
}
