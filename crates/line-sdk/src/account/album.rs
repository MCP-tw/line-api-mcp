use serde_json::{json, Map, Value};

use super::media::{expand, read_file, Blob};
use super::Account;
use crate::format::{safe_name, sniff_ext};
use crate::{Error, Result};

const MAX_PHOTOS: usize = 20;

fn required(value: &str, name: &str) -> Result<String> {
    let value = value.trim();
    if value.is_empty() {
        return Err(Error::Value(format!("{name} is empty")));
    }
    Ok(value.to_string())
}

fn trimmed(value: Option<&str>) -> Option<&str> {
    value.map(str::trim).filter(|c| !c.is_empty())
}

fn reply(chat: &str, extra: Value, result: Map<String, Value>) -> Value {
    let mut out = json!({"chat_id": chat});
    if let (Some(out), Some(extra)) = (out.as_object_mut(), extra.as_object()) {
        out.extend(extra.clone());
        out.insert("result".into(), Value::Object(result));
    }
    out
}

impl Account {
    pub fn list_albums(&self, chat_id: Option<&str>, cursor: Option<&str>) -> Result<Value> {
        self.pacer.before_action();
        let mut res = self.talk.list_albums(trimmed(cursor))?;
        let chat = trimmed(chat_id);
        if let (Some(chat), Some(Value::Array(albums))) = (chat, res.get_mut("albums")) {
            albums.retain(|a| a.get("chatId").and_then(Value::as_str) == Some(chat));
        }
        let mut out = json!({"chat_id": chat});
        out["result"] = Value::Object(res);
        Ok(out)
    }

    pub fn get_album_photos(
        &self,
        chat_id: &str,
        album_id: &str,
        cursor: Option<&str>,
    ) -> Result<Value> {
        let chat = required(chat_id, "chat_id")?;
        let album = required(album_id, "album_id")?;
        self.pacer.before_action();
        let res = self
            .talk
            .list_album_photos(&chat, &album, trimmed(cursor))?;
        Ok(reply(&chat, json!({"album_id": album}), res))
    }

    pub fn create_album(&self, chat_id: &str, title: &str) -> Result<Value> {
        let chat = required(chat_id, "chat_id")?;
        let title = required(title, "title")?;
        self.pacer.before_send(&chat, &title);
        let res = self.talk.create_album(&chat, &title)?;
        Ok(reply(&chat, json!({"created": true}), res))
    }

    pub fn rename_album(&self, chat_id: &str, album_id: &str, title: &str) -> Result<Value> {
        let chat = required(chat_id, "chat_id")?;
        let album = required(album_id, "album_id")?;
        let title = required(title, "title")?;
        self.pacer.before_send(&chat, &title);
        let res = self.talk.rename_album(&chat, &album, &title)?;
        Ok(reply(
            &chat,
            json!({"renamed": true, "album_id": album}),
            res,
        ))
    }

    pub fn delete_album(&self, chat_id: &str, album_id: &str) -> Result<Value> {
        let chat = required(chat_id, "chat_id")?;
        let album = required(album_id, "album_id")?;
        self.pacer.before_action();
        let res = self.talk.delete_album(&chat, &album)?;
        Ok(reply(
            &chat,
            json!({"deleted": true, "album_id": album}),
            res,
        ))
    }

    pub fn add_album_photos(
        &self,
        chat_id: &str,
        album_id: &str,
        file_paths: &[String],
    ) -> Result<Value> {
        let chat = required(chat_id, "chat_id")?;
        let album = required(album_id, "album_id")?;
        if file_paths.is_empty() || file_paths.len() > MAX_PHOTOS {
            return Err(Error::Value(format!(
                "file_paths must list 1 to {MAX_PHOTOS} images"
            )));
        }
        let files = file_paths
            .iter()
            .map(|p| {
                let path = expand(p);
                let name = path
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default();
                read_file(&path, true).map(|d| (name, d))
            })
            .collect::<Result<Vec<_>>>()?;
        self.pacer.before_attach(&chat);
        let token = self.talk.album_token()?;
        let photos = files
            .iter()
            .map(|(name, data)| {
                self.media
                    .upload_album_photo(&chat, &album, &token, name, data)
            })
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let res = self.talk.add_album_photos(&chat, &album, &photos)?;
        let oids: Vec<&str> = photos.iter().map(|p| p.oid.as_str()).collect();
        Ok(reply(
            &chat,
            json!({"added": true, "album_id": album, "oids": oids}),
            res,
        ))
    }

    pub fn get_album_photo(
        &self,
        chat_id: &str,
        album_id: &str,
        oid: &str,
        save: bool,
    ) -> Result<Blob> {
        let chat = required(chat_id, "chat_id")?;
        let album = required(album_id, "album_id")?;
        let oid = required(oid, "oid")?;
        self.pacer.before_action();
        let data = self.talk.download_album_photo(&chat, &album, &oid, false)?;
        let mut info = Map::new();
        info.insert("album_id".into(), album.into());
        info.insert("oid".into(), oid.clone().into());
        info.insert("bytes".into(), data.len().into());
        info.insert("inline_image".into(), true.into());
        if save {
            let folder = self.download_dir().join(safe_name(&chat)).join("album");
            std::fs::create_dir_all(&folder)?;
            let target = folder.join(format!(
                "{}{}",
                safe_name(&oid),
                sniff_ext(&data).unwrap_or(".jpg")
            ));
            std::fs::write(&target, &data)?;
            info.insert("saved_to".into(), target.display().to_string().into());
        }
        Ok(Blob { info, data })
    }
}
