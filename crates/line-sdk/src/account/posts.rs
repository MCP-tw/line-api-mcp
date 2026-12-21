use serde_json::{json, Map, Value};

use super::Account;
use crate::{Error, Result};

fn required(value: &str, name: &str) -> Result<String> {
    let value = value.trim();
    if value.is_empty() {
        return Err(Error::Value(format!("{name} is empty")));
    }
    Ok(value.to_string())
}

impl Account {
    fn home(&self, chat_id: Option<&str>) -> String {
        chat_id
            .map(str::trim)
            .filter(|c| !c.is_empty())
            .unwrap_or(self.mid())
            .to_string()
    }

    fn post_reply(home: &str, extra: Value, result: Map<String, Value>) -> Value {
        let mut out = json!({"home_id": home});
        if let (Some(out), Some(extra)) = (out.as_object_mut(), extra.as_object()) {
            out.extend(extra.clone());
            out.insert("result".into(), Value::Object(result));
        }
        out
    }

    pub fn create_post(&self, chat_id: &str, text: &str) -> Result<Value> {
        let home = required(chat_id, "chat_id")?;
        let text = required(text, "text")?;
        self.pacer.before_send(&home, &text);
        let res = self.talk.create_post(&home, &text)?;
        Ok(Self::post_reply(&home, json!({"created": true}), res))
    }

    pub fn update_post(&self, chat_id: Option<&str>, post_id: &str, text: &str) -> Result<Value> {
        let home = self.home(chat_id);
        let pid = required(post_id, "post_id")?;
        let text = required(text, "text")?;
        self.pacer.before_send(&home, &text);
        let res = self.talk.update_post(&home, &pid, &text)?;
        Ok(Self::post_reply(
            &home,
            json!({"updated": true, "post_id": pid}),
            res,
        ))
    }

    pub fn delete_post(&self, chat_id: Option<&str>, post_id: &str) -> Result<Value> {
        let home = self.home(chat_id);
        let pid = required(post_id, "post_id")?;
        let res = self.talk.delete_post(&home, &pid)?;
        Ok(Self::post_reply(
            &home,
            json!({"deleted": true, "post_id": pid}),
            res,
        ))
    }

    pub fn like_post(&self, chat_id: Option<&str>, post_id: &str, like: &str) -> Result<Value> {
        let home = self.home(chat_id);
        let pid = required(post_id, "post_id")?;
        let like = like.trim().to_lowercase();
        let res = self.talk.like_post(&home, &pid, &like)?;
        Ok(Self::post_reply(
            &home,
            json!({"liked": true, "post_id": pid, "like": like}),
            res,
        ))
    }

    pub fn share_post(
        &self,
        chat_id: Option<&str>,
        post_id: &str,
        to_chat_id: &str,
    ) -> Result<Value> {
        let home = self.home(chat_id);
        let pid = required(post_id, "post_id")?;
        let to = required(to_chat_id, "to_chat_id")?;
        self.pacer.before_send(&to, &pid);
        let res = self.talk.share_post(&home, &pid, &to)?;
        Ok(Self::post_reply(
            &home,
            json!({"shared": true, "post_id": pid, "to_chat_id": to}),
            res,
        ))
    }
}
