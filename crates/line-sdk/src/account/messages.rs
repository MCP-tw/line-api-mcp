use std::collections::HashSet;

use line_android::talk::MentionPart;
use serde_json::{json, Map, Value};

use super::{id_of, lock, Account};
use crate::format::{
    chat_kind, first_truthy, int_of, is_group, is_square, is_user, iso_time, mentionees, msg_time,
    parse_mentions, py_repr, py_str, readers, to_type, truthy,
};
use crate::{Error, Result};

const PAGE: i64 = 50;
const MAX_PAGES: i64 = 10;
const UNSEND_LIMIT_MS: i64 = 24 * 60 * 60 * 1000;
const REACTIONS: [&str; 6] = ["nice", "love", "fun", "amazing", "sad", "omg"];

fn from_is(m: &Value, mid: &str) -> bool {
    m.get("from").and_then(Value::as_str) == Some(mid)
}

fn froms(msgs: &[Value]) -> Vec<String> {
    msgs.iter()
        .filter_map(|m| m.get("from").and_then(Value::as_str))
        .map(String::from)
        .collect()
}

fn local_id(m: &Value) -> bool {
    m.get("id")
        .map(py_str)
        .is_some_and(|id| id.starts_with("local-"))
}

fn square_refused(chat: &str) -> bool {
    chat_kind(chat) == "square" || is_square(chat)
}

impl Account {
    fn older(&self, chat: &str, anchor: &Value, count: i64) -> Result<Vec<Value>> {
        let t = int_of(anchor.get("createdTime"))?;
        let id = anchor
            .get("id")
            .filter(|v| truthy(Some(v)))
            .map(py_str)
            .unwrap_or_default();
        Ok(self.db().messages(chat, count, Some((t, &id)))?)
    }

    fn mark_count(&self, chat: &str, formatted: &mut [Value]) -> Result<()> {
        let ranges = self.read_ranges(chat)?;
        let current: Option<HashSet<String>> = if is_group(chat) {
            Some(Self::member_mids(&self.group(chat)?).into_iter().collect())
        } else {
            None
        };
        for f in formatted.iter_mut() {
            if !truthy(f.get("is_me")) || !truthy(f.get("id")) || local_id(f) {
                continue;
            }
            let Some(who) = readers(&py_str(&f["id"]), &ranges) else {
                break;
            };
            let n = who
                .iter()
                .filter(|r| *r != self.mid() && current.as_ref().is_none_or(|c| c.contains(*r)))
                .count();
            f["read_count"] = n.into();
        }
        Ok(())
    }

    pub fn get_messages(
        &self,
        chat_id: &str,
        count: i64,
        before_message_id: Option<&str>,
        mark_as_read: bool,
        refresh: bool,
    ) -> Result<Value> {
        self.catch_up();
        self.pacer.before_action();
        let before = before_message_id.filter(|b| !b.is_empty());
        let mut msgs = match before {
            Some(before) => {
                let anchor = self.indexed(chat_id, before).ok_or_else(|| {
                    Error::Value(
                        "before_message_id must be a message id returned earlier for this chat"
                            .into(),
                    )
                })?;
                let mut msgs = self.older(chat_id, &anchor, count)?;
                msgs.retain(|m| id_of(m) != before);
                msgs
            }
            None => self.recent(chat_id, refresh)?,
        };
        let page = count.clamp(1, PAGE) as usize;
        msgs.truncate(page);
        self.remember(chat_id, &msgs);
        let mut mids = vec![chat_id.to_string()];
        mids.extend(froms(&msgs));
        for m in &msgs {
            mids.extend(
                mentionees(m)
                    .iter()
                    .filter_map(|x| x.get("M").and_then(Value::as_str))
                    .map(String::from),
            );
        }
        let names = self.names(&mids)?;
        let mut ordered = msgs.clone();
        ordered.sort_by_key(msg_time);
        let mut formatted: Vec<Value> = ordered.iter().map(|m| self.format(m, &names)).collect();
        if formatted.iter().any(|f| truthy(f.get("is_me"))) {
            let _ = self.mark_count(chat_id, &mut formatted);
        }
        self.pacer.mark_read(chat_id);
        let mut read_up_to = None;
        if mark_as_read && before.is_none() {
            let recent = self.recent(chat_id, false)?;
            read_up_to = self.send_read_receipt(chat_id, &recent)?;
        }
        Ok(json!({
            "read_receipt_sent": read_up_to.is_some(),
            "chat_id": chat_id, "chat_name": names.get(chat_id).cloned().unwrap_or_default(),
            "kind": chat_kind(chat_id), "messages": formatted,
            "has_more": msgs.len() as i64 >= count.min(PAGE),
        }))
    }

