use line_core::error::LineError;
use serde_json::{json, Map, Value};

use super::legy::{urlencode, Method};
use super::{Result, Talk};
use crate::config::LegyService;
use crate::session;
use crate::transport::{NativeError, READ_TIMEOUT};

const JSON_ACCEPT: (&str, &str) = ("accept", "application/json");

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

fn required(chat: &str) -> Result<()> {
    if chat.is_empty() {
        return Err(LineError::new("chat id is required for albums").into());
    }
    Ok(())
}

impl Talk {
    pub fn album_token(&self) -> Result<String> {
        self.channel_token(LegyService::Album.channel_id())
    }

    fn album_write(
        &self,
        op: &str,
        chat: &str,
        path: &str,
        body: &Value,
    ) -> Result<Map<String, Value>> {
        required(chat)?;
        self.legy_api(
            op,
            LegyService::Album,
            &format!("/api/v6/{path}"),
            Method::Post(Some(body)),
            &[("x-line-chat-id", chat)],
        )
    }

    pub fn list_albums(&self, cursor: Option<&str>) -> Result<Map<String, Value>> {
        let query = urlencode(&[
            ("cursor", cursor.unwrap_or_default()),
            ("orderBy", "createTimeDesc"),
            ("include", ""),
        ]);
        self.legy_api(
            "getAlbums",
            LegyService::Album,
            &format!("/moa/v2/albums?{query}"),
            Method::Post(None),
            &[JSON_ACCEPT],
        )
    }

    pub fn list_album_photos(
        &self,
        chat: &str,
        album_id: &str,
        cursor: Option<&str>,
    ) -> Result<Map<String, Value>> {
        required(chat)?;
        let query = urlencode(&[
            ("cursor", cursor.unwrap_or_default()),
            ("pageSize", "100"),
            ("orderBy", "createTimeDesc"),
            ("include", "all"),
            ("filterType", ""),
        ]);
        self.legy_api(
            "getPhotos",
            LegyService::Album,
            &format!("/api/v6/albums/{}/photos?{query}", segment(album_id)?),
            Method::Post(None),
            &[JSON_ACCEPT, ("x-line-chat-id", chat)],
        )
    }

    pub fn download_album_photo(
        &self,
        chat: &str,
        album_id: &str,
        oid: &str,
        video: bool,
    ) -> Result<Vec<u8>> {
        required(chat)?;
        let path = format!(
            "/oa/r/album/{}/{}",
            if video { "v" } else { "a" },
            segment(oid)?
        );
        let token = self.album_token()?;
        let config = self.session.rpc().config();
        let url = format!("{}{path}", config.host.trim_end_matches('/'));
        let (agent, app, lal, access) = (
            config.user_agent(),
            config.app_name(),
            config.lal(None),
            self.session.access_token(),
        );
        let headers = [
            ("accept", "application/x-thrift"),
            ("user-agent", agent.as_str()),
            ("x-line-application", app.as_str()),
            ("content-type", "application/x-thrift"),
            ("x-lal", lal.as_str()),
            ("x-lpv", "1"),
            ("x-lhm", "GET"),
            ("accept-encoding", "gzip"),
            ("x-line-access", access.as_str()),
            ("x-line-channeltoken", token.as_str()),
            ("x-line-album", album_id),
            ("x-line-mid", chat),
            ("content-length", "0"),
        ];
        let r = self
            .session
            .rpc()
            .post_exact(&url, &[], &headers, READ_TIMEOUT)
            .map_err(session::Error::from)?;
        if !(200..300).contains(&r.status) {
            return Err(NativeError::new(
                "downloadPhoto",
                Some(i64::from(r.status)),
                format!("album photo answered HTTP {}", r.status),
            )
            .into());
        }
        Ok(r.content)
    }

    pub fn create_album(&self, chat: &str, title: &str) -> Result<Map<String, Value>> {
        self.album_write(
            "createAlbum",
            chat,
            "albums/create?modifyDuplicateTitle=false",
            &json!({"title": title}),
        )
    }

    pub fn rename_album(
        &self,
        chat: &str,
        album_id: &str,
        title: &str,
    ) -> Result<Map<String, Value>> {
        let path = format!("albums/{}/update", segment(album_id)?);
        self.album_write("updateAlbum", chat, &path, &json!({"title": title}))
    }

    pub fn delete_album(&self, chat: &str, album_id: &str) -> Result<Map<String, Value>> {
        let path = format!("albums/{}/delete", segment(album_id)?);
        self.album_write("deleteAlbum", chat, &path, &json!({}))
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
        let path = format!("albums/{}/photos/create", segment(album_id)?);
        self.album_write("addPhotos", chat, &path, &json!({"photos": photos}))
    }
}
