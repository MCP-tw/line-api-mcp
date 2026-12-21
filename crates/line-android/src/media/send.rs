use line_store::ObsTable;
use serde_json::{json, Map, Value};

use super::client::{
    pair, text, CacheKey, Copy, MessageRequest, Messenger, Pairs, Result, Sent, V1Source,
};
use super::crypto::encrypt_media;
use super::image::{self as img, MEDIUM_MAX_DIM, MEDIUM_QUALITY};
use super::obs::{self, AUDIO, FILE, FILE_MAX_BYTES, FLOW_V1, FLOW_V2, IMAGE, VIDEO};
use super::video::{self, VideoInfo};
use super::{mp4, voice, Media, MediaError};

const NOT_SENDABLE: &str = "LINE for Android: images (single or as a group, flow V1 or V2), files (as_file=True, V1 / V2), \
    MP4 / M4A audio as voice messages and videos (re-encoded by the OS media framework to the app's transcoding targets; \
    flow V1, or V2 when LINE_ANDROID_DENSITY_DPI is set for the 240dp preview) are sent, as the app chooses the flow. \
    Without it, videos in flow V2 are refused (ANDROID_VIDEO_V2_OFF). This file is neither an image nor an MP4 / M4A \
    audio file: send it as a file (as_file=True), as the app's file picker does.";
const NO_OID: &str = "OBS upload answered without x-obs-oid (no message id)";
const NO_OID_V2: &str =
    "OBS upload answered without x-obs-oid: not continued (the app would go on with an empty OID)";
const NO_COPY_OID: &str =
    "copy.obs answered without x-obs-oid: not continued (the app would go on with an empty OID)";
const NO_DURATION_LIMIT: &str = "no duration limit applied (none found in LINE for Android)";
const ORIGINAL_NOTE: &str = "original file with DateTime / SubSec / GPS EXIF tags cleared";
const STANDARD_NOTE: &str = "standard quality: max 1280×1280 pixels, JPEG quality 70, no EXIF";

pub struct PreparedImage {
    pub source: Vec<u8>,
    pub body: Vec<u8>,
    pub thumb: Vec<u8>,
}

impl PreparedImage {
    pub fn new(data: &[u8], original: bool) -> Result<Self> {
        let body = if original {
            img::original(data, MEDIUM_QUALITY)?
        } else {
            img::standard(data, MEDIUM_MAX_DIM, MEDIUM_QUALITY)?
        };
        Ok(Self {
            source: data.to_vec(),
            body,
            thumb: img::thumbnail(data)?,
        })
    }
}

struct Group {
    gid: String,
    total: u32,
    seq: u32,
}

pub(super) fn check_chat(to: &str) -> Result<()> {
    if to.starts_with(['u', 'c', 'r', 'm', 't']) {
        return Ok(());
    }
    Err(MediaError::Unsupported(
        "only user / group / room chats (u… / c… / r…) and Square chats / threads (m… / t…) are supported".into(),
    ))
}

fn not_empty(data: &[u8]) -> Result<()> {
    if data.is_empty() {
        return Err(MediaError::Invalid("file is empty".into()));
    }
    Ok(())
}

fn required_oid(r: &crate::transport::Response, missing: &str) -> Result<String> {
    r.header("x-obs-oid")
        .filter(|o| !o.is_empty())
        .ok_or_else(|| MediaError::Failed(missing.into()))
}

fn without_key_material(sent: &Value) -> Map<String, Value> {
    let mut meta = sent
        .get("contentMetadata")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    meta.remove("ENC_KM");
    meta
}

fn object(pairs: &[(&str, Value)]) -> Map<String, Value> {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), v.clone()))
        .collect()
}

fn notes(items: &[&str]) -> Vec<String> {
    items.iter().map(|s| s.to_string()).collect()
}

fn quality_note(original: bool) -> &'static str {
    if original {
        ORIGINAL_NOTE
    } else {
        STANDARD_NOTE
    }
}

