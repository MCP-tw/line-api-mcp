use indexmap::IndexMap;
use line_core::thrift::ThriftValue;
use serde_json::{json, Map, Value};

use super::raw::{
    field, field_text, int, is_struct, items, json_truthy, mid_structs, py_int, strings, text,
    truthy,
};
use super::{Account, Error, GroupSync, Result, Talk};
use crate::structs::convert_struct;
use crate::transport::{self, NativeError};

pub const RELATION_CHUNK: i64 = 100;
pub const CONTACTS_BULK: usize = 100;
pub const USER_TYPE_BOT: i64 = 2;
pub const INVALID_LENGTH: i64 = 6;
pub const INVALID_MID: i64 = 9;
pub const NOT_A_MEMBER: i64 = 10;
const E2EE_ENABLE_FIELD: i16 = 61;

const SIZE_KEYS: [(&str, &str); 5] = [
    ("getChats", "limit.sync.groups"),
    ("getRoomsV2", "limit.sync.groups"),
    ("getContactsV3", "limit.sync.contacts"),
    (
        "getTargetProfiles",
        "function.limit.sync.relation.targetprofiles",
    ),
    (
        "getContactCalendarEvents",
        "function.limit.sync.relation.contactcalendarevents",
    ),
];

fn native(e: &Error) -> Option<&NativeError> {
    match e {
        Error::Talk(transport::Error::Native(n)) => Some(n),
        _ => None,
    }
}

pub fn native_code(e: &Error) -> Option<i64> {
    native(e).and_then(|n| n.code)
}

pub fn talk_limit(e: &Error) -> i64 {
    let Some(raw) = native(e).and_then(|n| n.raw.as_ref()) else {
        return -1;
    };
    let raw = ThriftValue::Struct(raw.clone());
    if field(&raw, 1).and_then(int) != Some(INVALID_LENGTH) {
        return -1;
    }
    let Some(ThriftValue::Map(_, _, entries)) = field(&raw, 3) else {
        return -1;
    };
    entries
        .iter()
        .find(|(k, _)| text(k).as_deref() == Some("LIMIT"))
        .map_or(-1, |(_, v)| {
            text(v).as_deref().and_then(py_int).unwrap_or(-1)
        })
}

pub fn relation_max_size(e: &Error) -> i64 {
    match native(e) {
        Some(NativeError {
            result_field: Some(4),
            raw: Some(raw),
            ..
        }) => field(&ThriftValue::Struct(raw.clone()), 1)
            .and_then(int)
            .unwrap_or(0),
        _ => 0,
    }
}

pub fn contact_from_v3(entry: &ThriftValue) -> Map<String, Value> {
    let empty = ThriftValue::Struct(Vec::new());
    let struct_or_empty = |v: Option<&ThriftValue>| {
        if is_struct(v) {
            v.unwrap().clone()
        } else {
            empty.clone()
        }
    };
    let profile = struct_or_empty(field(entry, 3));
    let status = match field(&profile, 4) {
        Some(s @ ThriftValue::Struct(_)) => field_text(s, 1),
        other => other.and_then(text),
    };
    let friend = struct_or_empty(field(entry, 4));
    let detail = struct_or_empty(
        field(&friend, 1)
            .filter(|v| truthy(Some(v)))
            .or_else(|| field(&friend, 2)),
    );
    let block = struct_or_empty(field(entry, 5));
    let user_type = field(entry, 2).and_then(int);
    let present = |v: &ThriftValue, id| field(v, id).is_some();
    let mut out = Map::new();
    let mut put = |k: &str, v: Option<Value>| {
        if let Some(v) = v {
            out.insert(k.to_string(), v);
        }
    };
    put("mid", field_text(entry, 1).map(Value::from));
    put("displayName", field_text(&profile, 2).map(Value::from));
    put(
        "displayNameOverridden",
        field_text(&detail, 3)
            .filter(|s| !s.is_empty())
            .map(Value::from),
    );
    put(
        "statusMessage",
        status.filter(|s| !s.is_empty()).map(Value::from),
    );
    put("picturePath", field_text(&profile, 3).map(Value::from));
    put("pictureStatus", field_text(&profile, 9).map(Value::from));
    put("userType", user_type.map(Value::from));
    put(
        "capableBuddy",
        Some(Value::Bool(user_type == Some(USER_TYPE_BOT))),
    );
    put(
        "isFriend",
        Some(Value::Bool(truthy(Some(&friend)) && !present(&friend, 3))),
    );
    put(
        "isBlocked",
        Some(Value::Bool(truthy(Some(&block)) && !present(&block, 3))),
    );
    put("favoriteTime", field(&detail, 4).map(super::raw::to_json));
    put("hidden", field(&detail, 6).map(super::raw::to_json));
    put("contactStatus", Some(Value::from(contact_status(entry))));
    out
}

