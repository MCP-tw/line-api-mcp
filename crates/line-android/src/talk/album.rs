use line_core::error::LineError;
use serde_json::{json, Map, Value};

use super::legy::{urlencode, Method};
use super::{Result, Talk};
use crate::config::LegyService;

const PHOTO_PAGE_SIZE: &str = "100";
const PHOTO_ORDER: &str = "createTimeDesc";
const PHOTO_INCLUDE: &str = "all";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AlbumPhoto {
    pub oid: String,
    pub sid: String,
    pub resource_type: String,
    pub width: u32,
    pub height: u32,
    pub duration_ms: u64,
}

fn segment(id: &str) -> Result<String> {
    if id.is_empty() || id == "." || id == ".." {
        return Err(LineError::new("album and object IDs must be nonempty path segments").into());
    }
    Ok(urlencode(&[("", id)])[1..].to_string())
}

fn query(pairs: &[(&str, &str)]) -> String {
    let kept: Vec<(&str, &str)> = pairs
        .iter()
        .filter(|(_, v)| !v.trim().is_empty())
        .copied()
        .collect();
    if kept.is_empty() {
        String::new()
    } else {
        format!("?{}", urlencode(&kept))
    }
}

impl Talk {
    pub fn album_token(&self) -> Result<String> {
        self.channel_token(LegyService::Album.channel_id())
    }

    fn album_api(
        &self,
        op: &str,
        chat: &str,
        path: &str,
        method: Method<'_>,
    ) -> Result<Map<String, Value>> {
        if chat.is_empty() {
            return Err(LineError::new("chat id is required for albums").into());
        }
        self.legy_api(
            op,
            LegyService::Album,
            &format!("/api/v6/{path}"),
            method,
            &[("x-line-chat-id", chat)],
        )
    }

    pub fn list_albums(&self, chat: &str, cursor: Option<&str>) -> Result<Map<String, Value>> {
        let path = format!("albums{}", query(&[("cursor", cursor.unwrap_or_default())]));
        self.album_api("getAlbums", chat, &path, Method::Get)
    }

    pub fn list_album_photos(
        &self,
        chat: &str,
        album_id: &str,
        cursor: Option<&str>,
    ) -> Result<Map<String, Value>> {
        let path = format!(
            "albums/{}/photos{}",
            segment(album_id)?,
            query(&[
                ("cursor", cursor.unwrap_or_default()),
                ("pageSize", PHOTO_PAGE_SIZE),
                ("orderBy", PHOTO_ORDER),
                ("include", PHOTO_INCLUDE),
            ])
        );
        self.album_api("getPhotos", chat, &path, Method::Get)
    }

    pub fn create_album(&self, chat: &str, title: &str) -> Result<Map<String, Value>> {
        let body = json!({"title": title});
        self.album_api(
            "createAlbum",
            chat,
            "albums/create?modifyDuplicateTitle=false",
            Method::Post(Some(&body)),
        )
    }

    pub fn rename_album(
        &self,
        chat: &str,
        album_id: &str,
        title: &str,
    ) -> Result<Map<String, Value>> {
        let body = json!({"title": title});
        let path = format!("albums/{}/update", segment(album_id)?);
        self.album_api("updateAlbum", chat, &path, Method::Post(Some(&body)))
    }

    pub fn delete_album(&self, chat: &str, album_id: &str) -> Result<Map<String, Value>> {
        let path = format!("albums/{}/delete", segment(album_id)?);
        self.album_api("deleteAlbum", chat, &path, Method::Post(Some(&json!({}))))
    }

    pub fn add_album_photos(
        &self,
        chat: &str,
        album_id: &str,
        photos: &[AlbumPhoto],
    ) -> Result<Map<String, Value>> {
        let photos: Vec<Value> = photos
            .iter()
            .map(|p| {
                json!({
                    "obsResourceId": {"svc": "album", "sid": p.sid, "oid": p.oid},
                    "resourceType": p.resource_type,
                    "height": p.height,
                    "width": p.width,
                    "durationMillis": p.duration_ms,
                })
            })
            .collect();
        let body = json!({"photos": photos});
        let path = format!("albums/{}/photos/create", segment(album_id)?);
        self.album_api("addPhotos", chat, &path, Method::Post(Some(&body)))
    }
}
