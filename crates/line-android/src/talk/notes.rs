use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};

use line_core::error::LineError;
use serde_json::{json, Map, Value};

use super::legy::{urlencode, Method};
use super::send::is_square;
use super::value::{first_truthy, object, py_int, str_or_empty, truthy};
use super::{lock, Result, Talk};
use crate::compact::sticon_sequence;
use crate::config::LegyService;
use crate::transport::NativeError;

const USER_KEYS: [&str; 4] = ["writerMid", "actorId", "userMid", "mid"];
const NAME_KEYS: [&str; 2] = ["nickname", "displayName"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RecallInfo {
    pub start: i64,
    pub end: i64,
    pub mid: String,
}

fn line_emoji(text: &str) -> bool {
    let single = |c: char| matches!(c as u32, 0xFE000..=0xFE004 | 0xFE006 | 0xFE007 | 0xFE02A | 0xFE4F2 | 0x100000..=0x1000FF);
    text.chars().any(single) || sticon_sequence(text, |c| c == '\n')
}

fn user_mid(info: &Map<String, Value>) -> String {
    str_or_empty(first_truthy(USER_KEYS.iter().map(|k| info.get(*k))))
}

fn user_name(info: &Map<String, Value>) -> String {
    str_or_empty(first_truthy(NAME_KEYS.iter().map(|k| info.get(*k))))
}

fn int_or(v: &Map<String, Value>, key: &str, default: i64) -> i64 {
    if v.contains_key(key) {
        py_int(v.get(key))
    } else {
        default
    }
}

fn parse_comment(raw: &Map<String, Value>) -> Value {
    let info = object(raw.get("userInfo"));
    let mentions: Vec<Value> = raw
        .get("recallInfos")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .map(|ri| {
            let user = object(ri.get("user"));
            let mid = first_truthy(
                std::iter::once(ri.get("mid")).chain(USER_KEYS.iter().map(|k| user.get(*k))),
            );
            let name = first_truthy(
                std::iter::once(ri.get("displayText"))
                    .chain(NAME_KEYS.iter().map(|k| user.get(*k))),
            );
            json!({
                "start": int_or(ri, "start", -1),
                "end": int_or(ri, "end", -1),
                "mid": str_or_empty(mid),
                "display_text": str_or_empty(name),
            })
        })
        .collect();
    json!({
        "comment_id": str_or_empty(raw.get("commentId")),
        "post_id": str_or_empty(raw.get("postId")),
        "author_mid": user_mid(info),
        "author_name": user_name(info),
        "text": str_or_empty(raw.get("commentText")),
        "created_time": py_int(raw.get("createdTime")),
        "like_count": py_int(raw.get("likeCount")),
        "mentions": mentions,
    })
}

fn chat_has_notes(chat: &str) -> Result<()> {
    if is_square(chat) {
        return Err(LineError::new("Square chats are not supported for group notes").into());
    }
    if !chat.starts_with(['c', 'C']) {
        return Err(LineError::new("only group chats (C...) have group notes").into());
    }
    Ok(())
}

impl Talk {
    fn note_request(
        &self,
        op: &str,
        path_and_query: &str,
        body: Option<&Value>,
    ) -> Result<Map<String, Value>> {
        let method = match body {
            None => Method::Get,
            Some(body) => Method::Post(Some(body)),
        };
        self.legy_api(op, LegyService::Note, path_and_query, method, &[])
    }

    pub fn remember_note_actor(&self, chat: &str, post_id: &str, actor: &str) {
        if !post_id.is_empty() && !actor.is_empty() {
            lock(&self.note_actors).insert((chat.into(), post_id.into()), actor.into());
        }
    }

    pub fn get_group_notes(&self, chat: &str, limit: i64) -> Result<Value> {
        let limit = limit.clamp(1, 50);
        let limit_text = limit.to_string();
        let query = urlencode(&[
            ("homeId", chat),
            ("postLimit", &limit_text),
            ("likeLimit", "0"),
            ("commentLimit", "0"),
            ("sourceType", "GROUPHOME"),
        ]);
        let result = self.note_request(
            "getGroupNotes",
            &format!("/api/v57/post/list.json?{query}"),
            None,
        )?;
        let mut posts = Vec::new();
        for feed in result
            .get("feeds")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let Some(post) = feed.get("post").and_then(Value::as_object) else {
                continue;
            };
            let info = object(post.get("userInfo"));
            let pinfo = object(post.get("postInfo"));
            let contents = object(post.get("contents"));
            let author = user_mid(info);
            let post_id = str_or_empty(pinfo.get("postId"));
            self.remember_note_actor(chat, &post_id, &author);
            posts.push(json!({
                "post_id": post_id,
                "author_mid": author,
                "author_name": user_name(info),
                "text": str_or_empty(contents.get("text")),
                "created_time": py_int(pinfo.get("createdTime")),
                "updated_time": py_int(pinfo.get("updatedTime")),
                "like_count": py_int(pinfo.get("likeCount")),
                "comment_count": py_int(pinfo.get("commentCount")),
                "has_media": contents.get("media").is_some_and(truthy),
            }));
        }
        let has_next =
            result.get("nextScrollId").is_some_and(truthy) || posts.len() as i64 >= limit;
        Ok(json!({"posts": posts, "has_next": has_next}))
    }

    pub fn get_group_note_post(&self, chat: &str, post_id: &str) -> Result<Value> {
        let query = urlencode(&[
            ("homeId", chat),
            ("postId", post_id),
            ("sourceType", "GROUPHOME"),
        ]);
        let result = self.note_request(
            "getGroupNotePost",
            &format!("/api/v57/post/get.json?{query}"),
            None,
        )?;
        let post = object(object(result.get("feed")).get("post"));
        let author = user_mid(object(post.get("userInfo")));
        if !author.is_empty() {
            self.remember_note_actor(chat, post_id, &author);
        }
        Ok(json!({"post": post, "author_mid": author}))
    }

    fn note_actor_id(&self, chat: &str, post_id: &str) -> Result<String> {
        if let Some(hit) = lock(&self.note_actors).get(&(chat.to_string(), post_id.to_string())) {
            return Ok(hit.clone());
        }
        let got = self.get_group_note_post(chat, post_id)?;
        match got["author_mid"].as_str().filter(|a| !a.is_empty()) {
            Some(author) => Ok(author.to_string()),
            None => Err(NativeError::new(
                "getGroupNotePost",
                Some(-1),
                format!("could not determine author (actorId) for post {post_id}"),
            )
            .into()),
        }
    }

    pub fn get_group_note_comments(&self, chat: &str, post_id: &str, limit: i64) -> Result<Value> {
        let limit = limit.clamp(1, 100);
        let actor = self.note_actor_id(chat, post_id)?;
        let query = urlencode(&[
            ("homeId", chat),
            ("contentId", post_id),
            ("actorId", &actor),
        ]);
        let result = self.note_request(
            "getGroupNoteComments",
            &format!("/api/v57/comment/getList.json?{query}"),
            None,
        )?;
        let comments: Vec<Value> = result
            .get("commentList")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_object)
            .map(parse_comment)
            .collect();
        let has_next = result.get("existNext").is_some_and(truthy) || comments.len() as i64 > limit;
        let count = match result.get("commentCount").filter(|c| truthy(c)) {
            Some(c) => py_int(Some(c)),
            None => comments.len() as i64,
        };
        let shown: Vec<Value> = comments.into_iter().take(limit as usize).collect();
        Ok(json!({"comments": shown, "comment_count": count, "has_next": has_next}))
    }

    pub fn comment_group_note(
        &self,
        chat: &str,
        post_id: &str,
        text: &str,
        recall: &[RecallInfo],
    ) -> Result<Value> {
        let actor = self.note_actor_id(chat, post_id)?;
        let mut hasher = DefaultHasher::new();
        (chat, post_id, text).hash(&mut hasher);
        let ruid = format!("{}_{}", self.now_ms(), hasher.finish() & 0x7fff_ffff);
        let query = urlencode(&[
            ("homeId", chat),
            ("sourceType", "GROUPHOME"),
            ("ruid", &ruid),
        ]);
        let mut body = json!({
            "contentId": post_id,
            "actorId": actor,
            "contentsList": [{"categoryId": if line_emoji(text) { "emoji" } else { "text" }}],
            "commentText": text,
        });
        if !recall.is_empty() {
            let infos: Vec<Value> = recall
                .iter()
                .rev()
                .map(|r| json!({"start": r.start, "end": r.end, "user": {"actorId": r.mid}}))
                .collect();
            body["recallInfos"] = infos.into();
        }
        let result = self.note_request(
            "commentGroupNote",
            &format!("/api/v57/comment/create.json?{query}"),
            Some(&body),
        )?;
        Ok(parse_comment(&result))
    }

    pub fn get_notes(&self, chat: &str, limit: i64) -> Result<Value> {
        chat_has_notes(chat)?;
        self.get_group_notes(chat, limit)
    }

    pub fn get_note_comments(&self, chat: &str, post_id: &str, limit: i64) -> Result<Value> {
        chat_has_notes(chat)?;
        self.get_group_note_comments(chat, post_id, limit)
    }

    pub fn comment_note(
        &self,
        chat: &str,
        post_id: &str,
        text: &str,
        recall: &[RecallInfo],
    ) -> Result<Value> {
        chat_has_notes(chat)?;
        self.comment_group_note(chat, post_id, text, recall)
    }
}