    pub fn search_messages(
        &self,
        chat_id: &str,
        query: &str,
        max_pages: i64,
        limit: i64,
    ) -> Result<Value> {
        self.catch_up();
        let q = query.trim().to_lowercase();
        if q.is_empty() {
            return Err(Error::Value("query is empty".into()));
        }
        self.pacer.before_action();
        let mut batch = self.recent(chat_id, false)?;
        let (mut scanned, mut hits, mut oldest): (usize, Vec<Value>, Option<Value>) =
            (0, Vec::new(), None);
        for page in 0..max_pages.clamp(1, MAX_PAGES) {
            if page > 0 {
                let Some(anchor) = oldest.as_ref() else { break };
                self.pacer.before_scroll();
                let anchor_id = id_of(anchor);
                batch = self.older(chat_id, anchor, PAGE)?;
                batch.retain(|m| id_of(m) != anchor_id);
            }
            if batch.is_empty() {
                break;
            }
            self.remember(chat_id, &batch);
            for m in &batch {
                let text = m
                    .get("text")
                    .filter(|v| truthy(Some(v)))
                    .map(py_str)
                    .unwrap_or_default();
                if text.to_lowercase().contains(&q) {
                    hits.push(m.clone());
                }
            }
            scanned += batch.len();
            oldest = batch.iter().min_by_key(|m| msg_time(m)).cloned();
            if hits.len() as i64 >= limit {
                break;
            }
        }
        hits.sort_by_key(|m| std::cmp::Reverse(msg_time(m)));
        hits.truncate(limit.max(1) as usize);
        let mut mids = vec![chat_id.to_string()];
        mids.extend(froms(&hits));
        let names = self.names(&mids)?;
        let oldest_time = oldest.as_ref().map_or(String::new(), |o| {
            iso_time(first_truthy(o, &["deliveredTime", "createdTime"]))
        });
        let matches: Vec<Value> = hits.iter().map(|m| self.format(m, &names)).collect();
        Ok(json!({
            "chat_id": chat_id, "chat_name": names.get(chat_id).cloned().unwrap_or_default(), "query": query,
            "scanned_messages": scanned, "oldest_scanned": oldest_time, "matches": matches,
        }))
    }

    pub fn get_read_status(
        &self,
        chat_id: &str,
        message_ids: &[String],
        count: i64,
        mine_only: bool,
        refresh: bool,
    ) -> Result<Value> {
        self.catch_up();
        self.pacer.before_action();
        let (mut msgs, missing) = if message_ids.is_empty() {
            let recent = self.recent(chat_id, refresh)?;
            let mine = recent
                .into_iter()
                .filter(|m| !mine_only || from_is(m, self.mid()));
            (
                mine.take(count.clamp(1, 20) as usize).collect::<Vec<_>>(),
                Vec::new(),
            )
        } else {
            let mut found = Vec::new();
            let mut missing = Vec::new();
            for id in message_ids {
                match self.find_message(chat_id, id)? {
                    Some(m) => found.push(m),
                    None => missing.push(id.clone()),
                }
            }
            (found, missing)
        };
        msgs.retain(|m| !local_id(m));
        if msgs.is_empty() {
            return Ok(json!({
                "chat_id": chat_id, "messages": [], "missing": missing,
                "note": "no matching messages (only the latest 50 are searched)",
            }));
        }
        let ranges = self.read_ranges(chat_id)?;
        let me = self.mid().to_string();
        let members: Vec<String> = if is_group(chat_id) {
            Self::member_mids(&self.group(chat_id)?)
                .into_iter()
                .filter(|m| *m != me)
                .collect()
        } else if is_user(chat_id) {
            vec![chat_id.to_string()]
        } else if chat_kind(chat_id) == "square" {
            Vec::new()
        } else {
            ranges.keys().filter(|m| **m != me).cloned().collect()
        };
        let mut mids = members.clone();
        mids.extend(ranges.keys().cloned());
        mids.push(me.clone());
        let names = self.names(&mids)?;
        let label = |m: &str| {
            names
                .get(m)
                .filter(|n| !n.is_empty())
                .cloned()
                .unwrap_or_else(|| m.to_string())
        };
        msgs.sort_by_key(msg_time);
        let current: Option<HashSet<&String>> =
            (is_group(chat_id) && !members.is_empty()).then(|| members.iter().collect());
        let mut out = Vec::new();
        for m in &msgs {
            let sender = m.get("from").and_then(Value::as_str).unwrap_or_default();
            let who: Vec<String> = readers(&id_of(m), &ranges)
                .ok_or_else(|| {
                    Error::Value(format!(
                        "invalid literal for int() with base 10: {}",
                        py_repr(&id_of(m))
                    ))
                })?
                .into_iter()
                .filter(|r| {
                    *r != me && r != sender && current.as_ref().is_none_or(|c| c.contains(r))
                })
                .collect();
            let mut item = self.format(m, &names);
            item["read_count"] = who.len().into();
            item["read_by"] = who.iter().map(|r| label(r)).collect::<Vec<_>>().into();
            if !members.is_empty() {
                let not_read: Vec<String> = members
                    .iter()
                    .filter(|x| !who.contains(x) && **x != me && *x != sender)
                    .map(|x| label(x))
                    .collect();
                item["not_read_by"] = not_read.into();
            }
            out.push(item);
        }
        let chat_name = match names.get(chat_id).filter(|n| !n.is_empty()) {
            Some(n) => n.clone(),
            None => self
                .names(&[chat_id])?
                .get(chat_id)
                .cloned()
                .unwrap_or_default(),
        };
        let mut result = Map::new();
        result.insert("chat_id".into(), chat_id.into());
        result.insert("chat_name".into(), chat_name.into());
        result.insert(
            "member_count".into(),
            (!members.is_empty()).then(|| members.len() + 1).into(),
        );
        result.insert("messages".into(), out.into());
        if !missing.is_empty() {
            result.insert("missing".into(), missing.into());
        }
        Ok(Value::Object(result))
    }