impl Media {
    pub fn send(
        &self,
        talk: &dyn Messenger,
        to: &str,
        data: &[u8],
        name: &str,
        original: bool,
        as_file: bool,
    ) -> Result<Sent> {
        if as_file {
            return self.send_file(talk, to, data, name);
        }
        not_empty(data)?;
        match img::open(data, true) {
            Ok(_) => return self.send_image(talk, to, data, original),
            Err(MediaError::Invalid(_)) => {}
            Err(e) => return Err(e),
        }
        if mp4::audio_duration_ms(data).is_some() {
            return self.send_voice(talk, to, data);
        }
        if mp4::has_video(data) {
            return self.send_video(talk, to, data);
        }
        Err(MediaError::Unsupported(NOT_SENDABLE.into()))
    }

    fn v2_refusal(&self, talk: &dyn Messenger, to: &str, content_type: i32) -> Result<()> {
        match talk.v2_refusal(to, content_type) {
            None => Ok(()),
            Some(refusal) => Err(MediaError::Unsupported(format!(
                "LINE for Android chose flow V2 (E2EE OBS) for this chat, but {refusal}; the app would then send the \
                 message unencrypted with its key material (ENC_KM) in plain text, so nothing is sent"
            ))),
        }
    }

    fn flow_for(&self, to: &str, content_type: i32) -> Result<i32> {
        if obs::is_square(to) {
            return Ok(FLOW_V1);
        }
        self.message_flow(to, content_type)
    }

    fn next_local_id(&self) -> Result<i64> {
        Ok(self.session.next_local_message_id()?)
    }

    pub fn send_image(
        &self,
        talk: &dyn Messenger,
        to: &str,
        data: &[u8],
        original: bool,
    ) -> Result<Sent> {
        check_chat(to)?;
        not_empty(data)?;
        let prepared = PreparedImage::new(data, original)?;
        self.send_prepared_image(talk, to, &prepared, original)
    }

    pub fn send_prepared_image(
        &self,
        talk: &dyn Messenger,
        to: &str,
        image: &PreparedImage,
        original: bool,
    ) -> Result<Sent> {
        let local_id = self.next_local_id()?;
        match self.flow_for(to, IMAGE)? {
            FLOW_V2 => self.image_v2(talk, to, image, local_id, original, None),
            _ => self.image_v1(to, &image.body, local_id, original, None),
        }
    }

    pub fn send_images(
        &self,
        talk: &dyn Messenger,
        to: &str,
        items: &[Vec<u8>],
        original: bool,
    ) -> Result<Vec<Sent>> {
        check_chat(to)?;
        if items.len() < 2 {
            return Err(MediaError::Invalid(
                "an image group needs at least two images".into(),
            ));
        }
        items.iter().try_for_each(|d| not_empty(d))?;
        let prepared = items
            .iter()
            .map(|d| PreparedImage::new(d, original))
            .collect::<Result<Vec<_>>>()?;
        self.send_prepared_images(talk, to, &prepared, original)
    }

    pub fn send_prepared_images(
        &self,
        talk: &dyn Messenger,
        to: &str,
        images: &[PreparedImage],
        original: bool,
    ) -> Result<Vec<Sent>> {
        let ids = images
            .iter()
            .map(|_| self.next_local_id())
            .collect::<Result<Vec<_>>>()?;
        let flow = self.flow_for(to, IMAGE)?;
        let total = images.len() as u32;
        let mut gid = "0".to_string();
        let mut out: Vec<Sent> = Vec::new();
        for (k, (image, &local_id)) in (1..).zip(images.iter().zip(&ids)) {
            let group = Some(Group {
                gid: gid.clone(),
                total,
                seq: k,
            });
            let res = if flow == FLOW_V2 {
                let res = self.image_v2(talk, to, image, local_id, original, group)?;
                if k == 1 {
                    gid = res.gid.clone().unwrap_or_default();
                }
                res
            } else {
                let res = self.image_v1(to, &image.body, local_id, original, group)?;
                if k == 1 {
                    match res.gid.clone().filter(|g| !g.is_empty()) {
                        Some(g) => gid = g,
                        None => {
                            let sent: Vec<String> = out
                                .iter()
                                .chain([&res])
                                .map(|r| r.id.as_deref().map_or("None".into(), obs::py_repr))
                                .collect();
                            return Err(MediaError::Failed(format!(
                                "the first image of the group was answered without x-line-message-gid: LINE for \
                                 Android fails the other images; sent: [{}]",
                                sent.join(", ")
                            )));
                        }
                    }
                }
                res
            };
            out.push(res);
        }
        Ok(out)
    }

