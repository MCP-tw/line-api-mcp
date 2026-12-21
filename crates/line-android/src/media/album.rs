use std::io::Cursor;

use chrono::{Local, TimeZone, Utc};
use image::ImageReader;
use md5::{Digest, Md5};

use super::client::{pair, Result};
use super::image::{self as img, MEDIUM_MAX_DIM, MEDIUM_QUALITY};
use super::obs::{self, Identity, OBS_BASE};
use super::{Media, MediaError};
use crate::talk::AlbumPhoto;

const IMAGE_SID: &str = "a";
const VIDEO_SID: &str = "v";

fn md5_hex(data: &[u8]) -> String {
    hex::encode(Md5::digest(data))
}

fn java_timestamp(secs: f64) -> String {
    let millis = (secs * 1000.0).floor() as i64;
    let at = Local
        .timestamp_millis_opt(millis)
        .single()
        .unwrap_or_else(|| Local.timestamp_millis_opt(0).unwrap());
    let nanos = format!("{:09}", millis.rem_euclid(1000) * 1_000_000);
    let nanos = nanos.trim_end_matches('0');
    format!(
        "{}.{}",
        at.format("%Y-%m-%d %H:%M:%S"),
        if nanos.is_empty() { "0" } else { nanos }
    )
}

pub fn album_oid(android_id: &str, now: f64) -> String {
    let seed = format!("{}{}", md5_hex(android_id.as_bytes()), java_timestamp(now));
    let hour = Utc
        .timestamp_millis_opt((now * 1000.0) as i64)
        .single()
        .map(|t| t.format("%y%m%d%H").to_string())
        .unwrap_or_default();
    format!("{}.{hour}", md5_hex(seed.as_bytes()))
}

pub fn album_params(name: &str, oid: &str, size: u64) -> obs::Params {
    let some = |v: &str| Some(v.to_string());
    vec![
        ("ver", some("1.0")),
        ("ver", some("1.0")),
        ("userid", None),
        ("name", some(name)),
        ("lang", None),
        ("cat", None),
        ("quality", some(&MEDIUM_QUALITY.to_string())),
        ("type", some("IMAGE")),
        ("tomid", None),
        ("oid", some(oid)),
        ("reqseq", None),
        ("range", Some(format!("bytes 0-{}/{size}", size as i64 - 1))),
    ]
}

fn album_url(sid: &str, oid: &str) -> String {
    format!("{OBS_BASE}/r/album/{sid}/{oid}")
}

impl Media {
    pub fn upload_album_photo(
        &self,
        chat: &str,
        album_id: &str,
        channel_token: &str,
        name: &str,
        data: &[u8],
    ) -> Result<AlbumPhoto> {
        let body = img::standard(data, MEDIUM_MAX_DIM, MEDIUM_QUALITY)?;
        let (width, height) = ImageReader::new(Cursor::new(&body))
            .with_guessed_format()?
            .into_dimensions()
            .map_err(|e| MediaError::Invalid(e.to_string()))?;
        let android_id = self.session.store().device().android_id()?;
        let oid = album_oid(&android_id, self.clock.now());
        let params = obs::params_json(&album_params(name, &oid, body.len() as u64))?;
        let config = self.session.rpc().config();
        let (token, app, ua, lal) = (
            self.session.access_token(),
            config.app_name(),
            config.note_user_agent(None),
            config.lal(None),
        );
        let id = Identity {
            token: &token,
            app: &app,
            ua: &ua,
        };
        let meta = [
            pair("x-line-channeltoken", channel_token),
            pair("x-line-mid", chat),
            pair("x-line-album", album_id),
        ];
        let headers = obs::upload_headers(&params, "image/jpeg", &lal, &id, &meta);
        let url = album_url(IMAGE_SID, &oid);
        let r = self.http_request("POST", &url, &headers, &body)?;
        if !obs::UPLOAD_OK.contains(&r.status) {
            return Err(MediaError::Failed(format!(
                "album upload failed: HTTP {}",
                r.status
            )));
        }
        Ok(AlbumPhoto {
            oid,
            sid: IMAGE_SID.into(),
            resource_type: "IMAGE".into(),
            width,
            height,
            duration_ms: 0,
        })
    }

    pub fn download_album_photo(
        &self,
        chat: &str,
        album_id: &str,
        channel_token: &str,
        oid: &str,
        video: bool,
    ) -> Result<Vec<u8>> {
        if oid.is_empty() || oid.contains(['/', '?', '#']) || oid == "." || oid == ".." {
            return Err(MediaError::Invalid("invalid album object id".into()));
        }
        let config = self.session.rpc().config();
        let headers = [
            pair("user-agent", config.note_user_agent(None)),
            pair("x-line-channeltoken", channel_token),
            pair("x-line-application", config.app_name()),
            pair("x-line-album", album_id),
            pair("x-line-mid", chat),
        ];
        let sid = if video { VIDEO_SID } else { IMAGE_SID };
        let r = self.http_request("GET", &album_url(sid, oid), &headers, &[])?;
        if r.status != 200 {
            return Err(MediaError::Failed(format!(
                "album download failed: HTTP {}",
                r.status
            )));
        }
        Ok(r.content)
    }
}