    pub fn send_message(
        &self,
        chat_id: &str,
        text: &str,
        reply_to_message_id: Option<&str>,
    ) -> Result<Value> {
        if text.trim().is_empty() {
            return Err(Error::Value("text is empty".into()));
        }
        let parts = parse_mentions(text, false);
        let mut text = text.to_string();
        let mut meta = Map::new();
        if parts.iter().any(|p| !matches!(p, MentionPart::Text(_))) {
            if !matches!(chat_kind(chat_id), "group" | "room") {
                let square = if chat_kind(chat_id) == "square" {
                    " (Square chats: not supported on android)"
                } else {
                    ""
                };
                return Err(Error::Value(format!(
                    "mentions only work in groups{square}"
                )));
            }
            (text, meta) = self.talk.compose_mentions(&parts)?;
        }
        self.pacer.before_send(chat_id, &text);
        if chat_kind(chat_id) == "square" {
            return Err(Error::line(
                "Square chats are only supported on LINE for Mac, not android",
            ));
        }
        let reply = reply_to_message_id.filter(|r| !r.is_empty());
        let out = line_android::talk::Outgoing {
            metadata: meta.clone(),
            reply_to: reply.map(String::from),
            ..line_android::talk::Outgoing::text(chat_id, &text)
        };
        let res = self.talk.send_message(&out).map_err(|e| match e {
            line_android::talk::Error::Compact(c) => Error::line(c.to_string()),
            line_android::talk::Error::Unsupported(m) => Error::line(m),
            e => e.into(),
        })?;
        if truthy(res.get("id")) {
            let mut sent = json!({
                "to": chat_id, "toType": to_type(chat_id), "contentType": 0, "text": text, "contentMetadata": meta,
            });
            merge(&mut sent, &res);
            sent["from"] = self.mid().into();
            sent["createdTime"] = self.sent_time(&res);
            if let Some(r) = reply {
                sent["relatedMessageId"] = r.into();
            }
            self.remember_sent(chat_id, sent);
        }
        Ok(json!({
            "sent": true, "message_id": res.get("id").cloned().unwrap_or(Value::Null),
            "time": iso_time(res.get("createdTime")),
            "encrypted": truthy(res.pointer("/contentMetadata/e2eeVersion")),
        }))
    }

    pub fn unsend_message(&self, chat_id: &str, message_id: &str) -> Result<Value> {
        let Some(msg) = self.find_message(chat_id, message_id)? else {
            return Err(Error::Lookup(
                "message not found in the latest messages of this chat; read further back with get_messages first".into(),
            ));
        };
        if !from_is(&msg, self.mid()) {
            return Err(Error::Value("only your own messages can be unsent".into()));
        }
        if self.now_ms() > int_of(msg.get("createdTime"))? + UNSEND_LIMIT_MS {
            return Err(Error::Value(format!(
                "too late to unsend (limit {} min after sending)",
                UNSEND_LIMIT_MS / 60000
            )));
        }
        self.pacer.before_unsend();
        self.talk.unsend_message(message_id)?;
        let mut cache = lock(&self.cache);
        if let Some(m) = cache
            .index
            .get_mut(chat_id)
            .and_then(|s| s.get_mut(message_id))
        {
            m["_unsent"] = true.into();
        }
        if let Some((_, page)) = cache.recent.get_mut(chat_id) {
            page.retain(|m| id_of(m) != message_id);
        }
        Ok(json!({"unsent": true, "message_id": message_id}))
    }