pub fn contact_status(entry: &ThriftValue) -> &'static str {
    let get = |id| field(entry, id).filter(|v| is_struct(Some(v)));
    let has = |v: Option<&ThriftValue>, id| v.is_some_and(|v| field(v, id).is_some());
    let (friend, block, rec) = (get(4), get(5), get(6));
    let is_friend = has(friend, 1) || has(friend, 2);
    let blocked = block.and_then(|b| field(b, 1).or_else(|| field(b, 2)));
    if let Some(blocked) = blocked {
        if truthy(field(blocked, 3)) {
            return "DELETED_BLOCKED";
        }
        return if is_friend {
            "BLOCKED"
        } else {
            "BLOCKED_RECOMMENDED"
        };
    }
    if is_friend {
        "FRIEND"
    } else if has(rec, 1) {
        "RECOMMENDED"
    } else {
        "UNSPECIFIED"
    }
}

fn dedup(mids: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = indexmap::IndexSet::new();
    for m in mids {
        if !m.is_empty() {
            seen.insert(m);
        }
    }
    seen.into_iter().collect()
}

impl<T: Talk> Account<T> {
    pub fn bulk_one_retry(
        &self,
        method: &str,
        items: &[String],
        mut call: impl FnMut(&[String]) -> Result<()>,
        new_size: fn(&Error) -> i64,
    ) -> Result<()> {
        if items.is_empty() {
            return Ok(());
        }
        let size = match self.bulk_size(method).filter(|&s| s > 0) {
            Some(s) => s,
            None => {
                let key = SIZE_KEYS
                    .iter()
                    .find(|(m, _)| *m == method)
                    .map(|(_, k)| *k);
                let config = self.config()?;
                key.and_then(|k| config.current().get(k))
                    .and_then(|v| py_int(v))
                    .unwrap_or(RELATION_CHUNK)
            }
        };
        let mut run = |size: i64| -> Result<Option<Error>> {
            for (i, chunk) in items.chunks(size.max(1) as usize).enumerate() {
                if let Err(e) = call(chunk) {
                    return if i == 0 { Ok(Some(e)) } else { Err(e) };
                }
            }
            Ok(None)
        };
        let Some(err) = run(size)? else { return Ok(()) };
        let n = new_size(&err);
        if n <= 0 {
            return Err(err);
        }
        self.set_bulk_size(method, n);
        match run(n)? {
            Some(err) => Err(err),
            None => Ok(()),
        }
    }

    pub fn get_profile(&self, sync_reason: i32) -> Result<Option<Map<String, Value>>> {
        let res = self.call("getProfile", &[(1, ThriftValue::I32(sync_reason))])?;
        Ok(res
            .map(|v| convert_struct(&v, "Profile"))
            .and_then(|v| match v {
                Value::Object(m) if !m.is_empty() => Some(m),
                _ => None,
            }))
    }

    pub fn get_contacts_v3(
        &self,
        mids: &[String],
        sync_reason: i32,
    ) -> Result<IndexMap<String, ThriftValue>> {
        let mut out = IndexMap::new();
        for chunk in dedup(mids.iter().cloned()).chunks(CONTACTS_BULK) {
            let req = vec![
                (1, mid_structs(chunk)),
                (2, ThriftValue::I32(sync_reason)),
                (3, ThriftValue::Bool(false)),
            ];
            let res = self.relation("getContactsV3", req)?;
            for e in items(res.as_ref().and_then(|r| field(r, 1))) {
                if is_struct(Some(e)) && truthy(field(e, 1)) {
                    out.insert(field_text(e, 1).unwrap_or_default(), e.clone());
                }
            }
        }
        Ok(out)
    }

