use std::collections::HashSet;

use line_android::talk::{MentionPart, RecallInfo};
use serde_json::{json, Map, Value};

use super::Account;
use crate::format::{
    chat_kind, first_truthy, is_group, is_square, iso_time, parse_mentions, py_int, py_str, truthy,
    Names,
};
use crate::{Error, Result};

fn group_chat(chat_id: &str, feature: &str, only: &str) -> Result<()> {
    if chat_kind(chat_id) == "square" || is_square(chat_id) {
        return Err(Error::Value(format!(
            "{feature} are not supported on Square chats"
        )));
    }
    if !is_group(chat_id) {
        return Err(Error::Value(format!("only group chats (C...) have {only}")));
    }
    Ok(())
}

fn post_id(post_id: &str) -> Result<String> {
    let pid = post_id.trim().to_string();
    if pid.is_empty() {
        return Err(Error::Value("post_id is empty".into()));
    }
    Ok(pid)
}

fn text(v: Option<&Value>) -> Value {
    v.filter(|v| truthy(Some(v)))
        .cloned()
        .unwrap_or_else(|| json!(""))
}

fn count(v: Option<&Value>) -> i64 {
    if truthy(v) {
        v.and_then(py_int).unwrap_or(0)
    } else {
        0
    }
}

fn utf16_len(s: &str) -> i64 {
    s.encode_utf16().count() as i64
}

impl Account {
    fn person(&self, names: &Names, given: Option<&Value>, mid: &str) -> Value {
        if let Some(v) = given.filter(|v| truthy(Some(v))) {
            return v.clone();
        }
        if let Some(n) = names.get(mid).filter(|n| !n.is_empty()) {
            return json!(n);
        }
        if mid == self.mid() {
            self.display_name()
        } else {
            json!("")
        }
    }

    pub fn get_announcements(&self, chat_id: &str) -> Result<Value> {
        group_chat(chat_id, "announcements", "announcements")?;
        let rows = self.talk.get_announcements(chat_id)?;
        let creators: Vec<&str> = rows
            .iter()
            .map(|r| r.creator_mid.as_str())
            .filter(|m| !m.is_empty())
            .collect();
        let names = self.names(&creators)?;
        let out: Vec<Value> = rows
            .iter()
            .enumerate()
            .map(|(i, r)| {
                let mut item = Map::new();
                item.insert("order".into(), (i + 1).into());
                item.insert("seq".into(), r.seq.into());
                item.insert("type".into(), r.kind.clone().into());
                item.insert("text".into(), r.text.clone().into());
                item.insert("creator_mid".into(), r.creator_mid.clone().into());
                item.insert(
                    "creator_name".into(),
                    self.person(&names, None, &r.creator_mid),
                );
                item.insert(
                    "created_time".into(),
                    iso_time(Some(&r.created_time.into())).into(),
                );
                if let Some(link) = r.link.as_ref().filter(|l| !l.is_empty()) {
                    item.insert("link".into(), link.clone().into());
                }
                Value::Object(item)
            })
            .collect();
        Ok(json!({"chat_id": chat_id, "announcements": out}))
    }

    pub fn get_notes(&self, chat_id: &str, limit: i64) -> Result<Value> {
        group_chat(chat_id, "group notes", "group notes")?;
        let res = self.talk.get_notes(chat_id, limit)?;
        let rows = res["posts"].as_array().cloned().unwrap_or_default();
        let authors: Vec<String> = rows
            .iter()
            .filter_map(|r| r.get("author_mid").filter(|v| truthy(Some(v))))
            .map(py_str)
            .collect();
        let names = self.names(&authors)?;
        let posts: Vec<Value> = rows
            .iter()
            .map(|r| {
                let amid = r.get("author_mid").filter(|v| truthy(Some(v))).map(py_str).unwrap_or_default();
                json!({
                    "post_id": text(r.get("post_id")), "author_mid": amid,
                    "author_name": self.person(&names, r.get("author_name"), &amid),
                    "text": text(r.get("text")),
                    "created_time": iso_time(r.get("created_time")), "updated_time": iso_time(r.get("updated_time")),
                    "like_count": count(r.get("like_count")), "comment_count": count(r.get("comment_count")),
                    "has_media": truthy(r.get("has_media")),
                })
            })
            .collect();
        Ok(json!({"chat_id": chat_id, "posts": posts, "has_next": truthy(res.get("has_next"))}))
    }

