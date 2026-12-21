use line_core::thrift::ThriftValue;
use serde_json::{json, Map, Value};

use super::ops::{created, mids, param, param_int, ReadEntry, ReadKind};
use super::raw::{
    field, field_text, int, is_struct, items, json_int, json_truthy, strings, truthy,
};
use super::sync::talk_limit;
use super::{Error, Event, GroupSync, Processor, Result, Talk, SYNC_REASON_OPERATION};

const GROUPS: &str = "groups";
const REQUEST_BOX: &str = "messageRequestBox";

fn object_entry<'a>(
    map: &'a mut Map<String, Value>,
    key: &str,
) -> Result<&'a mut Map<String, Value>> {
    map.entry(key)
        .or_insert_with(|| json!({}))
        .as_object_mut()
        .ok_or_else(|| Error::Invalid(format!("{key} is not an object")))
}

impl<T: Talk> Processor<T> {
    pub(super) fn group(&self, chat: &str) -> Result<Option<Map<String, Value>>> {
        Ok(match self.account.local().get(GROUPS, chat)? {
            Some(Value::Object(g)) => Some(g),
            _ => None,
        })
    }

    pub(super) fn membership(&self, chat: &str) -> Result<Option<String>> {
        Ok(self.group(chat)?.and_then(|g| {
            g.get("_membership")
                .and_then(Value::as_str)
                .map(String::from)
        }))
    }

    fn delete_group(&self, chat: &str, related: bool) -> Result<()> {
        self.account.local().put(GROUPS, chat, None)?;
        if related {
            self.account.messages().delete_chat(chat)?;
        }
        Ok(())
    }

    fn remove_members(&self, chat: &str, mids: &[String], related: bool) -> Result<()> {
        if mids.contains(&self.account.mid) {
            return self.delete_group(chat, related);
        }
        let Some(mut g) = self.group(chat)? else {
            return Ok(());
        };
        let mut ex = g
            .get_mut("extra")
            .and_then(|e| e.get_mut("groupExtra"))
            .and_then(Value::as_object_mut);
        for key in ["memberMids", "inviteeMids"] {
            if let Some(Value::Object(set)) = ex.as_deref_mut().and_then(|ex| ex.get_mut(key)) {
                for m in mids {
                    set.shift_remove(m);
                }
            }
        }
        self.account
            .local()
            .put(GROUPS, chat, Some(&Value::Object(g)))?;
        Ok(())
    }

    fn add_members(
        &self,
        chat: &str,
        mids: &[String],
        is_member: bool,
        created: i64,
    ) -> Result<()> {
        self.account.missing_contacts(mids, SYNC_REASON_OPERATION)?;
        let Some(mut g) = self.group(chat)? else {
            return Ok(());
        };
        let ex = object_entry(object_entry(&mut g, "extra")?, "groupExtra")?;
        let dst = object_entry(
            ex,
            if is_member {
                "memberMids"
            } else {
                "inviteeMids"
            },
        )?;
        for m in mids {
            dst.entry(m.as_str()).or_insert_with(|| json!(created));
        }
        if is_member {
            if let Some(Value::Object(invitees)) = ex.get_mut("inviteeMids") {
                for m in mids {
                    invitees.shift_remove(m);
                }
            }
            if mids.contains(&self.account.mid) {
                g.insert("_membership".into(), json!("MEMBER"));
            }
        }
        self.account
            .local()
            .put(GROUPS, chat, Some(&Value::Object(g)))?;
        Ok(())
    }

    fn request_box(&self) -> Result<Vec<String>> {
        let ids = self.account.local().get(REQUEST_BOX, "chatIds")?;
        Ok(ids
            .as_ref()
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(String::from)
            .collect())
    }