    fn image_v1(
        &self,
        to: &str,
        body: &[u8],
        local_id: i64,
        original: bool,
        group: Option<Group>,
    ) -> Result<Sent> {
        let (key, row) = self.obs_lookup(ObsTable::ObsId, body, "emi")?;
        let name = if original {
            format!("{local_id}.original")
        } else {
            local_id.to_string()
        };
        let square = obs::is_square(to);
        let meta: Pairs = group
            .iter()
            .map(|g| obs::group_meta(&g.gid, g.total, g.seq, square))
            .collect();
        let copied = match &row {
            Some(row) => {
                let src = V1Source {
                    obs_id: row
                        .get("obs_id")
                        .and_then(Value::as_str)
                        .unwrap_or_default(),
                    chat_type: row.get("chat_type").and_then(Value::as_i64).unwrap_or(0),
                    obs_type: "image",
                    extra: Vec::new(),
                };
                match self.copy_v1(&src, to, local_id, &meta)? {
                    Copy::Done(r) => Some(r),
                    Copy::Fallback(_) => None,
                }
            }
            None => None,
        };
        let is_copy = copied.is_some();
        let (rh, oid) = match copied {
            Some(r) => {
                let oid = r.header("x-obs-oid");
                (r, oid)
            }
            None => {
                let params = obs::params_json(&obs::v1_image_params(
                    &name,
                    to,
                    local_id,
                    i32::from(MEDIUM_QUALITY),
                    original,
                    body.len() as u64,
                ))?;
                let r = self.upload(
                    &obs::v1_upload_path(to),
                    &params,
                    &obs::content_type(&name, "IMAGE"),
                    body,
                    &meta,
                )?;
                let oid = required_oid(&r, NO_OID)?;
                (r, Some(oid))
            }
        };
        self.store_v1(key.as_ref(), oid.as_deref(), square)?;
        let sent_note = if is_copy {
            "copied on the server from this account's earlier upload of the same file"
        } else {
            "sent like LINE for Android flow V1: the server created the message from the upload (no sendMessage, no E2EE)"
        };
        Ok(Sent {
            id: oid,
            flow: FLOW_V1,
            content_type: IMAGE,
            name: Some(name),
            local_id: Some(local_id),
            obs_hash: rh.header("x-obs-hash"),
            gid: rh.header("x-line-message-gid"),
            copied: Some(is_copy),
            notes: notes(&[sent_note, quality_note(original)]),
            ..Sent::default()
        })
    }

    fn store_v1(&self, key: Option<&CacheKey>, oid: Option<&str>, square: bool) -> Result<()> {
        match oid.filter(|o| !o.is_empty()) {
            Some(oid) => self.obs_store(
                ObsTable::ObsId,
                key,
                object(&[
                    ("obs_id", oid.into()),
                    ("chat_type", i64::from(square).into()),
                ]),
            ),
            None => Ok(()),
        }
    }

    fn copy_cached_v2(
        &self,
        row: Option<&Map<String, Value>>,
        sid: &str,
    ) -> Result<Option<(String, String, usize)>> {
        let Some(row) = row else { return Ok(None) };
        let field = |k: &str| row.get(k).and_then(Value::as_str).unwrap_or_default();
        match self.copy_v2(field("object_id"), field("server_message_id"), sid)? {
            Copy::Fallback(_) => Ok(None),
            Copy::Done(oid) if oid.is_empty() => Err(MediaError::Failed(NO_COPY_OID.into())),
            Copy::Done(oid) => {
                let size = row.get("file_size").and_then(Value::as_u64).unwrap_or(0) as usize;
                Ok(Some((oid, field("key_material").to_string(), size)))
            }
        }
    }

    fn store_v2(
        &self,
        key: Option<&CacheKey>,
        sent: &Value,
        km: &str,
        sid: &str,
        oid: &str,
        size: usize,
    ) -> Result<()> {
        let Some(id) = text(sent.get("id")).filter(|i| !i.is_empty()) else {
            return Ok(());
        };
        self.obs_store(
            ObsTable::Encryption,
            key,
            object(&[
                ("key_material", km.into()),
                ("server_message_id", id.into()),
                ("space_id", sid.into()),
                ("object_id", oid.into()),
                ("file_size", size.into()),
            ]),
        )
    }

