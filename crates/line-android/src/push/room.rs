use serde_json::Value;

use super::ops::{created, mids, param, param_int};
use super::{Event, Processor, Result, Talk, SYNC_REASON_OPERATION};

const ROOMS: &str = "rooms";

impl<T: Talk> Processor<T> {
    fn update_room_members(
        &self,
        room: &str,
        f: impl FnOnce(Vec<Value>) -> Vec<Value>,
    ) -> Result<()> {
        let local = self.account.local();
        if let Some(Value::Object(mut rec)) = local.get(ROOMS, room)? {
            let members = rec
                .get("memberMids")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            rec.insert("memberMids".into(), Value::Array(f(members)));
            local.put(ROOMS, room, Some(&Value::Object(rec)))?;
        }
        Ok(())
    }

    pub(super) fn create_room(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(room) = param(op, "param1") else {
            return Ok(None);
        };
        if let Some(r) = self.account.get_room(room)? {
            let rid = self.account.store_room(&r)?;
            self.account
                .messages()
                .create_chat_if_missing(&rid, Some(created(op)))?;
        }
        Ok(None)
    }

    pub(super) fn invite_into_room(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(room), mids) = (param(op, "param1"), mids(op, "param2")) else {
            return Ok(None);
        };
        if mids.is_empty() {
            return Ok(None);
        }
        self.account
            .missing_contacts(&mids, SYNC_REASON_OPERATION)?;
        self.update_room_members(room, |members| {
            let mut out = Vec::new();
            for m in members.into_iter().chain(mids.into_iter().map(Value::from)) {
                if !out.contains(&m) {
                    out.push(m);
                }
            }
            out
        })?;
        Ok(None)
    }

    pub(super) fn room_sync(&mut self, op: &Value) -> Result<Option<Event>> {
        if let (Some(room), Some(_), Some(_)) = (
            param(op, "param1"),
            param(op, "param2"),
            param(op, "param3"),
        ) {
            self.account
                .sync_rooms(&[room.to_string()], SYNC_REASON_OPERATION)?;
        }
        Ok(None)
    }

    pub(super) fn leave_room(&mut self, op: &Value) -> Result<Option<Event>> {
        if let Some(room) = param(op, "param1") {
            self.account.messages().delete_chat(room)?;
            self.account.local().put(ROOMS, room, None)?;
        }
        Ok(None)
    }

    pub(super) fn notified_leave_room(&mut self, op: &Value) -> Result<Option<Event>> {
        let (Some(room), Some(mid)) = (param(op, "param1"), param(op, "param2")) else {
            return Ok(None);
        };
        self.account
            .missing_contacts(&[mid.to_string()], SYNC_REASON_OPERATION)?;
        self.account.config()?.delete_media_flow(room)?;
        self.update_room_members(room, |members| {
            members
                .into_iter()
                .filter(|m| m.as_str() != Some(mid))
                .collect()
        })?;
        Ok(None)
    }

    pub(super) fn update_room(&mut self, op: &Value) -> Result<Option<Event>> {
        if let (Some(room), Some(bits)) = (param(op, "param1"), param_int(op, "param2")) {
            if bits & 1 != 0 {
                self.account
                    .sync_rooms(&[room.to_string()], SYNC_REASON_OPERATION)?;
            }
        }
        Ok(None)
    }
}
