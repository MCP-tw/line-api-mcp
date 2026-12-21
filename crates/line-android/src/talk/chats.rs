use line_core::error::LineError;
use line_core::thrift::ThriftValue;
use serde_json::{json, Map, Value};

use super::value::{items, s, st, strings, truthy};
use super::{Error, Result, Talk};
use crate::session::{SYNC_REASON_FULL_SYNC, SYNC_REASON_UNKNOWN, SYNC_REASON_USER_INITIATED};
use crate::structs::convert_struct;

const READ_RANGE_BULK: usize = 10;

pub(super) const GROUPS_OFF: &str = "group data is not available yet on LINE for Android: the app reads groups \
from its local database, filled by its full sync and the push stream's group operations. The MCP server runs both \
in the background (SDK: listen()); try again when line_login_status shows sync.full_sync done";

pub(super) const HISTORY_OFF: &str = "reading chat history is switched off for LINE for Android: the app never \
asks the server for a chat's messages when a chat is opened, scrolled or searched (it reads its local database, \
filled by the push stream and its server-triggered full sync, neither of which is implemented here); \
getPreviousMessagesV2WithRequest only runs in its full sync / repair / backup restore";

pub(super) fn no_full_sync(api: &str, extra: &str, feature: &str) -> Error {
    Error::Unsupported(format!(
        "LINE for Android calls {api} only during a server-triggered FULL_SYNC (or a manual repair), never in \
normal use{extra}, so {feature} is switched off on the Android platform."
    ))
}

pub(super) fn unique<'a>(mids: impl IntoIterator<Item = &'a str>) -> Vec<&'a str> {
    let mut out: Vec<&str> = Vec::new();
    for m in mids {
        if !m.is_empty() && !out.contains(&m) {
            out.push(m);
        }
    }
    out
}

impl Talk {
    pub fn get_all_chat_mids(&self, full_sync: bool) -> Result<Value> {
        if !full_sync {
            return Err(no_full_sync("getAllChatMids", "", "listing all groups"));
        }
        let call = |member: bool| -> Result<Value> {
            let req = st(vec![
                (1, ThriftValue::Bool(member)),
                (2, ThriftValue::Bool(!member)),
            ]);
            let res = self.session.call(
                "getAllChatMids",
                &[(1, req), (2, ThriftValue::I32(SYNC_REASON_FULL_SYNC))],
            )?;
            Ok(res
                .map(|v| convert_struct(&v, "GetAllChatMidsResponse"))
                .unwrap_or(Value::Null))
        };
        let member = call(true)?;
        let invited = call(false)?;
        let list =
            |v: &Value, k: &str| v.get(k).filter(|x| truthy(x)).cloned().unwrap_or(json!([]));
        Ok(json!({
            "memberChatMids": list(&member, "memberChatMids"),
            "invitedChatMids": list(&invited, "invitedChatMids"),
        }))
    }

    pub fn get_chats(&self, chats: &[&str]) -> Result<Vec<Value>> {
        let mut out = Vec::new();
        for mid in unique(chats.iter().copied()) {
            let req = st(vec![
                (1, strings([mid])),
                (2, ThriftValue::Bool(true)),
                (3, ThriftValue::Bool(true)),
            ]);
            let res = self.session.call(
                "getChats",
                &[(1, req), (2, ThriftValue::I32(SYNC_REASON_USER_INITIATED))],
            )?;
            let res = res
                .map(|v| convert_struct(&v, "GetChatsResponse"))
                .unwrap_or(Value::Null);
            out.extend(res["chats"].as_array().cloned().unwrap_or_default());
        }
        Ok(out)
    }

    pub fn get_message_read_range(&self, chats: &[&str]) -> Result<Vec<Value>> {
        let mut out = Vec::new();
        for chunk in unique(chats.iter().copied()).chunks(READ_RANGE_BULK) {
            let params = [
                (2, strings(chunk.iter().copied())),
                (3, ThriftValue::I32(SYNC_REASON_UNKNOWN)),
            ];
            let res = self.session.call("getMessageReadRange", &params)?;
            out.extend(
                items(res.as_ref())
                    .iter()
                    .map(|r| convert_struct(r, "TMessageReadRange")),
            );
        }
        Ok(out)
    }

    pub fn get_message_boxes(&self) -> Result<Vec<Value>> {
        Err(no_full_sync(
            "getMessageBoxes",
            " (on FULL_SYNC it also sends the local lastOpRevision, which we do not have)",
            "the chat list",
        ))
    }

