use std::path::{Path, PathBuf};

use line_android::media::{MediaError, DOWNLOAD_MAX_BYTES};
use serde_json::{json, Map, Value};

use super::Account;
use crate::format::{
    content_type_name, ext_by_mime, iso_time, safe_name, sniff_ext, truthy, IMAGE_EXTS,
    MEDIA_TYPES, TEXT_EXTS,
};
use crate::{Error, Result};

const MAX_SEND_BYTES: u64 = 1024 * 1024 * 1024;
const TEXT_MAX: usize = 200_000;
const QUALITIES: [&str; 2] = ["original", "standard"];

#[derive(Debug, Clone, PartialEq)]
pub struct Blob {
    pub info: Map<String, Value>,
    pub data: Vec<u8>,
}

pub(super) fn expand(path: &str) -> PathBuf {
    match path.strip_prefix("~") {
        Some(rest) if rest.is_empty() || rest.starts_with(['/', '\\']) => dirs_home().map_or_else(
            || PathBuf::from(path),
            |h| h.join(rest.trim_start_matches(['/', '\\'])),
        ),
        _ => PathBuf::from(path),
    }
}

fn dirs_home() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
}

pub(super) fn read_file(path: &Path, suffix: bool) -> Result<Vec<u8>> {
    let label = |m: &str| {
        if suffix {
            format!("{m}: {}", path.display())
        } else {
            m.to_string()
        }
    };
    if !path.is_file() {
        return Err(Error::FileNotFound(format!(
            "file not found: {}",
            path.display()
        )));
    }
    let size = path.metadata()?.len();
    if size == 0 {
        return Err(Error::Value(label("file is empty")));
    }
    if size > MAX_SEND_BYTES {
        return Err(Error::Value(label("file is larger than 1 GB")));
    }
    Ok(std::fs::read(path)?)
}

fn check_quality(quality: &str) -> Result<()> {
    if QUALITIES.contains(&quality) {
        Ok(())
    } else {
        Err(Error::Value(
            "quality must be \"original\" or \"standard\"".into(),
        ))
    }
}

pub(super) fn split_name(name: &str) -> (String, String) {
    let file = Path::new(name)
        .file_name()
        .map(|f| f.to_string_lossy().into_owned())
        .unwrap_or_default();
    match file.rfind('.') {
        Some(i) if i > 0 && i + 1 < file.len() => (file[..i].to_string(), file[i..].to_string()),
        _ => (file, String::new()),
    }
}

impl Account {
    pub(super) fn download_dir(&self) -> PathBuf {
        if let Some(d) = &self.download_dir {
            return d.clone();
        }
        match std::env::var("LINE_DOWNLOAD_DIR")
            .ok()
            .filter(|d| !d.is_empty())
        {
            Some(d) => expand(&d),
            None => dirs_home()
                .unwrap_or_default()
                .join("Downloads")
                .join("LINE"),
        }
    }