    pub fn react(&self, chat_id: &str, message_id: &str, reaction: Option<&str>) -> Result<Value> {
        if square_refused(chat_id) {
            return Err(Error::Value(
                "reactions are not supported on Square chats".into(),
            ));
        }
        let r = reaction
            .map(|r| r.trim().to_lowercase())
            .filter(|r| !r.is_empty());
        if r.as_deref().is_some_and(|r| !REACTIONS.contains(&r)) {
            return Err(Error::Value(format!(
                "unsupported reaction {}; use one of {} or empty string to cancel (paid/custom emoji reactions are not supported)",
                py_repr(reaction.unwrap_or_default()),
                REACTIONS.join(", ")
            )));
        }
        if self.find_message(chat_id, message_id)?.is_none() {
            return Err(Error::Lookup(
                "message not found in this chat's local history; read the chat with get_messages first".into(),
            ));
        }
        self.talk.react_message(chat_id, message_id, r.as_deref())?;
        Ok(match r {
            None => json!({"cancelled": true, "chat_id": chat_id, "message_id": message_id}),
            Some(r) => {
                json!({"reacted": true, "chat_id": chat_id, "message_id": message_id, "reaction": r})
            }
        })
    }

    pub fn forward_message(
        &self,
        from_chat_id: &str,
        message_id: &str,
        to_chat_id: &str,
    ) -> Result<Value> {
        if square_refused(from_chat_id) || square_refused(to_chat_id) {
            return Err(Error::Value(
                "forwarding to or from Square chats is not supported".into(),
            ));
        }
        let Some(msg) = self.find_message(from_chat_id, message_id)? else {
            return Err(Error::Lookup(
                "source message not found in this chat's local history; read the chat with get_messages first".into(),
            ));
        };
        let ct = int_of(msg.get("contentType"))?;
        if ct == 7 {
            return Err(Error::Value(
                "forwarding sticker messages is not supported on LINE for Android".into(),
            ));
        }
        if ![0, 1, 2, 14].contains(&ct) {
            return Err(Error::Value(format!(
                "forwarding content type {ct} is not supported (only text, image, video, file)"
            )));
        }
        if ct == 0 {
            let text = msg
                .get("text")
                .filter(|v| truthy(Some(v)))
                .map_or("[forward]".into(), py_str);
            self.pacer.before_send(to_chat_id, &text);
        } else {
            self.pacer.before_attach(to_chat_id);
        }
        let res = self.talk.forward_message(from_chat_id, &msg, to_chat_id)?;
        if truthy(res.get("id")) {
            self.remember_local(to_chat_id, &res, ct);
        }
        let mut out = json!({
            "forwarded": true, "from_chat_id": from_chat_id, "source_message_id": message_id,
            "to_chat_id": to_chat_id, "message_id": res.get("id").cloned().unwrap_or(Value::Null),
            "time": iso_time(res.get("createdTime")),
            "content_type": match ct { 0 => "text", 1 => "image", 2 => "video", _ => "file" },
        });
        if let Some(flow) = res
            .get("flow")
            .and_then(Value::as_i64)
            .filter(|f| matches!(f, 1 | 2))
        {
            out["encrypted_media"] = (flow == 2).into();
        }
        for key in ["name", "notes"] {
            if let Some(v) = res.get(key).filter(|v| truthy(Some(v))) {
                out[key] = v.clone();
            }
        }
        Ok(out)
    }

    pub(super) fn remember_local(&self, chat: &str, res: &Value, content_type: i64) {
        let mut local = res.get("local_message").filter(|v| truthy(Some(v))).cloned().unwrap_or_else(|| {
            json!({
                "from": self.mid(), "to": chat, "toType": to_type(chat),
                "contentType": res.get("content_type").cloned().unwrap_or(content_type.into()),
                "contentMetadata": res.get("contentMetadata").filter(|v| truthy(Some(v))).cloned().unwrap_or(json!({})),
            })
        });
        local["id"] = res["id"].clone();
        local["createdTime"] = self.sent_time(res);
        self.remember_sent(chat, local);
    }
}

pub(super) fn merge(target: &mut Value, extra: &Value) {
    if let (Some(t), Some(e)) = (target.as_object_mut(), extra.as_object()) {
        for (k, v) in e {
            t.insert(k.clone(), v.clone());
        }
    }
}