    fn request_box_remove(&self, chat: &str) -> Result<()> {
        let ids = self.request_box()?;
        if ids.iter().any(|c| c == chat) {
            let kept: Vec<&String> = ids.iter().filter(|c| *c != chat).collect();
            self.account
                .local()
                .put(REQUEST_BOX, "chatIds", Some(&json!(kept)))?;
        }
        Ok(())
    }

    pub(super) fn message_request_box(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        if param_int(op, "param2").is_some_and(|n| n > 0) {
            let mut ids = self.request_box()?;
            if !ids.iter().any(|c| c == chat) {
                ids.push(chat.to_string());
            }
            self.account
                .local()
                .put(REQUEST_BOX, "chatIds", Some(&json!(ids)))?;
        } else {
            self.request_box_remove(chat)?;
        }
        Ok(None)
    }

    pub(super) fn chat_meta_sync_all(&mut self) -> Result<Option<Event>> {
        let local = self.account.local();
        let groups: Vec<String> = local
            .section(GROUPS)?
            .into_iter()
            .filter(|(_, v)| json_truthy(Some(v)))
            .map(|(k, _)| k)
            .collect();
        self.account.bulk_one_retry(
            "getChats",
            &groups,
            |chunk| {
                let request = ThriftValue::Struct(vec![
                    (1, strings(chunk)),
                    (2, ThriftValue::Bool(false)),
                    (3, ThriftValue::Bool(false)),
                ]);
                let res = self.account.call(
                    "getChats",
                    &[(1, request), (2, ThriftValue::I32(SYNC_REASON_OPERATION))],
                )?;
                for raw in items(res.as_ref().and_then(|r| field(r, 1)))
                    .iter()
                    .filter(|r| is_struct(Some(r)))
                {
                    let gid = field_text(raw, 2).unwrap_or_default();
                    let Some(mut g) = self.group(&gid)? else {
                        continue;
                    };
                    let ex = field(raw, 8)
                        .and_then(|e| field(e, 1))
                        .filter(|x| is_struct(Some(x)));
                    let invitation = field(raw, 1).map_or(Some(0), int) == Some(0);
                    g.insert("_invitationEnabled".into(), json!(invitation));
                    g.insert(
                        "_autoName".into(),
                        json!(truthy(ex.and_then(|x| field(x, 8)))),
                    );
                    g.insert(
                        "_penalized".into(),
                        json!(truthy(ex.and_then(|x| field(x, 9)))),
                    );
                    local.put(GROUPS, &gid, Some(&Value::Object(g)))?;
                }
                Ok(())
            },
            talk_limit,
        )?;
        Ok(None)
    }

    pub(super) fn group_sync(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        let result = self.account.sync_group(chat, SYNC_REASON_OPERATION, None)?;
        Ok(Some(Event::Group {
            chat_id: chat.to_string(),
            result,
        }))
    }