    pub fn get_media(
        &self,
        chat_id: &str,
        message_id: &str,
        original: bool,
        save: bool,
    ) -> Result<Blob> {
        let peek = self
            .indexed(chat_id, message_id)
            .and_then(|m| m.get("contentType").and_then(Value::as_i64));
        if !original && matches!(peek, Some(1 | 2)) {
            self.pacer.before_thumbnail();
        } else {
            self.pacer.before_action();
        }
        let Some(msg) = self.find_message(chat_id, message_id)? else {
            return Err(Error::Lookup(
                "message not found in the latest messages; read it first with get_messages / search_messages".into(),
            ));
        };
        let ct_value = msg.get("contentType").cloned().unwrap_or(Value::Null);
        let ct = ct_value.as_i64().filter(|c| MEDIA_TYPES.contains(c));
        let kind = content_type_name(&ct_value);
        let Some(ct) = ct else {
            return Err(Error::Value(format!("message is not media (type {kind})")));
        };
        let meta = msg
            .get("contentMetadata")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        let preview = matches!(ct, 1 | 2) && !original;
        let mut info = Map::new();
        info.insert("message_id".into(), message_id.into());
        info.insert("type".into(), kind.clone().into());
        info.insert("preview".into(), preview.into());
        info.insert("encrypted".into(), truthy(meta.get("ENC_KM")).into());
        info.insert(
            "size".into(),
            meta.get("FILE_SIZE").cloned().unwrap_or(Value::Null),
        );
        let name = meta
            .get("FILE_NAME")
            .filter(|v| truthy(Some(v)))
            .and_then(Value::as_str)
            .map(String::from);
        let res = self
            .media
            .download(&msg, preview, DOWNLOAD_MAX_BYTES)
            .map_err(|e| match e {
                MediaError::Unsupported(m) if preview => Error::NotImplemented(format!(
                    "{m} Use original=True to download the full file."
                )),
                MediaError::Unsupported(m) => {
                    Error::NotImplemented(format!("cannot download this {kind} on android: {m}"))
                }
                e => e.into(),
            })?;
        let data = res.data;
        info.insert("bytes".into(), data.len().into());
        let (stem, mut ext) = name.as_deref().map(split_name).unwrap_or_default();
        ext = ext.to_lowercase();
        if ext.is_empty() {
            let mime = res
                .mime
                .as_deref()
                .unwrap_or_default()
                .split(';')
                .next()
                .unwrap_or_default()
                .to_string();
            ext = sniff_ext(&data)
                .or_else(|| ext_by_mime(&mime))
                .unwrap_or(match ct {
                    1 => ".jpg",
                    2 => ".mp4",
                    3 => ".m4a",
                    _ => "",
                })
                .to_string();
            if ct == 3 && ext == ".mp4" {
                ext = ".m4a".into();
            }
        }
        let filename = format!(
            "{}{ext}",
            safe_name(if name.is_some() { &stem } else { message_id })
        );
        if let Some(n) = &name {
            info.insert("file_name".into(), n.clone().into());
        }
        if (ct != 1 && !preview) || save {
            let chat_name = self
                .names(&[chat_id])?
                .get(chat_id)
                .filter(|n| !n.is_empty())
                .cloned();
            let folder = self
                .download_dir()
                .join(safe_name(&chat_name.unwrap_or_else(|| chat_id.to_string())));
            std::fs::create_dir_all(&folder)?;
            let mut target = folder.join(&filename);
            if preview {
                let (stem, suffix) = split_name(&filename);
                target = folder.join(format!("{stem}_preview{suffix}"));
            }
            std::fs::write(&target, &data)?;
            info.insert("saved_to".into(), target.display().to_string().into());
        }
        let inline = ct == 1 || (ct == 2 && preview) || IMAGE_EXTS.contains(&ext.as_str());
        if !inline && TEXT_EXTS.contains(&ext.as_str()) && data.len() <= TEXT_MAX {
            info.insert(
                "text".into(),
                String::from_utf8_lossy(&data).into_owned().into(),
            );
        }
        info.insert("inline_image".into(), inline.into());
        Ok(Blob { info, data })
    }

    pub fn send_media(
        &self,
        chat_id: &str,
        file_path: &str,
        quality: &str,
        as_file: bool,
    ) -> Result<Value> {
        let path = expand(file_path);
        let data = read_file(&path, false)?;
        check_quality(quality)?;
        self.pacer.before_attach(chat_id);
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let sent = self.media.send(
            &*self.talk,
            chat_id,
            &data,
            &name,
            quality == "original",
            as_file,
        )?;
        let res = serde_json::to_value(&sent).expect("sent media serializes");
        if sent.id.is_some() {
            self.remember_local(chat_id, &res, i64::from(sent.content_type));
        }
        Ok(json!({
            "sent": true, "message_id": sent.id, "time": iso_time(res.get("createdTime")),
            "sent_as": match sent.content_type { 1 => "image", 2 => "video", 3 => "voice", _ => "file" },
            "name": sent.name, "encrypted_media": sent.flow == 2, "notes": sent.notes,
        }))
    }

    pub fn send_images(
        &self,
        chat_id: &str,
        file_paths: &[String],
        quality: &str,
    ) -> Result<Value> {
        check_quality(quality)?;
        let datas = file_paths
            .iter()
            .map(|p| read_file(&expand(p), true))
            .collect::<Result<Vec<_>>>()?;
        self.pacer.before_attach(chat_id);
        let results =
            self.media
                .send_images(&*self.talk, chat_id, &datas, quality == "original")?;
        for sent in results.iter().filter(|s| s.id.is_some()) {
            let mut res = serde_json::to_value(sent).expect("sent media serializes");
            res.as_object_mut().map(|r| r.remove("local_message"));
            res["content_type"] = 1.into();
            self.remember_local(chat_id, &res, 1);
        }
        let first = results.first();
        Ok(json!({
            "sent": true, "message_ids": results.iter().map(|r| r.id.clone()).collect::<Vec<_>>(),
            "encrypted_media": first.is_some_and(|r| r.flow == 2),
            "notes": first.map(|r| r.notes.clone()).unwrap_or_default(),
        }))
    }
}