    fn image_v2(
        &self,
        talk: &dyn Messenger,
        to: &str,
        image: &PreparedImage,
        local_id: i64,
        original: bool,
        group: Option<Group>,
    ) -> Result<Sent> {
        self.v2_refusal(talk, to, IMAGE)?;
        let mute = self.mute_metadata();
        let (key, row) = self.obs_lookup(ObsTable::Encryption, &image.body, "emi")?;
        let sid = "emi";
        let name = if original {
            format!("{local_id}.original")
        } else {
            local_id.to_string()
        };
        let (oid, km, size) = match self.copy_cached_v2(row.as_ref(), sid)? {
            Some(copied) => copied,
            None => {
                let km = self.key_material();
                let enc = encrypt_media(&image.body, &km, false)?;
                let r = self.upload_v2(sid, &obs::v2_reqid(self.uuid()), &name, &enc)?;
                let oid = required_oid(&r, NO_OID_V2)?;
                let thumb = encrypt_media(&image.thumb, &km, false)?;
                self.upload_v2(
                    sid,
                    &format!("{oid}__ud-preview"),
                    &format!("{local_id}.thumb"),
                    &thumb,
                )?;
                (oid, km, image.body.len())
            }
        };
        let copied = row
            .as_ref()
            .and_then(|r| r.get("key_material"))
            .and_then(Value::as_str)
            == Some(km.as_str());
        let mut meta = mute;
        if original {
            meta.push(pair(
                "MEDIA_CONTENT_INFO",
                img::content_info(&image.source, image.body.len())?,
            ));
        }
        meta.extend([
            pair("ENC_KM", km.as_str()),
            pair("OID", oid.as_str()),
            pair("SID", sid),
        ]);
        if size > 0 {
            meta.push(pair("FILE_SIZE", size.to_string()));
        }
        if let Some(g) = &group {
            meta.extend([
                pair("GID", g.gid.as_str()),
                pair("GSEQ", g.seq.to_string()),
                pair("GTOTAL", g.total.to_string()),
            ]);
        }
        let sent = talk.send_encrypted(MessageRequest {
            to,
            content_type: IMAGE,
            metadata: meta,
            seq: local_id,
            forward_from: None,
        })?;
        self.store_v2(key.as_ref(), &sent, &km, sid, &oid, size)?;
        let sent_note = if copied {
            "copied on the server from this account's earlier upload of the same file, then an E2EE sendMessage with \
             the earlier key material"
        } else {
            "sent like LINE for Android flow V2: encrypted upload to OBS (emi), preview (__ud-preview), then an E2EE \
             sendMessage carrying the key material"
        };
        Ok(Sent {
            id: text(sent.get("id")),
            flow: FLOW_V2,
            content_type: IMAGE,
            name: Some(name),
            local_id: Some(local_id),
            oid: Some(oid),
            created_time: sent.get("createdTime").filter(|v| !v.is_null()).cloned(),
            copied: Some(copied),
            gid: text(sent.pointer("/responseContentMetadata/GID")).filter(|g| !g.is_empty()),
            content_metadata: without_key_material(&sent),
            notes: notes(&[sent_note, quality_note(original)]),
            ..Sent::default()
        })
    }

