use line_core::thrift::ThriftValue;
use serde_json::{Map, Value};

use super::send::{message_fields, Outgoing};
use super::value::{field, has, int, is_struct, py_int, py_str, raw, s, st, text, truthy};
use super::{Result, Talk};
use crate::config::SQUARE_PATH;
use crate::structs::convert_struct;
use crate::transport::NativeError;

const SERVICE_SQUARE: i64 = 2;
const MEMBERSHIP_LEFT: i64 = 2;
const THREAD_DELETED: i64 = 2;
const NOT_FOUND: i64 = 404;

impl Talk {
    pub fn square_my_member_mid(&self, chat: &str) -> Result<String> {
        let mut row = self
            .local()
            .get("squareChats", chat)?
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        let set = |k: &str| row.get(k).is_some_and(truthy);
        if set("myMemberMid") && set("hasVisibility") && set("hasSearchable") {
            return Ok(py_str(&row["myMemberMid"]));
        }
        let res =
            self.session
                .call_path(SQUARE_PATH, "getSquareChat", &[(1, st(vec![(1, s(chat))]))])?;
        let chat_struct = field(res.as_ref(), 1).filter(|v| is_struct(Some(v)));
        let member = field(res.as_ref(), 2).filter(|v| is_struct(Some(v)));
        let mid = text(field(member, 1)).filter(|m| !m.is_empty());
        let (Some(mid), false) = (mid, int(field(member, 4)) == Some(MEMBERSHIP_LEFT)) else {
            return Err(NativeError::new(
                "getSquareChat",
                None,
                "not a member of this Square chat (no SquareChatMember, or membershipState LEFT): \
LINE for Android has no my_member_mid to send from",
            )
            .into());
        };
        row.insert("myMemberMid".into(), mid.clone().into());
        row.insert("hasVisibility".into(), has(chat_struct, 10).into());
        row.insert("hasSearchable".into(), has(chat_struct, 11).into());
        self.local()
            .put("squareChats", chat, Some(&Value::Object(row)))?;
        Ok(mid)
    }

    pub(super) fn send_square_message(&self, out: &Outgoing) -> Result<Value> {
        let to = out.to.as_str();
        let thread = if to.starts_with('t') {
            let Some(thread) = self.square_thread(to)? else {
                return Err(NativeError::new(
                    "sendSquareThreadMessage",
                    Some(14),
                    "Can't send a message due to no local thread chat.",
                )
                .into());
            };
            Some(thread)
        } else {
            None
        };
        let base = thread.as_ref().map(|t| py_str(&t["baseChatId"]));
        let sender = self.square_my_member_mid(base.as_deref().unwrap_or(to))?;
        let plain = Outgoing {
            forward_from: None,
            ..out.clone()
        };
        let mut msg = self.build_message(&plain);
        let m = msg.as_object_mut().expect("object");
        if out.reply_to.as_deref().is_some_and(|r| !r.is_empty()) {
            m.insert("relatedMessageServiceCode".into(), SERVICE_SQUARE.into());
        }
        m.insert("from".into(), sender.into());
        let seq = match out.seq {
            Some(seq) => seq,
            None => self.next_local_message_id()?,
        };
        let square_message = st(vec![
            (1, st(message_fields(&msg))),
            (3, ThriftValue::I32(3)),
            (4, ThriftValue::I64(0)),
            (5, ThriftValue::I32(1)),
        ]);
        let res = match &base {
            Some(base) => {
                let req = st(vec![
                    (1, ThriftValue::I32(seq as i32)),
                    (2, s(base.as_str())),
                    (3, s(to)),
                    (4, square_message),
                ]);
                self.session
                    .call_path(SQUARE_PATH, "sendSquareThreadMessage", &[(1, req)])?
            }
            None => {
                let req = st(vec![
                    (1, ThriftValue::I32(seq as i32)),
                    (2, s(to)),
                    (3, square_message),
                ]);
                self.session
                    .call_path(SQUARE_PATH, "sendMessage", &[(1, req)])?
            }
        };
        let created = field(res.as_ref(), 1).filter(|v| is_struct(Some(v)));
        let sent = field(created, 1)
            .map(|v| convert_struct(v, "Message"))
            .unwrap_or(Value::Null);
        let mut result = msg.as_object().cloned().unwrap_or_default();
        for key in ["id", "createdTime"] {
            if let Some(v) = sent.get(key) {
                result.insert(key.into(), v.clone());
            }
        }
        result.insert("seq".into(), seq.into());
        Ok(Value::Object(result))
    }

    pub fn square_thread(&self, thread: &str) -> Result<Option<Map<String, Value>>> {
        let row = self
            .local()
            .get("squareThreads", thread)?
            .and_then(|v| v.as_object().cloned());
        let rev = |r: &Map<String, Value>, k: &str| py_int(r.get(k));
        if let Some(r) = &row {
            if rev(r, "threadChatRevision") > 0 && rev(r, "membershipRevision") > 0 {
                return Ok(row);
            }
        }
        let params = [(1, st(vec![(1, s(thread)), (2, ThriftValue::Bool(true))]))];
        let res = match self
            .session
            .call_path(SQUARE_PATH, "getSquareThread", &params)
        {
            Ok(res) => res,
            Err(e)
                if e.native()
                    .is_some_and(|n| n.declared && n.code == Some(NOT_FOUND)) =>
            {
                return Ok(row)
            }
            Err(e) => return Err(e.into()),
        };
        let th = field(res.as_ref(), 1).filter(|v| is_struct(Some(v)));
        if int(field(th, 5)).unwrap_or(0) != THREAD_DELETED {
            let mut new = row.clone().unwrap_or_default();
            let answer_rev = int(field(th, 8)).unwrap_or(0);
            if row
                .as_ref()
                .is_none_or(|r| rev(r, "threadChatRevision") <= answer_rev)
            {
                let str_of = |id| text(field(th, id)).map_or(Value::Null, Value::from);
                new.insert("threadChatId".into(), str_of(1));
                new.insert("baseChatId".into(), str_of(2));
                new.insert("groupId".into(), str_of(3));
                new.insert("rootMessageServerId".into(), str_of(4));
                new.insert("state".into(), raw(field(th, 5)));
                new.insert("expireAt".into(), raw(field(th, 6)));
                new.insert("readOnlyAt".into(), raw(field(th, 7)));
                new.insert("threadChatRevision".into(), answer_rev.into());
            }
            let member = field(res.as_ref(), 2).filter(|v| is_struct(Some(v)));
            if let Some(member) = member {
                let member_rev = int(field(Some(member), 4)).unwrap_or(0);
                if row
                    .as_ref()
                    .is_none_or(|r| rev(r, "membershipRevision") <= member_rev)
                {
                    new.insert("membershipState".into(), raw(field(Some(member), 5)));
                    new.insert("membershipRevision".into(), member_rev.into());
                }
            }
            if new.get("threadChatId").is_some_and(truthy) {
                self.local()
                    .put("squareThreads", thread, Some(&Value::Object(new)))?;
            }
        }
        Ok(self
            .local()
            .get("squareThreads", thread)?
            .and_then(|v| v.as_object().cloned()))
    }
}
