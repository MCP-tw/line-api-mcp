use serde_json::{json, Map, Value};

use super::{id_of, lock, Account};
use crate::format::{chat_kind, int_of, is_group, mentionees, py_str, truthy};
use crate::{Error, Result};

const UNREAD_PER_CHAT_MAX: i64 = 5;

fn text(v: Option<&Value>) -> String {
    v.filter(|v| truthy(Some(v)))
        .map(py_str)
        .unwrap_or_default()
}

fn opt(v: Option<&Value>) -> Value {
    v.cloned().unwrap_or(Value::Null)
}

fn take<T>(items: Vec<T>, limit: i64) -> Vec<T> {
    items.into_iter().take(limit.max(1) as usize).collect()
}

impl Account {
    pub fn search_contacts(&self, query: &str, limit: i64, refresh: bool) -> Result<Value> {
        self.pacer.before_action();
        let cached = lock(&self.cache).contact_ids.clone().filter(|_| !refresh);
        let ids = match cached {
            Some(ids) => ids,
            None => {
                let ids = self.talk.all_contact_ids()?;
                lock(&self.cache).contact_ids = Some(ids.clone());
                ids
            }
        };
        let refs: Vec<&str> = ids.iter().map(String::as_str).collect();
        let contacts = self.talk.contacts(&refs)?;
        let q = query.trim().to_lowercase();
        let mut hits = Vec::new();
        for m in &ids {
            let Some(c) = contacts.get(m) else { continue };
            let names = [
                text(c.get("displayName")),
                text(c.get("displayNameOverridden")),
            ];
            if !q.is_empty() && !names.iter().any(|n| n.to_lowercase().contains(&q)) {
                continue;
            }
            let mid = c
                .get("mid")
                .filter(|v| truthy(Some(v)))
                .cloned()
                .unwrap_or_else(|| json!(m));
            let [name, nick] = names;
            hits.push(json!({
                "mid": mid, "display_name": name, "nickname": (!nick.is_empty()).then_some(nick),
                "status_message": opt(c.get("statusMessage")),
            }));
        }
        let mut out = Map::new();
        out.insert("total_friends".into(), ids.len().into());
        out.insert("matches".into(), hits.len().into());
        out.insert("contacts".into(), take(hits, limit).into());
        self.with_cache(out)
    }

    pub fn search_groups(
        &self,
        query: &str,
        limit: i64,
        include_invited: bool,
        refresh: bool,
    ) -> Result<Value> {
        self.pacer.before_action();
        let cached = lock(&self.cache).chat_mids.clone().filter(|_| !refresh);
        let mids = match cached {
            Some(mids) => mids,
            None => {
                let mids = self.talk.all_chat_mids(include_invited)?;
                lock(&self.cache).chat_mids = Some(mids.clone());
                mids
            }
        };
        let refs: Vec<&str> = mids.iter().map(String::as_str).collect();
        let chats = self.talk.groups(&refs)?;
        let q = query.trim().to_lowercase();
        let mut hits = Vec::new();
        for m in &mids {
            let Some(chat) = chats.get(m) else { continue };
            let name = text(chat.get("chatName"));
            if !q.is_empty() && !name.to_lowercase().contains(&q) {
                continue;
            }
            let id = chat
                .get("chatMid")
                .filter(|v| truthy(Some(v)))
                .cloned()
                .unwrap_or_else(|| json!(m));
            hits.push(
                json!({"chat_id": id, "name": name, "member_count": Self::member_mids(chat).len()}),
            );
        }
        let mut out = Map::new();
        out.insert("total_groups".into(), mids.len().into());
        out.insert("matches".into(), hits.len().into());
        out.insert("groups".into(), take(hits, limit).into());
        self.with_cache(out)
    }

    fn sorted_boxes(&self, force: bool) -> Result<Vec<Value>> {
        let mut boxes = self.boxes(force)?;
        boxes.sort_by_key(|b| std::cmp::Reverse(Self::box_time(b)));
        Ok(boxes)
    }