    pub fn get_note_comments(&self, chat_id: &str, post_id_arg: &str, limit: i64) -> Result<Value> {
        group_chat(chat_id, "group notes", "group notes")?;
        let pid = post_id(post_id_arg)?;
        let res = self.talk.get_note_comments(chat_id, &pid, limit)?;
        let rows = res["comments"].as_array().cloned().unwrap_or_default();
        let mid_of = |v: Option<&Value>| v.filter(|v| truthy(Some(v))).map(py_str);
        let mut mids: Vec<String> = rows
            .iter()
            .filter_map(|r| mid_of(r.get("author_mid")))
            .collect();
        for r in &rows {
            for m in r["mentions"].as_array().into_iter().flatten() {
                mids.extend(mid_of(m.get("mid")));
            }
        }
        let names = self.names(&mids)?;
        let comments: Vec<Value> = rows
            .iter()
            .map(|r| {
                let amid = mid_of(r.get("author_mid")).unwrap_or_default();
                let mut item = Map::new();
                item.insert("comment_id".into(), text(r.get("comment_id")));
                item.insert("author_mid".into(), amid.clone().into());
                item.insert(
                    "author_name".into(),
                    self.person(&names, r.get("author_name"), &amid),
                );
                item.insert("text".into(), text(r.get("text")));
                item.insert(
                    "created_time".into(),
                    iso_time(r.get("created_time")).into(),
                );
                item.insert("like_count".into(), count(r.get("like_count")).into());
                let mentions: Vec<Value> = r["mentions"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .map(|m| {
                        let mmid = mid_of(m.get("mid")).unwrap_or_default();
                        json!({
                            "mid": mmid, "name": self.person(&names, m.get("display_text"), &mmid),
                            "start": m.get("start").cloned().unwrap_or(Value::Null),
                            "end": m.get("end").cloned().unwrap_or(Value::Null),
                        })
                    })
                    .collect();
                if !mentions.is_empty() {
                    item.insert("mentions".into(), mentions.into());
                }
                Value::Object(item)
            })
            .collect();
        let total = match res.get("comment_count").filter(|v| truthy(Some(v))) {
            Some(v) => py_int(v).unwrap_or(0),
            None => comments.len() as i64,
        };
        Ok(json!({
            "chat_id": chat_id, "post_id": pid, "comments": comments, "comment_count": total,
            "has_next": truthy(res.get("has_next")),
        }))
    }

    pub fn comment_note(&self, chat_id: &str, post_id_arg: &str, comment: &str) -> Result<Value> {
        group_chat(chat_id, "group notes", "group notes")?;
        let pid = post_id(post_id_arg)?;
        if comment.trim().is_empty() {
            return Err(Error::Value("text is empty".into()));
        }
        let parts = parse_mentions(comment, false);
        let mut recall = Vec::new();
        let final_text = if parts.iter().any(|p| !matches!(p, MentionPart::Text(_))) {
            if parts.iter().any(|p| matches!(p, MentionPart::All)) {
                return Err(Error::Value(
                    "@all mentions are not supported in note comments; tag specific group members with {@mid}".into(),
                ));
            }
            let tagged: Vec<&str> = parts
                .iter()
                .filter_map(|p| {
                    if let MentionPart::Mention(m) = p {
                        Some(m.as_str())
                    } else {
                        None
                    }
                })
                .collect();
            let Some(group) = self.talk.groups(&[chat_id])?.remove(chat_id) else {
                return Err(Error::Lookup(format!(
                    "group {chat_id} is not in local storage; cannot verify tagged members"
                )));
            };
            let mut members: HashSet<String> = Self::member_mids(&group).into_iter().collect();
            members.insert(self.mid().to_string());
            let bad: Vec<&str> = tagged
                .iter()
                .copied()
                .filter(|m| !members.contains(*m))
                .collect();
            if !bad.is_empty() {
                return Err(Error::Value(format!(
                    "only group members can be tagged in note comments: {} not in {chat_id}",
                    bad.join(", ")
                )));
            }
            let contacts = self.talk.contacts(&tagged)?;
            let me_name = self
                .profile()
                .get("displayName")
                .filter(|v| truthy(Some(v)))
                .map(py_str)
                .unwrap_or_default();
            let mut buf = String::new();
            let mut pos = 0;
            for p in &parts {
                match p {
                    MentionPart::Text(t) => {
                        buf.push_str(t);
                        pos += utf16_len(t);
                    }
                    MentionPart::Mention(mid) => {
                        let name = if mid == self.mid() {
                            if me_name.is_empty() {
                                "Unknown".to_string()
                            } else {
                                me_name.clone()
                            }
                        } else {
                            contacts
                                .get(mid)
                                .and_then(|c| {
                                    first_truthy(c, &["displayName", "displayNameOverridden"])
                                })
                                .map_or("Unknown".into(), py_str)
                        };
                        let tag = format!("@{name}");
                        let len = utf16_len(&tag);
                        recall.push(RecallInfo {
                            start: pos,
                            end: pos + len,
                            mid: mid.clone(),
                        });
                        buf.push_str(&tag);
                        buf.push(' ');
                        pos += len + 1;
                    }
                    MentionPart::All => {}
                }
            }
            buf
        } else {
            comment.to_string()
        };
        self.pacer.before_send(chat_id, &final_text);
        let res = self
            .talk
            .comment_note(chat_id, &pid, &final_text, &recall)?;
        let mut out = json!({
            "commented": true, "chat_id": chat_id, "post_id": pid,
            "comment_id": text(res.get("comment_id")),
            "text": res.get("text").filter(|v| truthy(Some(v))).cloned().unwrap_or_else(|| json!(final_text)),
            "created_time": iso_time(res.get("created_time")),
        });
        if !recall.is_empty() {
            out["tagged_mids"] = recall
                .iter()
                .map(|r| r.mid.clone())
                .collect::<Vec<_>>()
                .into();
        }
        Ok(out)
    }
}