    fn store_contacts(
        &self,
        requested: &[String],
        entries: &IndexMap<String, ThriftValue>,
    ) -> Result<()> {
        let local = self.local();
        let got: Vec<(&str, Value)> = entries
            .iter()
            .map(|(m, e)| (m.as_str(), Value::Object(contact_from_v3(e))))
            .collect();
        if !got.is_empty() {
            local.put_many("contacts", got.iter().map(|(m, c)| (*m, c)))?;
        }
        let unregistered = local.section("unregistered")?;
        for (m, _) in &got {
            if unregistered.contains_key(*m) {
                local.put("unregistered", m, None)?;
            }
        }
        for m in requested.iter().filter(|m| !entries.contains_key(*m)) {
            if local.section("contacts")?.contains_key(m) {
                local.put("contacts", m, None)?;
            }
            local.put("unregistered", m, Some(&Value::Bool(true)))?;
        }
        Ok(())
    }

    pub fn sync_contacts(&self, mids: &[String], sync_reason: i32) -> Result<()> {
        let mids: Vec<String> = dedup(mids.iter().cloned())
            .into_iter()
            .filter(|m| *m != self.mid)
            .collect();
        self.bulk_one_retry(
            "getContactsV3",
            &mids,
            |chunk| self.store_contacts(chunk, &self.get_contacts_v3(chunk, sync_reason)?),
            relation_max_size,
        )
    }

    pub fn missing_contacts(&self, mids: &[String], sync_reason: i32) -> Result<()> {
        let stored = self.local().section("contacts")?;
        let need: Vec<String> = dedup(mids.iter().cloned())
            .into_iter()
            .filter(|m| !stored.contains_key(m))
            .collect();
        if need.is_empty() {
            return Ok(());
        }
        self.sync_contacts(&need, sync_reason)
    }

    pub fn target_profiles(&self, chunk: &[String], sync_reason: i32) -> Result<()> {
        let req = vec![(1, mid_structs(chunk)), (2, ThriftValue::I32(sync_reason))];
        let res = self.relation("getTargetProfiles", req)?;
        let mut got = IndexMap::new();
        for e in items(res.as_ref().and_then(|r| field(r, 1))) {
            if is_struct(Some(e)) && truthy(field(e, 1)) {
                got.insert(field_text(e, 1).unwrap_or_default(), e);
            }
        }
        let local = self.local();
        let current = local.section("contacts")?;
        let mut updates = Vec::new();
        for m in chunk {
            let Some(e) = got.get(m) else {
                local.put("contacts", m, None)?;
                local.put("unregistered", m, Some(&Value::Bool(true)))?;
                continue;
            };
            let prof = field(e, 3).filter(|p| is_struct(Some(p)));
            let get = |id| prof.and_then(|p| field(p, id));
            let status = match get(4) {
                Some(s @ ThriftValue::Struct(_)) => field_text(s, 1),
                other => other.and_then(text),
            };
            let mut c = match current.get(m) {
                Some(Value::Object(c)) if !c.is_empty() => c.clone(),
                _ => Map::from_iter([("mid".to_string(), json!(m))]),
            };
            for (k, v) in [
                ("displayName", get(2).and_then(text)),
                ("picturePath", get(3).and_then(text)),
                ("statusMessage", status),
            ] {
                if let Some(v) = v {
                    c.insert(k.into(), v.into());
                }
            }
            updates.push((m.as_str(), Value::Object(c)));
        }
        if !updates.is_empty() {
            local.put_many("contacts", updates.iter().map(|(m, c)| (*m, c)))?;
        }
        Ok(())
    }