    pub fn list_recent_chats(
        &self,
        limit: i64,
        refresh: bool,
        exclude_official: bool,
    ) -> Result<Value> {
        self.catch_up();
        self.pacer.before_action();
        let mut boxes = self.sorted_boxes(refresh)?;
        if exclude_official {
            let ids: Vec<String> = boxes.iter().map(id_of).collect();
            let official = self.official_set(&ids)?;
            boxes.retain(|b| !official.contains(&id_of(b)));
        }
        let boxes = take(boxes, limit);
        let last: Vec<Option<&Value>> = boxes.iter().map(|b| b["lastMessages"].get(0)).collect();
        let mut mids: Vec<String> = boxes.iter().map(id_of).collect();
        mids.extend(
            last.iter()
                .flatten()
                .filter_map(|m| m.get("from").and_then(Value::as_str))
                .map(String::from),
        );
        let names = self.names(&mids)?;
        let mut out = Vec::new();
        for (b, m) in boxes.iter().zip(&last) {
            let id = id_of(b);
            let mut item = Map::new();
            item.insert("chat_id".into(), b["id"].clone());
            item.insert("kind".into(), chat_kind(&id).into());
            item.insert(
                "name".into(),
                names.get(&id).cloned().unwrap_or_default().into(),
            );
            item.insert("unread".into(), int_of(b.get("unreadCount"))?.into());
            if let Some(m) = m.filter(|m| truthy(Some(m))) {
                item.insert("last_message".into(), self.format(m, &names));
            }
            out.push(Value::Object(item));
        }
        let mut result = Map::new();
        result.insert("chats".into(), out.into());
        self.with_cache(result)
    }

    pub fn list_unread(
        &self,
        limit: i64,
        messages_per_chat: i64,
        exclude_official: bool,
        refresh: bool,
    ) -> Result<Value> {
        self.catch_up();
        self.pacer.before_action();
        let mut all_unread = Vec::new();
        for b in self.boxes(refresh)? {
            if int_of(b.get("unreadCount"))? > 0 {
                all_unread.push(b);
            }
        }
        all_unread.sort_by_key(|b| std::cmp::Reverse(Self::box_time(b)));
        let ids: Vec<String> = all_unread.iter().map(id_of).collect();
        let official = self.official_set(&ids)?;
        let people: Vec<&Value> = all_unread
            .iter()
            .filter(|b| !official.contains(&id_of(b)))
            .collect();
        let shown: Vec<&Value> = if exclude_official {
            people.clone()
        } else {
            all_unread.iter().collect()
        };
        let unread = take(shown, limit);
        let per = messages_per_chat.clamp(1, UNREAD_PER_CHAT_MAX) as usize;
        let msgs: Vec<Vec<Value>> = unread
            .iter()
            .map(|b| {
                b["lastMessages"]
                    .as_array()
                    .map(|a| a.iter().take(per).cloned().collect())
                    .unwrap_or_default()
            })
            .collect();
        let mut mids: Vec<String> = unread.iter().map(|b| id_of(b)).collect();
        for ms in &msgs {
            mids.extend(
                ms.iter()
                    .filter_map(|m| m.get("from").and_then(Value::as_str))
                    .map(String::from),
            );
        }
        for ms in &msgs {
            for m in ms {
                mids.extend(
                    mentionees(m)
                        .iter()
                        .filter_map(|x| x.get("M").and_then(Value::as_str))
                        .map(String::from),
                );
            }
        }
        let names = self.names(&mids)?;
        let mut out = Vec::new();
        for (b, ms) in unread.iter().zip(&msgs) {
            let id = id_of(b);
            let mut formatted: Vec<Value> = ms.iter().map(|m| self.format(m, &names)).collect();
            formatted.sort_by(|a, b| a["time"].as_str().cmp(&b["time"].as_str()));
            self.remember(&id, ms);
            let mut item = Map::new();
            item.insert("chat_id".into(), b["id"].clone());
            item.insert("kind".into(), chat_kind(&id).into());
            item.insert(
                "name".into(),
                names.get(&id).cloned().unwrap_or_default().into(),
            );
            item.insert("official".into(), official.contains(&id).into());
            item.insert("unread".into(), int_of(b.get("unreadCount"))?.into());
            if b.get("unreadExact") == Some(&Value::Bool(false)) {
                item.insert("unread_is_minimum".into(), true.into());
            }
            item.insert(
                "mentions_me".into(),
                formatted
                    .iter()
                    .any(|m| truthy(m.get("mentions_me")))
                    .into(),
            );
            item.insert("latest_messages".into(), formatted.into());
            out.push(Value::Object(item));
        }
        let count = |bs: &[&Value]| -> Result<i64> {
            bs.iter().map(|b| int_of(b.get("unreadCount"))).sum()
        };
        let all: Vec<&Value> = all_unread.iter().collect();
        let (n_all, n_people) = (count(&all)?, count(&people)?);
        let mut result = Map::new();
        result.insert("unread_chats".into(), all.len().into());
        result.insert("unread_messages".into(), n_all.into());
        result.insert(
            "people_and_groups".into(),
            json!({"chats": people.len(), "messages": n_people}),
        );
        result.insert(
            "official_accounts".into(),
            json!({"chats": all.len() - people.len(), "messages": n_all - n_people}),
        );
        result.insert(
            "showing".into(),
            if exclude_official {
                "people and groups only"
            } else {
                "all"
            }
            .into(),
        );
        result.insert("chats".into(), out.into());
        if all
            .iter()
            .any(|b| b.get("unreadExact") == Some(&Value::Bool(false)))
        {
            result.insert(
                "note".into(),
                "some counts are lower bounds (unread_is_minimum): the last full sync could not count those chats \
and only saw their newest message"
                    .into(),
            );
        }
        self.with_cache(result)
    }