    pub fn send_voice(&self, talk: &dyn Messenger, to: &str, data: &[u8]) -> Result<Sent> {
        check_chat(to)?;
        let voice = voice::prepare(data)?;
        let duration = voice.duration_ms;
        let stored = voice.data;
        let local_id = self.next_local_id()?;
        let name = voice::name(local_id);
        let duration_meta = object(&[("DURATION", duration.to_string().into())]);
        if self.flow_for(to, AUDIO)? != FLOW_V2 {
            let params = obs::params_json(&obs::v1_audio_params(
                &name,
                to,
                local_id,
                duration,
                stored.len() as u64,
            ))?;
            let r = self.upload(
                &obs::v1_upload_path(to),
                &params,
                &obs::content_type(&name, "AUDIO"),
                &stored,
                &[],
            )?;
            let oid = required_oid(&r, NO_OID)?;
            return Ok(Sent {
                id: Some(oid),
                flow: FLOW_V1,
                content_type: AUDIO,
                name: Some(name),
                local_id: Some(local_id),
                duration_ms: Some(duration),
                content_metadata: duration_meta,
                obs_hash: r.header("x-obs-hash"),
                notes: notes(&["sent like LINE for Android flow V1 (voice message): the server created the message from the upload"]),
                ..Sent::default()
            });
        }
        self.v2_refusal(talk, to, AUDIO)?;
        let sid = "ema";
        let km = self.key_material();
        let enc = encrypt_media(&stored, &km, false)?;
        let r = self.upload_v2(sid, &obs::v2_reqid(self.uuid()), &name, &enc)?;
        let oid = required_oid(&r, NO_OID_V2)?;
        let meta = vec![
            pair("DURATION", duration.to_string()),
            pair("ENC_KM", km),
            pair("OID", oid.as_str()),
            pair("SID", sid),
            pair("FILE_SIZE", stored.len().to_string()),
        ];
        let sent = talk.send_encrypted(MessageRequest {
            to,
            content_type: AUDIO,
            metadata: meta,
            seq: local_id,
            forward_from: None,
        })?;
        Ok(Sent {
            id: text(sent.get("id")),
            flow: FLOW_V2,
            content_type: AUDIO,
            name: Some(name),
            local_id: Some(local_id),
            oid: Some(oid),
            duration_ms: Some(duration),
            created_time: sent.get("createdTime").filter(|v| !v.is_null()).cloned(),
            content_metadata: without_key_material(&sent),
            notes: notes(&["sent like LINE for Android flow V2 (voice message): encrypted upload to OBS (ema), then an E2EE sendMessage"]),
            ..Sent::default()
        })
    }

    pub fn send_video(&self, talk: &dyn Messenger, to: &str, data: &[u8]) -> Result<Sent> {
        check_chat(to)?;
        not_empty(data)?;
        let flow = self.flow_for(to, VIDEO)?;
        let dpi = if flow == FLOW_V2 {
            let dpi = video::density_dpi()
                .ok_or_else(|| MediaError::Unsupported(video::V2_OFF.into()))?;
            self.v2_refusal(talk, to, VIDEO)?;
            Some(dpi)
        } else {
            None
        };
        let info = video::probe(data, self.backend)?;
        let policy = video::policy(self.video_transcoding_policy().as_deref());
        if let Some(dpi) = dpi {
            return self.video_v2(talk, to, data, &info, &policy, dpi);
        }
        let duration = info.duration_ms;
        let local_id = self.next_local_id()?;
        let (key, row) = self.obs_lookup(ObsTable::ObsId, data, "emi")?;
        let copied = match &row {
            Some(row) => {
                let src = V1Source {
                    obs_id: row
                        .get("obs_id")
                        .and_then(Value::as_str)
                        .unwrap_or_default(),
                    chat_type: row.get("chat_type").and_then(Value::as_i64).unwrap_or(0),
                    obs_type: "video",
                    extra: duration
                        .map(|d| pair("duration", d.to_string()))
                        .into_iter()
                        .collect(),
                };
                match self.copy_v1(&src, to, local_id, &[])? {
                    Copy::Done(r) => Some(r),
                    Copy::Fallback(_) => None,
                }
            }
            None => None,
        };
        let is_copy = copied.is_some();
        let (rh, oid, name, size) = match copied {
            Some(r) => {
                let oid = r.header("x-obs-oid");
                (r, oid, None, None)
            }
            None => {
                let stored = video::transcode(data, &info, &policy, self.backend)?.data;
                let name = format!("{}.mp4", self.uuid());
                let params = obs::params_json(&obs::v1_video_params(
                    &name,
                    to,
                    local_id,
                    duration,
                    stored.len() as u64,
                ))?;
                let r = self.upload(
                    &obs::v1_upload_path(to),
                    &params,
                    &obs::content_type(&name, "VIDEO"),
                    &stored,
                    &[],
                )?;
                let oid = required_oid(&r, NO_OID)?;
                (
                    r,
                    Some(oid),
                    Some(name),
                    Some(stored.len()).filter(|&n| n > 0),
                )
            }
        };
        self.store_v1(key.as_ref(), oid.as_deref(), obs::is_square(to))?;
        let sent_note = if is_copy {
            "copied on the server from this account's earlier upload of the same video"
        } else {
            "sent like LINE for Android flow V1: re-encoded to the app's transcoding targets by the OS media framework, \
             then uploaded; the server created the message"
        };
        Ok(Sent {
            id: oid,
            flow: FLOW_V1,
            content_type: VIDEO,
            name,
            local_id: Some(local_id),
            duration_ms: duration,
            copied: Some(is_copy),
            size,
            content_metadata: duration
                .map(|d| object(&[("DURATION", d.to_string().into())]))
                .unwrap_or_default(),
            obs_hash: rh.header("x-obs-hash"),
            notes: notes(&[sent_note, NO_DURATION_LIMIT]),
            ..Sent::default()
        })
    }