    pub fn sync_group(
        &self,
        chat_mid: &str,
        sync_reason: i32,
        inviter: Option<&str>,
    ) -> Result<GroupSync> {
        let request = ThriftValue::Struct(vec![
            (1, strings(&[chat_mid])),
            (2, ThriftValue::Bool(true)),
            (3, ThriftValue::Bool(true)),
        ]);
        let local = self.local();
        let res = match self.call(
            "getChats",
            &[(1, request), (2, ThriftValue::I32(sync_reason))],
        ) {
            Err(e) if matches!(native_code(&e), Some(INVALID_MID | NOT_A_MEMBER)) => {
                local.put("groups", chat_mid, None)?;
                return Ok(GroupSync::Deleted);
            }
            other => other?,
        };
        let chats = res
            .map(|r| convert_struct(&r, "GetChatsResponse"))
            .unwrap_or(Value::Null);
        let chat = chats
            .get("chats")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .rfind(|c| c.get("chatMid").and_then(Value::as_str) == Some(chat_mid));
        let extra = chat
            .and_then(|c| c.get("extra"))
            .and_then(|e| e.get("groupExtra"))
            .filter(|g| g.is_object());
        let (Some(chat), Some(extra)) = (chat, extra) else {
            let msg = format!("{chat_mid}: no groupExtra in the answer");
            return Err(transport::Error::Native(NativeError::new("getChats", None, msg)).into());
        };
        let keys = |k: &str| -> Vec<String> {
            extra
                .get(k)
                .and_then(Value::as_object)
                .map(|m| m.keys().cloned().collect())
                .unwrap_or_default()
        };
        let (members, invitees) = (keys("memberMids"), keys("inviteeMids"));
        let is_member = members.contains(&self.mid);
        if !is_member && !invitees.contains(&self.mid) {
            local.put("groups", chat_mid, None)?;
            return Ok(GroupSync::Deleted);
        }
        let wanted: Vec<String> = members
            .iter()
            .chain(&invitees)
            .cloned()
            .chain(inviter.map(String::from))
            .collect();
        self.missing_contacts(&wanted, sync_reason)?;
        let mut rec = chat.as_object().cloned().unwrap_or_default();
        rec.insert(
            "_membership".into(),
            json!(if is_member { "MEMBER" } else { "INVITED" }),
        );
        if let Some(inviter) = inviter {
            rec.insert("_creator".into(), json!(inviter));
        }
        local.put("groups", chat_mid, Some(&Value::Object(rec)))?;
        Ok(GroupSync::Stored)
    }

    pub fn get_room(&self, room_mid: &str) -> Result<Option<ThriftValue>> {
        let res = match self.call("getRoomsV2", &[(2, strings(&[room_mid]))]) {
            Err(e) if matches!(native_code(&e), Some(INVALID_MID | NOT_A_MEMBER)) => {
                return Ok(None)
            }
            other => other?,
        };
        Ok(items(res.as_ref())
            .iter()
            .find(|r| is_struct(Some(r)) && field_text(r, 1).as_deref() == Some(room_mid))
            .cloned())
    }

    pub fn store_room(&self, room: &ThriftValue) -> Result<String> {
        let rid = field_text(room, 1).unwrap_or_default();
        let members: Vec<Value> = items(field(room, 40))
            .iter()
            .map(|m| text(m).map_or(Value::Null, Value::from))
            .collect();
        let rec = json!({"mid": rid, "memberMids": members, "notificationDisabled": truthy(field(room, 31))});
        self.local().put("rooms", &rid, Some(&rec))?;
        Ok(rid)
    }

    pub fn sync_rooms(&self, room_ids: &[String], sync_reason: i32) -> Result<()> {
        let ids = dedup(room_ids.iter().cloned());
        if ids.is_empty() {
            return Ok(());
        }
        let mut rooms = Vec::new();
        self.bulk_one_retry(
            "getRoomsV2",
            &ids,
            |chunk| {
                let res = self.call("getRoomsV2", &[(2, strings(chunk))])?;
                rooms.extend(
                    items(res.as_ref())
                        .iter()
                        .filter(|r| is_struct(Some(r)))
                        .cloned(),
                );
                Ok(())
            },
            talk_limit,
        )?;
        let stored = self.local().section("contacts")?;
        let members = dedup(
            rooms
                .iter()
                .flat_map(|r| items(field(r, 40)).iter().filter_map(text)),
        );
        let missing: Vec<String> = members
            .into_iter()
            .filter(|m| !stored.contains_key(m))
            .collect();
        if !missing.is_empty() {
            self.sync_contacts(&missing, sync_reason)?;
        }
        let returned: Vec<String> = rooms.iter().filter_map(|r| field_text(r, 1)).collect();
        for rid in ids.iter().filter(|r| !returned.contains(r)) {
            self.local().put("rooms", rid, None)?;
        }
        for r in &rooms {
            let rid = self.store_room(r)?;
            self.messages().ensure_chat(&rid)?;
        }
        Ok(())
    }