    pub fn get_recent_messages(&self, _chat: &str) -> Result<Vec<Value>> {
        Err(Error::Unsupported(HISTORY_OFF.into()))
    }

    pub fn get_previous_messages(
        &self,
        _chat: &str,
        _end_delivered_time: i64,
        _end_message_id: i64,
    ) -> Result<Vec<Value>> {
        Err(Error::Unsupported(HISTORY_OFF.into()))
    }

    pub fn get_e2ee_public_keys(&self) -> Result<Value> {
        Err(Error::Unsupported(
            "LINE for Android has no getE2EEPublicKeys (no dex contains the method name; it is a LINE for Mac \
start-up call)"
                .into(),
        ))
    }

    pub fn get_server_time(&self) -> Result<i64> {
        Err(Error::Unsupported(
            "LINE for Android: no caller of getServerTime (impl.k2) was traced for the tablet's login or normal \
use, so it is not sent"
                .into(),
        ))
    }

    pub fn get_encrypted_identity(&self) -> Result<String> {
        Err(Error::Unsupported(
            "LINE for Android has no local database key call (getEncryptedIdentity)".into(),
        ))
    }

    pub fn unsend_message(&self, message_id: &str) -> Result<()> {
        let params = [
            (1, ThriftValue::I32(self.session.req_seq()? as i32)),
            (2, s(message_id)),
        ];
        self.session.call("unsendMessage", &params)?;
        Ok(())
    }

    pub fn send_chat_checked(&self, chat: &str, last_message_id: &str) -> Result<()> {
        let params = [
            (1, ThriftValue::I32(self.session.req_seq()? as i32)),
            (2, s(chat)),
            (3, s(last_message_id)),
            (4, ThriftValue::Byte(0)),
        ];
        self.session.call("sendChatChecked", &params)?;
        Ok(())
    }

    pub fn mark_read(&self, chat: &str, message_id: &str) -> Result<()> {
        self.send_chat_checked(chat, message_id)?;
        self.session
            .store()
            .messages(self.mid())
            .clear_unread(chat, Some(message_id))?;
        Ok(())
    }

    pub fn store_sent(&self, chat: &str, message: &Value) {
        let _ = self
            .session
            .store()
            .messages(self.mid())
            .add_message(chat, message, false, true);
    }

    pub(super) fn synced(&self, category: &str) -> Result<bool> {
        Ok(self
            .local()
            .get("fullSyncDone", category)?
            .is_some_and(|v| truthy(&v)))
    }

    pub fn all_chat_mids(&self, include_invited: bool) -> Result<Vec<String>> {
        if !self.synced("group")? {
            return Err(Error::Unsupported(GROUPS_OFF.into()));
        }
        Ok(self
            .local()
            .section("groups")?
            .into_iter()
            .filter(|(_, g)| {
                g.as_object().is_some_and(|g| {
                    include_invited
                        || g.get("_membership")
                            .is_none_or(|m| m.as_str() == Some("MEMBER"))
                })
            })
            .map(|(m, _)| m)
            .collect())
    }

    pub fn groups(&self, chats: &[&str]) -> Result<Map<String, Value>> {
        let stored = self.local().section("groups")?;
        let missing = unique(chats.iter().copied())
            .into_iter()
            .any(|m| !stored.contains_key(m));
        if missing && !self.synced("group")? {
            return Err(LineError::new(GROUPS_OFF).into());
        }
        Ok(chats
            .iter()
            .filter_map(|&m| {
                stored
                    .get(m)
                    .filter(|g| g.is_object())
                    .map(|g| (m.to_string(), g.clone()))
            })
            .collect())
    }

    pub fn read_ranges(&self, chat: &str) -> Result<Value> {
        if let Some(row) = self.local().read_ranges(chat)? {
            return Ok(if truthy(&row.ranges) {
                row.ranges
            } else {
                json!({})
            });
        }
        if !chat.starts_with(['u', 'U']) && !self.local().section("groups")?.contains_key(chat) {
            if !self.synced("group")? {
                return Err(LineError::new(GROUPS_OFF).into());
            }
            return Ok(json!({}));
        }
        let mut ranges = json!({});
        for item in self.get_message_read_range(&[chat])? {
            if item.get("chatId").is_none_or(|c| c.as_str() == Some(chat)) {
                ranges = item
                    .get("ranges")
                    .filter(|r| truthy(r))
                    .cloned()
                    .unwrap_or(json!({}));
            }
        }
        self.local().save_read_ranges(chat, &ranges)?;
        Ok(ranges)
    }
}