    fn video_v2(
        &self,
        talk: &dyn Messenger,
        to: &str,
        data: &[u8],
        info: &VideoInfo,
        policy: &video::Policy,
        dpi: u32,
    ) -> Result<Sent> {
        let mute = self.mute_metadata();
        let duration = info.duration_ms;
        let local_id = self.next_local_id()?;
        let (thumb, px) = video::thumbnail(data, duration, dpi, self.backend)?;
        let sid = "emv";
        let (key, row) = self.obs_lookup(ObsTable::Encryption, data, sid)?;
        let (oid, km, size, name) = match self.copy_cached_v2(row.as_ref(), sid)? {
            Some((oid, km, size)) => (oid, km, size, None),
            None => {
                let stored = video::transcode(data, info, policy, self.backend)?.data;
                let km = self.key_material();
                let name = format!("{}.mp4", self.uuid());
                let enc = encrypt_media(&stored, &km, true)?;
                let r = self.upload_v2(sid, &obs::v2_reqid(self.uuid()), &name, &enc)?;
                let oid = required_oid(&r, NO_OID_V2)?;
                let enc_thumb = encrypt_media(&thumb, &km, false)?;
                self.upload_v2(
                    sid,
                    &format!("{oid}__ud-preview"),
                    &format!("{local_id}.thumb"),
                    &enc_thumb,
                )?;
                let hashes = obs::chunk_hashes(&enc);
                let hash_object = format!("{oid}__ud-hash");
                match self.upload_v2(sid, &hash_object, "hash", &hashes) {
                    Err(MediaError::Failed(_)) => {
                        self.upload_v2(sid, &hash_object, "hash", &hashes)?
                    }
                    other => other?,
                };
                (oid, km, stored.len(), Some(name))
            }
        };
        let copied = row
            .as_ref()
            .and_then(|r| r.get("key_material"))
            .and_then(Value::as_str)
            == Some(km.as_str());
        let mut meta: Pairs = duration
            .map(|d| pair("DURATION", d.to_string()))
            .into_iter()
            .collect();
        meta.extend(mute);
        meta.extend([
            pair("ENC_KM", km.as_str()),
            pair("OID", oid.as_str()),
            pair("SID", sid),
        ]);
        if size > 0 {
            meta.push(pair("FILE_SIZE", size.to_string()));
        }
        let sent = talk.send_encrypted(MessageRequest {
            to,
            content_type: VIDEO,
            metadata: meta,
            seq: local_id,
            forward_from: None,
        })?;
        self.store_v2(key.as_ref(), &sent, &km, sid, &oid, size)?;
        let sent_note = if copied {
            "copied on the server from this account's earlier upload of the same video, then an E2EE sendMessage with \
             the earlier key material"
        } else {
            "sent like LINE for Android flow V2: re-encoded by the OS media framework, encrypted upload to OBS (emv), \
             preview (__ud-preview), chunk hashes (__ud-hash), then an E2EE sendMessage carrying the key material"
        };
        let preview_note = format!(
            "preview fitted to {px}×{px} px (240dp at {}={dpi})",
            video::DENSITY_ENV
        );
        Ok(Sent {
            id: text(sent.get("id")),
            flow: FLOW_V2,
            content_type: VIDEO,
            name,
            local_id: Some(local_id),
            oid: Some(oid),
            created_time: sent.get("createdTime").filter(|v| !v.is_null()).cloned(),
            copied: Some(copied),
            duration_ms: duration,
            size: Some(size),
            preview_px: Some(px),
            density_dpi: Some(dpi),
            content_metadata: without_key_material(&sent),
            notes: vec![
                sent_note.to_string(),
                preview_note,
                NO_DURATION_LIMIT.to_string(),
            ],
            ..Sent::default()
        })
    }