    pub fn get_settings(&self, sync_reason: i32) -> Result<()> {
        let res = self.call("getSettings", &[(1, ThriftValue::I32(sync_reason))])?;
        let enabled = res
            .as_ref()
            .is_some_and(|r| truthy(field(r, E2EE_ENABLE_FIELD)));
        self.config()?.set_e2ee_enable(enabled)?;
        Ok(())
    }

    pub fn relation_ids(&self, method: &str, field2: i32) -> Result<Vec<String>> {
        let mut out = indexmap::IndexSet::new();
        let mut token: Option<String> = None;
        loop {
            let mut req: Vec<(i16, ThriftValue)> = token
                .take()
                .map(|t| (1, ThriftValue::String(t)))
                .into_iter()
                .collect();
            req.push((2, ThriftValue::I32(field2)));
            let res = self.relation(method, req)?;
            out.extend(
                items(res.as_ref().and_then(|r| field(r, 1)))
                    .iter()
                    .map(|m| text(m).unwrap_or_default()),
            );
            match res.as_ref().and_then(|r| field(r, 2)) {
                Some(t) => token = Some(text(t).unwrap_or_default()),
                None => return Ok(out.into_iter().collect()),
            }
        }
    }

    pub fn contacts_for_members(&self, mids: &[String], sync_reason: i32) -> Result<()> {
        let stored = self.local().section("contacts")?;
        let (known, missing): (Vec<String>, Vec<String>) = dedup(mids.iter().cloned())
            .into_iter()
            .partition(|m| stored.contains_key(m));
        if !missing.is_empty() {
            self.sync_contacts(&missing, sync_reason)?;
        }
        let known: Vec<String> = known.into_iter().filter(|m| *m != self.mid).collect();
        self.bulk_one_retry(
            "getTargetProfiles",
            &known,
            |chunk| self.target_profiles(chunk, sync_reason),
            relation_max_size,
        )
    }

    pub fn sync_groups(&self, mids: &[String], sync_reason: i32) -> Result<()> {
        let mids = dedup(mids.iter().cloned());
        let mut returned = std::collections::HashSet::new();
        self.bulk_one_retry(
            "getChats",
            &mids,
            |chunk| self.get_chats(chunk, sync_reason, &mut returned),
            talk_limit,
        )?;
        let groups = self.local().section("groups")?;
        for m in mids
            .iter()
            .filter(|m| !returned.contains(*m) && groups.contains_key(*m))
        {
            self.local().put("groups", m, None)?;
        }
        Ok(())
    }

    fn get_chats(
        &self,
        chunk: &[String],
        sync_reason: i32,
        returned: &mut std::collections::HashSet<String>,
    ) -> Result<()> {
        let request = ThriftValue::Struct(vec![
            (1, strings(chunk)),
            (2, ThriftValue::Bool(true)),
            (3, ThriftValue::Bool(true)),
        ]);
        let res = self.call(
            "getChats",
            &[(1, request), (2, ThriftValue::I32(sync_reason))],
        )?;
        let res = res
            .map(|r| convert_struct(&r, "GetChatsResponse"))
            .unwrap_or(Value::Null);
        for chat in res
            .get("chats")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let Some(extra) = chat
                .get("extra")
                .and_then(|e| e.get("groupExtra"))
                .filter(|g| g.is_object())
            else {
                continue;
            };
            let gid = chat
                .get("chatMid")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_string();
            returned.insert(gid.clone());
            let keys = |k: &str| -> Vec<String> {
                extra
                    .get(k)
                    .and_then(Value::as_object)
                    .map(|m| m.keys().cloned().collect())
                    .unwrap_or_default()
            };
            let (members, invitees) = (keys("memberMids"), keys("inviteeMids"));
            let everyone: Vec<String> = members.iter().chain(&invitees).cloned().collect();
            self.contacts_for_members(&everyone, sync_reason)?;
            let membership = if members.contains(&self.mid) {
                Some("MEMBER")
            } else {
                invitees.contains(&self.mid).then_some("INVITED")
            };
            let rec = membership.map(|m| {
                let mut rec = chat.as_object().cloned().unwrap_or_default();
                rec.insert("_membership".into(), json!(m));
                Value::Object(rec)
            });
            self.local().put("groups", &gid, rec.as_ref())?;
        }
        Ok(())
    }

    pub fn contact_stored(&self, mid: &str) -> Result<bool> {
        Ok(json_truthy(self.local().get("contacts", mid)?.as_ref()))
    }
}