    pub(super) fn invite_into_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), mids) = (param(op, "param1"), mids(op, "param2")) else {
            return Ok(None);
        };
        if mids.is_empty() {
            return Ok(None);
        }
        self.add_members(chat, &mids, false, created(op))?;
        Ok(Some(Event::GroupInvite {
            chat_id: chat.to_string(),
            inviter: None,
            mids,
        }))
    }

    pub(super) fn notified_invite_into_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(inviter), mids) =
            (param(op, "param1"), param(op, "param2"), mids(op, "param3"))
        else {
            return Ok(None);
        };
        if mids.is_empty() {
            return Ok(None);
        }
        let me_invited = mids.contains(&self.account.mid);
        if self
            .account
            .sync_group(chat, SYNC_REASON_OPERATION, me_invited.then_some(inviter))?
            == GroupSync::Deleted
        {
            return Ok(None);
        }
        self.account
            .messages()
            .create_chat_if_missing(chat, Some(created(op)))?;
        if self.membership(chat)?.as_deref() == Some("INVITED") {
            self.account
                .missing_contacts(&[inviter.to_string()], SYNC_REASON_OPERATION)?;
        }
        let (chat_id, inviter) = (chat.to_string(), inviter.to_string());
        Ok(Some(if me_invited {
            Event::GroupInvited {
                chat_id,
                inviter,
                mids,
            }
        } else {
            Event::GroupInvite {
                chat_id,
                inviter: Some(inviter),
                mids,
            }
        }))
    }

    pub(super) fn cancel_chat_invitation(
        &mut self,
        op: &Value,
        key: &str,
        own: bool,
    ) -> Result<Option<Event>> {
        let (Some(chat), mids) = (param(op, "param1"), mids(op, key)) else {
            return Ok(None);
        };
        if mids.is_empty() {
            return Ok(None);
        }
        let related = own || self.account.messages().messages(chat, 1, None)?.is_empty();
        self.remove_members(chat, &mids, related)?;
        Ok(Some(Event::GroupInvitationCancelled {
            chat_id: chat.to_string(),
            mids,
        }))
    }

    pub(super) fn delete_self_from_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        self.delete_group(chat, true)?;
        self.request_box_remove(chat)?;
        Ok(Some(Event::GroupLeft {
            chat_id: chat.to_string(),
        }))
    }

    pub(super) fn notified_delete_self_from_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(mid)) = (param(op, "param1"), param(op, "param2")) else {
            return Ok(None);
        };
        self.remove_members(chat, &[mid.to_string()], true)?;
        Ok(Some(Event::GroupMemberLeft {
            chat_id: chat.to_string(),
            mid: mid.to_string(),
        }))
    }

    pub(super) fn accept_chat_invitation(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(chat) = param(op, "param1") else {
            return Ok(None);
        };
        if self.account.sync_group(chat, SYNC_REASON_OPERATION, None)? == GroupSync::Deleted {
            return Ok(None);
        }
        let Some(g) = self.group(chat)? else {
            return Ok(None);
        };
        if g.get("_membership").and_then(Value::as_str) == Some("MEMBER") {
            self.account
                .messages()
                .create_chat_if_missing(chat, Some(json_int(g.get("createdTime"))))?;
        }
        Ok(Some(Event::GroupJoined {
            chat_id: chat.to_string(),
        }))
    }

    pub(super) fn notified_accept_chat_invitation(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(mid)) = (param(op, "param1"), param(op, "param2")) else {
            return Ok(None);
        };
        let _ = self.add_members(chat, &[mid.to_string()], true, created(op));
        if self.membership(chat)?.as_deref() == Some("MEMBER") {
            self.account
                .messages()
                .create_chat_if_missing(chat, Some(created(op)))?;
        }
        Ok(Some(Event::GroupMemberJoined {
            chat_id: chat.to_string(),
            mid: mid.to_string(),
        }))
    }

    pub(super) fn delete_other_from_chat(
        &mut self,
        op: &Value,
        key: &str,
    ) -> Result<Option<Event>> {
        let (Some(chat), mids) = (param(op, "param1"), mids(op, key)) else {
            return Ok(None);
        };
        if mids.is_empty() {
            return Ok(None);
        }
        self.remove_members(chat, &mids, false)?;
        Ok(Some(Event::GroupMemberRemoved {
            chat_id: chat.to_string(),
            mids,
        }))
    }

    pub(super) fn notified_join_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(chat), Some(mid), Some(at)) = (
            param(op, "param1"),
            param(op, "param2"),
            param_int(op, "param3"),
        ) else {
            return Ok(None);
        };
        self.account.config()?.delete_media_flow(chat)?;
        self.read_queue.push(ReadEntry {
            kind: ReadKind::Join,
            created: created(op),
            chat: chat.to_string(),
            member: mid.to_string(),
            value: at,
        });
        Ok(None)
    }

    pub(super) fn notified_leave_chat(&mut self, op: &Value) -> Result<Option<Event>> {
        if let Some(chat) = param(op, "param1") {
            self.account.config()?.delete_media_flow(chat)?;
        }
        Ok(None)
    }
}