    pub fn get_group_members(&self, chat_id: &str, include_invitees: bool) -> Result<Value> {
        if chat_kind(chat_id) == "square" {
            self.pacer.before_action();
            return Err(Error::NotImplemented(
                "Square chats are only supported on LINE for Mac, not android".into(),
            ));
        }
        if !is_group(chat_id) {
            return Err(Error::Value("not a group chat id (C...)".into()));
        }
        self.pacer.before_action();
        let Some(chat) = self.talk.groups(&[chat_id])?.remove(chat_id) else {
            return Err(Error::Lookup(
                "group not found (or you are not a member)".into(),
            ));
        };
        let keys = |k: &str| -> Vec<String> {
            chat.pointer(&format!("/extra/groupExtra/{k}"))
                .and_then(Value::as_object)
                .map(|m| m.keys().cloned().collect())
                .unwrap_or_default()
        };
        let members = keys("memberMids");
        let invitees = if include_invitees {
            keys("inviteeMids")
        } else {
            Vec::new()
        };
        let me = self.mid();
        let others: Vec<&str> = members
            .iter()
            .chain(&invitees)
            .map(String::as_str)
            .filter(|m| *m != me)
            .collect();
        let contacts = if others.is_empty() {
            Map::new()
        } else {
            self.talk.group_member_contacts(&others)?
        };
        let friends = lock(&self.cache).contact_ids.clone().unwrap_or_default();
        let row = |mid: &str, invited: bool| -> Value {
            if mid == me {
                return json!({"mid": mid, "display_name": self.display_name(), "is_me": true});
            }
            let empty = json!({});
            let c = contacts.get(mid).unwrap_or(&empty);
            let nick = c
                .get("displayNameOverridden")
                .filter(|v| truthy(Some(v)))
                .cloned()
                .unwrap_or(Value::Null);
            let mut r = Map::new();
            r.insert("mid".into(), mid.into());
            r.insert("display_name".into(), opt(c.get("displayName")));
            r.insert("nickname".into(), nick);
            if !friends.is_empty() {
                r.insert("is_friend".into(), friends.iter().any(|f| f == mid).into());
            }
            if invited {
                r.insert("invited".into(), true.into());
            }
            Value::Object(r)
        };
        let mut rows: Vec<Value> = members.iter().map(|m| row(m, false)).collect();
        rows.extend(invitees.iter().map(|m| row(m, true)));
        Ok(json!({
            "chat_id": chat_id, "name": opt(chat.get("chatName")), "member_count": members.len(), "members": rows,
        }))
    }
}