    pub fn send_file(
        &self,
        talk: &dyn Messenger,
        to: &str,
        data: &[u8],
        name: &str,
    ) -> Result<Sent> {
        check_chat(to)?;
        not_empty(data)?;
        if data.len() as u64 > FILE_MAX_BYTES {
            return Err(MediaError::Invalid(
                "file is larger than 1 GB (LINE for Android: \"The file is larger than 1GB.\")"
                    .into(),
            ));
        }
        let name = name.rsplit('/').next().unwrap_or_default();
        if name.is_empty() {
            return Err(MediaError::Invalid(
                "a file name is needed (FILE_NAME)".into(),
            ));
        }
        let whitelist = self.file_extension_whitelist();
        if !obs::whitelist_allows(name, &whitelist, obs::is_square(to)) {
            return Err(MediaError::Unsupported(format!(
                "LINE for Android does not send files with the extension \"{}\": it is not in the server \
                 configuration function.file.extension.whitelist",
                obs::file_extension(name)
            )));
        }
        let local_id = self.next_local_id()?;
        let file_meta = object(&[
            ("FILE_NAME", name.into()),
            ("FILE_SIZE", data.len().to_string().into()),
        ]);
        if self.flow_for(to, VIDEO)? != FLOW_V2 {
            let params =
                obs::params_json(&obs::v1_file_params(name, to, local_id, data.len() as u64))?;
            let r = self.upload(
                &obs::v1_upload_path(to),
                &params,
                &obs::content_type(name, "FILE"),
                data,
                &[],
            )?;
            let oid = required_oid(&r, NO_OID)?;
            return Ok(Sent {
                id: Some(oid),
                flow: FLOW_V1,
                content_type: FILE,
                name: Some(name.to_string()),
                local_id: Some(local_id),
                content_metadata: file_meta,
                obs_hash: r.header("x-obs-hash"),
                notes: notes(&[
                    "sent like LINE for Android flow V1: the server created the FILE message from the upload (no sendMessage, no E2EE)",
                    "the file's bytes are sent unchanged",
                ]),
                ..Sent::default()
            });
        }
        self.v2_refusal(talk, to, FILE)?;
        let sid = "emf";
        let km = self.key_material();
        let stored = local_id.to_string();
        let enc = encrypt_media(data, &km, false)?;
        let r = self.upload_v2(sid, &obs::v2_reqid(self.uuid()), &stored, &enc)?;
        let oid = required_oid(&r, NO_OID_V2)?;
        let meta = vec![
            pair("FILE_NAME", name),
            pair("FILE_SIZE", data.len().to_string()),
            pair("ENC_KM", km),
            pair("OID", oid.as_str()),
            pair("SID", sid),
        ];
        let sent = talk.send_encrypted(MessageRequest {
            to,
            content_type: FILE,
            metadata: meta,
            seq: local_id,
            forward_from: None,
        })?;
        Ok(Sent {
            id: text(sent.get("id")),
            flow: FLOW_V2,
            content_type: FILE,
            name: Some(name.to_string()),
            local_id: Some(local_id),
            oid: Some(oid),
            created_time: sent.get("createdTime").filter(|v| !v.is_null()).cloned(),
            content_metadata: without_key_material(&sent),
            notes: notes(&[
                "sent like LINE for Android flow V2: encrypted upload to OBS (emf), then an E2EE sendMessage carrying the key material and the file name",
                "the file's bytes are sent unchanged",
            ]),
            ..Sent::default()
        })
    }
}

pub(super) fn local_message(
    from: &str,
    to: &str,
    content_type: i32,
    meta: Map<String, Value>,
    related: &str,
) -> Value {
    json!({
        "from": from, "to": to, "contentType": content_type, "contentMetadata": meta,
        "relatedMessageId": related, "messageRelationType": 0, "relatedMessageServiceCode": 1,
    })
}
