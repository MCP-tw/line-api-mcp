use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::io::Read;

use flate2::read::GzDecoder;
use line_core::error::LineError;
use serde_json::{json, Map, Value};

use super::send::is_square;
use super::value::{
    field, first_truthy, int, is_struct, object, py_int, py_str, s, str_or_empty, text, truthy,
};
use super::{lock, Error, Result, Talk};
use crate::compact::sticon_sequence;
use crate::config::{CHANNEL_PATH, NOTE_CHANNEL_ID, NOTE_PREFIX};
use crate::session;
use crate::transport::NativeError;
use crate::transport::READ_TIMEOUT;

const USER_KEYS: [&str; 4] = ["writerMid", "actorId", "userMid", "mid"];
const NAME_KEYS: [&str; 2] = ["nickname", "displayName"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RecallInfo {
    pub start: i64,
    pub end: i64,
    pub mid: String,
}

fn urlencode(pairs: &[(&str, &str)]) -> String {
    let quote = |v: &str| {
        v.bytes()
            .map(|b| match b {
                b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                    (b as char).to_string()
                }
                b' ' => "+".into(),
                _ => format!("%{b:02X}"),
            })
            .collect::<String>()
    };
    pairs
        .iter()
        .map(|(k, v)| format!("{}={}", quote(k), quote(v)))
        .collect::<Vec<_>>()
        .join("&")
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
    pub fn issue_channel_token(&self, channel_id: &str) -> Result<Map<String, Value>> {
        let res =
            self.session
                .call_path(CHANNEL_PATH, "issueChannelToken", &[(1, s(channel_id))])?;
        let Some(res) = res.filter(|r| is_struct(Some(r))) else {
            return Ok(Map::new());
        };
        let res = Some(&res);
        let str_of = |id| text(field(res, id)).unwrap_or_default();
        let mut out = Map::new();
        out.insert("token".into(), str_of(1).into());
        out.insert("obs_token".into(), str_of(2).into());
        out.insert("expiration".into(), int(field(res, 3)).unwrap_or(0).into());
        out.insert("refresh_token".into(), str_of(4).into());
        out.insert("channel_access_token".into(), str_of(5).into());
        Ok(out)
    }

    pub fn get_channel_info(&self, channel_id: &str) -> Result<()> {
        let locale = self.session.rpc().config().locale.clone();
        self.session.call_path(
            CHANNEL_PATH,
            "getChannelInfo",
            &[(2, s(channel_id)), (3, s(locale))],
        )?;
        Ok(())
    }

    fn note_channel_token(&self, channel_id: &str) -> Result<String> {
        let now = self.now_ms();
        let stored = self.local().section("channelTokens")?;
        if let Some(hit) = stored.get(channel_id).and_then(Value::as_object) {
            let token = hit.get("channel_access_token").filter(|t| truthy(t));
            if let Some(token) = token.filter(|_| py_int(hit.get("expiration")) >= now) {
                return Ok(py_str(token));
            }
        }
        let token = self.issue_channel_token(channel_id)?;
        if !stored.contains_key(channel_id) {
            match self.get_channel_info(channel_id) {
                Err(Error::Session(e)) if e.is_request_failure() => {}
                other => other?,
            }
        }
        let access = token
            .get("channel_access_token")
            .map(py_str)
            .unwrap_or_default();
        if !access.is_empty() {
            self.local()
                .put("channelTokens", channel_id, Some(&Value::Object(token)))?;
        }
        Ok(access)
    }

    fn note_request(
        &self,
        op: &str,
        path_and_query: &str,
        body: Option<&Value>,
    ) -> Result<Map<String, Value>> {
        let channel_token = self.note_channel_token(NOTE_CHANNEL_ID)?;
        let config = self.session.rpc().config();
        let url = format!(
            "{}{NOTE_PREFIX}{path_and_query}",
            config.host.trim_end_matches('/')
        );
        let (mid, agent, region) = (
            self.mid().to_string(),
            config.note_user_agent(None),
            self.region_code()?,
        );
        let (access, app, lal) = (
            self.session.access_token(),
            config.app_name(),
            config.lal(None),
        );
        let mut headers: Vec<(&str, &str)> = vec![
            ("x-line-mid", &mid),
            ("user-agent", &agent),
            ("x-line-channeltoken", &channel_token),
            ("x-lsr", &region),
            ("content-type", "application/json; charset=UTF-8"),
            ("accept-encoding", "gzip"),
            ("x-line-bdbtemplateversion", "v1"),
            ("x-line-access", &access),
            ("x-line-application", &app),
            ("x-lal", &lal),
            ("x-lpv", "1"),
        ];
        let resp = match body {
            None => self.session.rpc().get(&url, &headers),
            Some(body) => {
                let raw = serde_json::to_vec(body).map_err(|e| Error::Invalid(e.to_string()))?;
                let length = raw.len().to_string();
                headers.push(("content-length", &length));
                self.session
                    .rpc()
                    .post_exact(&url, &raw, &headers, READ_TIMEOUT)
            }
        }
        .map_err(session::Error::from)?;
        let status = i64::from(resp.status);
        if !(200..300).contains(&status) {
            return Err(NativeError::new(
                op,
                Some(status),
                format!("note API answered HTTP {status}"),
            )
            .into());
        }
        let mut content = resp.content;
        if content.starts_with(&[0x1f, 0x8b]) {
            let mut plain = Vec::new();
            GzDecoder::new(content.as_slice())
                .read_to_end(&mut plain)
                .map_err(session::Error::from)?;
            content = plain;
        }
        let data: Value =
            serde_json::from_slice(&content).map_err(|e| Error::Invalid(e.to_string()))?;
        let code = data.get("code").map_or(-1, |c| py_int(Some(c)));
        if code != 0 {
            let message = data
                .get("message")
                .filter(|m| truthy(m))
                .map_or_else(|| format!("note API error {code}"), py_str);
            return Err(NativeError::new(op, Some(code), message).into());
        }
        Ok(data
            .get("result")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default())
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
