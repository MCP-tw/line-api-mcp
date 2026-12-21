use serde_json::{Map, Value};

use super::client::{pair, text, truthy, Copy, MessageRequest, Messenger, Result, Sent, V1Source};
use super::obs::{self, FILE, FLOW_V1, FLOW_V2, IMAGE, VIDEO};
use super::send::{check_chat, local_message};
use super::{Media, MediaError};

fn positive(meta: &Map<String, Value>, key: &str) -> Option<String> {
    let n = match meta.get(key)? {
        Value::String(s) => s.trim().parse::<i64>().ok()?,
        Value::Number(n) => n.as_i64()?,
        _ => return None,
    };
    (n > 0).then(|| n.to_string())
}

fn truthy_text(meta: &Map<String, Value>, key: &str) -> Option<String> {
    meta.get(key)
        .filter(|v| truthy(Some(v)))
        .and_then(|v| text(Some(v)))
}

impl Media {
    pub fn forward(&self, talk: &dyn Messenger, message: &Value, to: &str) -> Result<Sent> {
        if obs::is_square(to) {
            return Err(MediaError::Unsupported(
                "forwarding media to Square chats is not supported".into(),
            ));
        }
        check_chat(to)?;
        let ct = message
            .get("contentType")
            .and_then(Value::as_i64)
            .unwrap_or(0) as i32;
        if ![IMAGE, VIDEO, FILE].contains(&ct) {
            return Err(MediaError::Unsupported(format!(
                "forwarding content type {ct} is not supported"
            )));
        }
        let src_id = text(message.get("id")).unwrap_or_default();
        if src_id.is_empty()
            || !src_id.bytes().all(|b| b.is_ascii_digit())
            || src_id.trim_start_matches('0').is_empty()
        {
            return Err(MediaError::Invalid(format!(
                "source message has no valid server id: {}",
                obs::py_repr(&src_id)
            )));
        }
        let empty = Map::new();
        let src_meta = message
            .get("contentMetadata")
            .and_then(Value::as_object)
            .unwrap_or(&empty);
        let src_oid = truthy_text(src_meta, "OID");
        if truthy_text(src_meta, "DOWNLOAD_URL").is_some() && src_oid.is_none() {
            return Err(MediaError::Unsupported(
                "bot-hosted external media (DOWNLOAD_URL) cannot be forwarded via OBS copy".into(),
            ));
        }
        let sid = obs::v2_sid(ct).expect("media content type");
        let src_sid = text(src_meta.get("SID"));
        let src_is_v2 =
            src_oid.is_some() && matches!(src_sid.as_deref(), Some("emi" | "emv" | "emf"));
        let flow = self.message_flow(to, if ct == FILE { VIDEO } else { ct })?;
        if flow == FLOW_V1 && src_is_v2 {
            return Err(MediaError::Unsupported(
                "cannot forward an encrypted (V2) media message to a plain (V1) chat: OBS copy requires matching flow \
                 and no local file is cached"
                    .into(),
            ));
        }
        if flow == FLOW_V2 && !src_is_v2 {
            return Err(MediaError::Unsupported(
                "cannot forward a plain (V1) media message to an encrypted (V2) chat: OBS copy requires matching flow \
                 and no local file is cached"
                    .into(),
            ));
        }
        let name = text(src_meta.get("FILE_NAME"));
        if flow == FLOW_V1 {
            let local_id = self.session.next_local_message_id()?;
            let src = V1Source {
                obs_id: &src_id,
                chat_type: 0,
                obs_type: match ct {
                    IMAGE => "image",
                    VIDEO => "video",
                    _ => "file",
                },
                extra: if ct == VIDEO {
                    positive(src_meta, "DURATION")
                        .map(|d| pair("duration", d))
                        .into_iter()
                        .collect()
                } else {
                    Vec::new()
                },
            };
            let r = match self.copy_v1(&src, to, local_id, &[])? {
                Copy::Done(r) => r,
                Copy::Fallback(e) => {
                    return Err(MediaError::Unsupported(format!(
                        "OBS V1 copy failed ({e}); no local file cached to fall back to"
                    )))
                }
            };
            let local_meta = ["FILE_NAME", "FILE_SIZE", "DURATION", "MEDIA_CONTENT_INFO"]
                .into_iter()
                .filter_map(|k| {
                    src_meta
                        .get(k)
                        .filter(|v| truthy(Some(v)))
                        .map(|v| (k.to_string(), v.clone()))
                })
                .collect();
            return Ok(Sent {
                id: Some(r.header("x-obs-oid").unwrap_or_default()),
                created_time: Some(Value::String(
                    ((self.clock.now() * 1000.0) as i64).to_string(),
                )),
                flow: FLOW_V1,
                content_type: ct,
                content_metadata: local_meta,
                name,
                notes: vec!["forwarded via OBS V1 copy.obs".into()],
                ..Sent::default()
            });
        }
        let Some(km) = truthy_text(src_meta, "ENC_KM") else {
            return Err(MediaError::Unsupported(
                "cannot forward encrypted media: source message has no decrypted ENC_KM keyMaterial".into(),
            ));
        };
        if let Some(refusal) = talk.v2_refusal(to, ct) {
            return Err(MediaError::Unsupported(format!(
                "cannot forward V2 media to this chat: {refusal}"
            )));
        }
        let local_id = self.session.next_local_message_id()?;
        let new_oid = match self.copy_v2(src_oid.as_deref().unwrap_or_default(), &src_id, sid)? {
            Copy::Done(oid) => oid,
            Copy::Fallback(e) => {
                return Err(MediaError::Unsupported(format!(
                    "OBS V2 copy failed ({e}); no local file cached to fall back to"
                )))
            }
        };
        let mut meta = Vec::new();
        if ct == FILE {
            meta.extend(truthy_text(src_meta, "FILE_NAME").map(|v| pair("FILE_NAME", v)));
        }
        meta.extend(positive(src_meta, "FILE_SIZE").map(|v| pair("FILE_SIZE", v)));
        if ct == IMAGE {
            meta.extend(
                truthy_text(src_meta, "MEDIA_CONTENT_INFO").map(|v| pair("MEDIA_CONTENT_INFO", v)),
            );
        }
        if ct == VIDEO {
            meta.extend(positive(src_meta, "DURATION").map(|v| pair("DURATION", v)));
        }
        meta.extend([pair("ENC_KM", km), pair("OID", new_oid), pair("SID", sid)]);
        let mut local_meta: Map<String, Value> = meta
            .iter()
            .map(|(k, v)| (k.clone(), v.clone().into()))
            .collect();
        local_meta.insert("e2eeVersion".into(), "2".into());
        let sent = talk.send_encrypted(MessageRequest {
            to,
            content_type: ct,
            metadata: meta,
            seq: local_id,
            forward_from: Some(&src_id),
        })?;
        Ok(Sent {
            id: text(sent.get("id")),
            created_time: sent.get("createdTime").filter(|v| !v.is_null()).cloned(),
            flow: FLOW_V2,
            content_type: ct,
            content_metadata: sent
                .get("contentMetadata")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default(),
            local_message: Some(local_message(
                self.session.mid(),
                to,
                ct,
                local_meta,
                &src_id,
            )),
            name,
            notes: vec!["forwarded via OBS V2 copy.obs + E2EE sendMessage".into()],
            ..Sent::default()
        })
    }
}
