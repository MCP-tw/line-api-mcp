use crate::client::predefined_reaction_code;
use crate::compact::{self, CompactReply, E2EE_TEXT_V1, NOT_COMPACT, PATH_E2EE, PATH_PLAIN, TEXT_V2};
use crate::config::{AndroidTabletDevice, NOTE_CHANNEL_ID, TALK_PATH};
use crate::e2ee::{be4, encrypt_v1, encrypt_v2, random_bytes, shared_secret, v2_aad, AndroidE2eeState};
use crate::local_db::InMemoryLocalDb;
use crate::local_store::AndroidLocalStore;
use crate::media_crypto::{obs_copy_payload, obs_preview_path, obs_upload_path, MediaKind};
use crate::mimemap::mime_from_extension;
use crate::notes;
use crate::settings::CounterStore;
use crate::stickers::StickerStore;
use line_core::{
    Backend, BackendCapabilities, Contact, Device, DownloadedMedia, Group, LastDeliveredMessageId,
    LineError, LineResult, LocalChatRow, Message, MessageBox, MessageStore, ReadRanges, Transport,
};
use line_thrift::{CompactReader, CompactType, CompactWriter, ThriftValue};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::{Arc, Mutex};

pub fn unknown_label(locale: &str) -> &'static str {
    let normalized = locale.replace('-', "_");
    let (lang_raw, country_raw) = normalized.split_once('_').unwrap_or((&normalized, ""));
    let lang = {
        let l = lang_raw.to_lowercase();
        if l == "id" {
            "in".to_string()
        } else {
            l
        }
    };
    let country = country_raw.split('_').next().unwrap_or("").to_uppercase();
    let full = format!("{lang}_{country}");
    match full.as_str() {
        "zh_CN" | "zh_TW" => return "不明",
        "pt_BR" => return "Desconhecido",
        "es_ES" => return "desconocido",
        "pt_PT" => return "Desconhecido",
        _ => {}
    }
    match lang.as_str() {
        "ja" | "th" | "ko" | "vi" => "Unknown",
        "de" => "Unbekannt",
        "in" => "Tidak Diketahui",
        "ar" => "غير معروف",
        "fr" => "Inconnu",
        "tr" => "Bilinmiyor",
        "es" => "desconocido",
        "ms" => "Tidak diketahui",
        "it" => "Sconosciuto",
        "ru" => "Неизвестный",
        _ => "Unknown",
    }
}

fn thrift_str(val: &ThriftValue) -> Option<String> {
    match val {
        ThriftValue::String(s) => Some(s.clone()),
        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
        _ => None,
    }
}

pub fn parse_thrift_reply(body: &[u8]) -> LineResult<Option<ThriftValue>> {
    if body.is_empty() {
        return Ok(None);
    }
    let mut reader = CompactReader::new(body);
    reader
        .read_message_begin()
        .map_err(|e| LineError::new(e.to_string()))?;
    let val = reader
        .read_value(CompactType::Struct)
        .map_err(|e| LineError::new(e.to_string()))?;
    let ThriftValue::Struct(fields) = val else {
        return Ok(None);
    };
    if let Some((_, ThriftValue::Struct(exc))) = fields.iter().find(|(id, _)| *id == 1) {
        let code = exc.iter().find(|(id, _)| *id == 1).and_then(|(_, v)| match v {
            ThriftValue::I32(c) => Some(*c as i64),
            ThriftValue::I64(c) => Some(*c),
            _ => None,
        });
        let reason = exc
            .iter()
            .find(|(id, _)| *id == 2)
            .and_then(|(_, v)| thrift_str(v))
            .unwrap_or_else(|| "TalkException".to_string());
        let need_login = matches!(code, Some(1 | 7 | 8));
        return Err(LineError {
            message: reason,
            code,
            need_login,
        });
    }
    Ok(fields.into_iter().find(|(id, _)| *id == 0).map(|(_, v)| v))
}

pub struct AndroidBackend<T: Transport> {
    mid: String,
    access_token: String,
    device: AndroidTabletDevice,
    store: Arc<InMemoryLocalDb>,
    local_store: Arc<AndroidLocalStore>,
    stickers: Arc<StickerStore>,
    e2ee: Arc<Mutex<AndroidE2eeState>>,
    settings: Arc<Mutex<crate::settings::AccountSettings>>,
    plain_chats: Mutex<std::collections::BTreeSet<String>>,
    counters: Mutex<CounterStore>,
    transport: Arc<T>,
    seq: AtomicI32,
    note_channel_token: Mutex<Option<String>>,
    region_code: Mutex<String>,
}

impl<T: Transport> AndroidBackend<T> {
    pub fn new(
        mid: impl Into<String>,
        access_token: impl Into<String>,
        device: AndroidTabletDevice,
        store: Arc<InMemoryLocalDb>,
        transport: Arc<T>,
    ) -> Self {
        Self {
            mid: mid.into(),
            access_token: access_token.into(),
            device,
            store,
            local_store: Arc::new(AndroidLocalStore::new()),
            stickers: Arc::new(StickerStore::new()),
            e2ee: Arc::new(Mutex::new(AndroidE2eeState::new())),
            settings: Arc::new(Mutex::new(crate::settings::AccountSettings::default())),
            plain_chats: Mutex::new(std::collections::BTreeSet::new()),
            counters: Mutex::new(CounterStore::new()),
            transport,
            seq: AtomicI32::new(1),
            note_channel_token: Mutex::new(None),
            region_code: Mutex::new("TW".to_string()),
        }
    }

    pub fn settings(&self) -> &Arc<Mutex<crate::settings::AccountSettings>> {
        &self.settings
    }

    pub fn e2ee_state(&self) -> &Arc<Mutex<AndroidE2eeState>> {
        &self.e2ee
    }

    pub fn encrypt_text_chunks(&self, chat_id: &str, text: &str, version: u8) -> Option<Vec<Vec<u8>>> {
        let state = self.e2ee.lock().unwrap();
        if state.own_key_dropped {
            return None;
        }
        let my_kid = state.latest_my_key_id()?;
        let my_priv = state.my_keys.get(&my_kid)?;
        let (peer_kid, peer_pub) = state.public_keys.get(chat_id)?.iter().next_back()?;
        let shared = shared_secret(my_priv, peer_pub);
        let payload = serde_json::json!({ "text": text }).to_string();
        if version == 1 {
            let salt = random_bytes::<8>();
            let (s, ct, mac) = encrypt_v1(&shared, payload.as_bytes(), &salt);
            Some(vec![
                s,
                ct,
                mac.to_vec(),
                be4(my_kid).to_vec(),
                be4(*peer_kid).to_vec(),
            ])
        } else {
            let salt = random_bytes::<16>();
            let seq = self
                .counters
                .lock()
                .unwrap()
                .next(&format!("{}:e2eeSeq:{chat_id}", self.mid), 1);
            let tail = random_bytes::<4>();
            let mut nonce = [0u8; 12];
            nonce[0..8].copy_from_slice(&seq.to_be_bytes());
            nonce[8..12].copy_from_slice(&tail);
            let aad = v2_aad(chat_id, &self.mid, my_kid, *peer_kid, 0);
            let (s, ct, n) = encrypt_v2(&shared, payload.as_bytes(), &aad, &salt, &nonce);
            Some(vec![
                s,
                ct,
                n.to_vec(),
                be4(my_kid).to_vec(),
                be4(*peer_kid).to_vec(),
            ])
        }
    }

    pub fn local_store(&self) -> &Arc<AndroidLocalStore> {
        &self.local_store
    }

    pub fn stickers(&self) -> &Arc<StickerStore> {
        &self.stickers
    }

    pub fn send_sticker(
        &self,
        chat_id: &str,
        package_id: &str,
        sticker_id: &str,
        version: &str,
    ) -> LineResult<Message> {
        let seq = self.next_seq();
        let mut meta = BTreeMap::new();
        meta.insert("STKPKGID".to_string(), package_id.to_string());
        meta.insert("STKID".to_string(), sticker_id.to_string());
        meta.insert("STKVER".to_string(), version.to_string());
        let entries = meta
            .iter()
            .map(|(k, v)| (ThriftValue::String(k.clone()), ThriftValue::String(v.clone())))
            .collect();
        let fields = vec![
            (1, ThriftValue::String(self.mid.clone())),
            (2, ThriftValue::String(chat_id.to_string())),
            (15, ThriftValue::I32(7)),
            (
                18,
                ThriftValue::Map(
                    line_thrift::CompactType::Binary,
                    line_thrift::CompactType::Binary,
                    entries,
                ),
            ),
        ];
        let body = CompactWriter::write_request(
            "sendMessage",
            &[(1, ThriftValue::I32(seq)), (2, ThriftValue::Struct(fields))],
            1,
        );
        let resp =
            self.transport
                .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("sendSticker HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let msg = Message {
            id: format!("stk-{seq}"),
            from_mid: self.mid.clone(),
            to_mid: chat_id.to_string(),
            content_type: 7,
            content_metadata: meta,
            ..Default::default()
        };
        self.stickers.record_use(package_id, sticker_id, 0);
        self.store.add_message(chat_id, msg.clone(), false)?;
        Ok(msg)
    }

    pub fn set_note_channel_token(&self, token: impl Into<String>) {
        *self.note_channel_token.lock().unwrap() = Some(token.into());
    }

    pub fn set_region_code(&self, region: impl Into<String>) {
        *self.region_code.lock().unwrap() = region.into();
    }

    pub fn db(&self) -> &Arc<InMemoryLocalDb> {
        &self.store
    }

    fn next_seq(&self) -> i32 {
        self.seq.fetch_add(1, Ordering::SeqCst)
    }

    fn require_group_chat(chat_id: &str) -> LineResult<()> {
        if matches!(chat_id.as_bytes().first(), Some(b'm' | b't')) {
            return Err(LineError::new("Square chats are not supported for this operation"));
        }
        if !matches!(chat_id.as_bytes().first(), Some(b'c' | b'C')) {
            return Err(LineError::new("only group chats are supported"));
        }
        Ok(())
    }

    fn note_token(&self) -> LineResult<String> {
        if let Some(tok) = self.note_channel_token.lock().unwrap().clone() {
            return Ok(tok);
        }
        let body = CompactWriter::write_request(
            "issueChannelToken",
            &[(1, ThriftValue::String(NOTE_CHANNEL_ID.to_string()))],
            1,
        );
        let resp = self.transport.post(
            crate::config::CHANNEL_PATH,
            &body,
            &self.device.headers(),
            Some(&self.access_token),
        )?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("issueChannelToken HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let parsed = parse_thrift_reply(&resp.body)?;
        let val = match parsed {
            Some(ThriftValue::Struct(fields)) => fields
                .iter()
                .find(|(id, _)| *id == 5)
                .and_then(|(_, v)| thrift_str(v))
                .ok_or_else(|| LineError::new("issueChannelToken missing channelAccessToken"))?,
            _ => return Err(LineError::new("issueChannelToken invalid reply")),
        };
        *self.note_channel_token.lock().unwrap() = Some(val.clone());
        Ok(val)
    }

    fn row_to_box(&self, row: &LocalChatRow) -> LineResult<MessageBox> {
        let unread = (row.message_count - row.read_message_count).max(0);
        let last = self.store.messages(&row.chat_id, 5, None)?;
        let seen = if unread > 0 {
            row.read_up.clone().unwrap_or_else(|| "0".to_string())
        } else {
            row.last_message_id
                .clone()
                .or_else(|| row.read_up.clone())
                .unwrap_or_else(|| "0".to_string())
        };
        Ok(MessageBox {
            id: row.chat_id.clone(),
            unread_count: unread.to_string(),
            last_seen_message_id: seen,
            last_messages: last,
            archived: row.is_archived,
            last_delivered_message_id: Some(LastDeliveredMessageId {
                delivered_time: row.last_created_time,
                message_id: row.last_message_id.clone(),
            }),
        })
    }

    fn media_kind_from_name(name: &str, as_file: bool) -> MediaKind {
        if as_file {
            return MediaKind::File;
        }
        let ext = name.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
        match ext.as_str() {
            "jpg" | "jpeg" | "png" | "gif" | "webp" | "bmp" | "heic" | "heif" => MediaKind::Image,
            "mp4" | "mov" | "webm" | "mkv" => MediaKind::Video,
            "m4a" | "mp3" | "wav" | "aac" | "ogg" => MediaKind::Audio,
            _ => MediaKind::File,
        }
    }
}

impl<T: Transport> Backend for AndroidBackend<T> {
    fn platform(&self) -> &str {
        "android"
    }

    fn mid(&self) -> &str {
        &self.mid
    }

    fn profile(&self) -> BTreeMap<String, Value> {
        self.local_store.profile()
    }

    fn capabilities(&self) -> BackendCapabilities {
        BackendCapabilities {
            e2ee_enabled: true,
            box_unread_counts: true,
            box_last_messages: true,
            unread_unsupported_reason: None,
            chat_list_supported: true,
            history_supported: true,
            history_unsupported_reason: None,
            read_ranges_once: true,
            media_send_supported: true,
            square_mentions_supported: false,
        }
    }

    fn all_contact_ids(&self) -> LineResult<Vec<String>> {
        Ok(self.local_store.all_contact_ids())
    }

    fn contacts(&self, mids: &[String], _force: bool) -> LineResult<BTreeMap<String, Contact>> {
        let mut out = BTreeMap::new();
        for m in mids {
            if let Some(c) = self.local_store.contact(m) {
                out.insert(m.clone(), c);
            }
        }
        Ok(out)
    }

    fn all_chat_mids(&self, _include_invited: bool) -> LineResult<Vec<String>> {
        let mut mids: Vec<String> = self
            .local_store
            .all_groups()
            .into_iter()
            .map(|g| g.chat_mid)
            .collect();
        for r in self.store.chats()? {
            if !mids.contains(&r.chat_id) {
                mids.push(r.chat_id);
            }
        }
        Ok(mids)
    }

    fn groups(&self, chat_mids: &[String], _force: bool) -> LineResult<BTreeMap<String, Group>> {
        let mut out = BTreeMap::new();
        for m in chat_mids {
            if let Some(g) = self.local_store.group(m) {
                out.insert(m.clone(), g);
            }
        }
        Ok(out)
    }

    fn message_boxes(&self) -> LineResult<Vec<MessageBox>> {
        let mut out = Vec::new();
        for r in self.store.chats()? {
            if !r.is_archived {
                out.push(self.row_to_box(&r)?);
            }
        }
        Ok(out)
    }

    fn message_box(&self, chat_id: &str) -> LineResult<Option<MessageBox>> {
        match self.store.chat(chat_id)? {
            Some(row) => Ok(Some(self.row_to_box(&row)?)),
            None => Ok(None),
        }
    }

    fn recent_messages(&self, chat_id: &str) -> LineResult<Vec<Message>> {
        self.store.messages(chat_id, 50, None)
    }

    fn previous_messages(
        &self,
        chat_id: &str,
        anchor: &Message,
        count: usize,
    ) -> LineResult<Vec<Message>> {
        self.store
            .messages(chat_id, count, Some((anchor.created_time, &anchor.id)))
    }

    fn read_ranges(&self, chat_id: &str) -> LineResult<ReadRanges> {
        Ok(self.local_store.read_ranges(chat_id).unwrap_or_default())
    }

    fn send_chat_checked(&self, chat_id: &str, message_id: &str) -> LineResult<()> {
        let seq = self.next_seq();
        let body = CompactWriter::write_request(
            "sendChatChecked",
            &[
                (1, ThriftValue::I32(seq)),
                (2, ThriftValue::String(chat_id.to_string())),
                (3, ThriftValue::String(message_id.to_string())),
            ],
            1,
        );
        let _ = self
            .transport
            .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token));
        self.store.mark_read(chat_id, message_id)
    }

    fn send_text(
        &self,
        chat_id: &str,
        text: &str,
        metadata: Option<&BTreeMap<String, String>>,
        reply_to: Option<&str>,
    ) -> LineResult<Message> {
        let mut msg = Message {
            from_mid: self.mid.clone(),
            to_mid: chat_id.to_string(),
            content_type: 0,
            text: Some(text.to_string()),
            content_metadata: metadata.cloned().unwrap_or_default(),
            related_message_id: reply_to.map(|s| s.to_string()),
            message_relation_type: reply_to.map(|_| 3),
            ..Default::default()
        };

        let kind = compact::classify(&msg).map_err(|e| LineError::new(e.to_string()))?;
        let seq = self.next_seq();
        let (path, body) = match kind {
            x if x == TEXT_V2 as i32 => {
                let b = compact::text_v2_body(seq, chat_id, text, metadata)
                    .map_err(|e| LineError::new(e.to_string()))?;
                (PATH_PLAIN, b)
            }
            x if x == E2EE_TEXT_V1 as i32 => {
                let ver = compact::e2ee_version(metadata).unwrap_or(2);
                if let Some(chunks) = self.encrypt_text_chunks(chat_id, text, ver) {
                    let b = compact::e2ee_body(E2EE_TEXT_V1, seq, chat_id, metadata, &chunks)
                        .map_err(|e| LineError::new(e.to_string()))?;
                    (PATH_E2EE, b)
                } else {
                    let b = compact::text_v2_body(seq, chat_id, text, None)
                        .map_err(|e| LineError::new(e.to_string()))?;
                    (PATH_PLAIN, b)
                }
            }
            NOT_COMPACT => {
                let mut fields = vec![
                    (1, ThriftValue::String(msg.from_mid.clone())),
                    (2, ThriftValue::String(msg.to_mid.clone())),
                    (10, ThriftValue::String(text.to_string())),
                    (15, ThriftValue::I32(0)),
                ];
                if let Some(r) = reply_to {
                    fields.push((21, ThriftValue::String(r.to_string())));
                    fields.push((22, ThriftValue::I32(3)));
                }
                let b = CompactWriter::write_request(
                    "sendMessage",
                    &[(1, ThriftValue::I32(seq)), (2, ThriftValue::Struct(fields))],
                    1,
                );
                (TALK_PATH, b)
            }
            _ => (PATH_E2EE, Vec::new()),
        };

        let mut headers = self.device.headers();
        if path == PATH_PLAIN || path == PATH_E2EE {
            headers.insert("x-lai".to_string(), seq.to_string());
        }

        let resp = self
            .transport
            .post(path, &body, &headers, Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("HTTP {}", resp.status),
                resp.status as i64,
            ));
        }

        if path == PATH_PLAIN || path == PATH_E2EE {
            match compact::parse_reply(&resp.body).map_err(|e| LineError::new(e.to_string()))? {
                CompactReply::Ok { id, created_time } => {
                    msg.id = id;
                    msg.created_time = created_time;
                }
                CompactReply::Err { code } => {
                    let need_login = matches!(code, 1 | 7 | 8);
                    return Err(LineError {
                        message: format!("TalkException code {code}"),
                        code: Some(code as i64),
                        need_login,
                    });
                }
            }
        } else {
            if let Ok(Some(ThriftValue::Struct(fields))) = parse_thrift_reply(&resp.body) {
                if let Some((_, v)) = fields.iter().find(|(id, _)| *id == 4) {
                    if let Some(id) = thrift_str(v) {
                        msg.id = id;
                    }
                }
                if let Some((_, ThriftValue::I64(ct))) = fields.iter().find(|(id, _)| *id == 5) {
                    msg.created_time = *ct;
                }
            }
            if msg.id.is_empty() {
                msg.id = format!("local-{seq}");
            }
        }

        self.store.add_message(chat_id, msg.clone(), false)?;
        Ok(msg)
    }

    fn unsend(&self, message_id: &str) -> LineResult<()> {
        let seq = self.next_seq();
        let body = CompactWriter::write_request(
            "unsendMessage",
            &[
                (1, ThriftValue::I32(seq)),
                (2, ThriftValue::String(message_id.to_string())),
            ],
            1,
        );
        let resp = self
            .transport
            .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("unsend HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        Ok(())
    }

    fn react(&self, chat_id: &str, message_id: &str, reaction: Option<&str>) -> LineResult<()> {
        if matches!(chat_id.as_bytes().first(), Some(b'm' | b't')) {
            return Err(LineError::new("reactions are not supported on Square chats"));
        }
        let sid: i64 = message_id
            .parse()
            .map_err(|_| LineError::new(format!("invalid server message id: {message_id}")))?;
        if sid == -1 || sid == 0 {
            return Err(LineError::new(format!("invalid server message id: {message_id}")));
        }
        let seq = self.next_seq();
        let body = match reaction.filter(|s| !s.is_empty()) {
            Some(r) => {
                let code = predefined_reaction_code(r)
                    .ok_or_else(|| LineError::new(format!("unsupported reaction: {r}")))?;
                CompactWriter::write_request(
                    "react",
                    &[(
                        1,
                        ThriftValue::Struct(vec![
                            (1, ThriftValue::I32(seq)),
                            (2, ThriftValue::I64(sid)),
                            (3, ThriftValue::Struct(vec![(1, ThriftValue::I32(code))])),
                        ]),
                    )],
                    1,
                )
            }
            None => CompactWriter::write_request(
                "cancelReaction",
                &[(
                    1,
                    ThriftValue::Struct(vec![(1, ThriftValue::I32(seq)), (2, ThriftValue::I64(sid))]),
                )],
                1,
            ),
        };
        let resp = self
            .transport
            .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("react HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        match reaction.filter(|s| !s.is_empty()) {
            Some(r) => self.store.put_reaction(sid, &self.mid, chat_id, r, 0),
            None => self.store.delete_reaction(sid, &self.mid),
        }
        Ok(())
    }

    fn forward_message(
        &self,
        from_chat_id: &str,
        message: &Message,
        to_chat_id: &str,
    ) -> LineResult<Message> {
        if matches!(from_chat_id.as_bytes().first(), Some(b'm' | b't'))
            || matches!(to_chat_id.as_bytes().first(), Some(b'm' | b't'))
        {
            return Err(LineError::new(
                "forwarding to or from Square chats is not supported",
            ));
        }
        let sid: i64 = message
            .id
            .parse()
            .map_err(|_| LineError::new(format!("invalid source message id: {}", message.id)))?;
        if sid <= 0 {
            return Err(LineError::new(format!("invalid source message id: {}", message.id)));
        }
        match message.content_type {
            0 => {
                let text = message
                    .text
                    .as_deref()
                    .ok_or_else(|| LineError::new("cannot forward empty text message"))?;
                let seq = self.next_seq();
                let fields = vec![
                    (1, ThriftValue::String(self.mid.clone())),
                    (2, ThriftValue::String(to_chat_id.to_string())),
                    (10, ThriftValue::String(text.to_string())),
                    (15, ThriftValue::I32(0)),
                    (21, ThriftValue::String(message.id.clone())),
                    (22, ThriftValue::I32(0)),
                    (24, ThriftValue::I32(1)),
                ];
                let body = CompactWriter::write_request(
                    "sendMessage",
                    &[(1, ThriftValue::I32(seq)), (2, ThriftValue::Struct(fields))],
                    1,
                );
                let resp = self.transport.post(
                    TALK_PATH,
                    &body,
                    &self.device.headers(),
                    Some(&self.access_token),
                )?;
                if resp.status >= 400 {
                    return Err(LineError::with_code(
                        format!("forward HTTP {}", resp.status),
                        resp.status as i64,
                    ));
                }
                let out = Message {
                    id: format!("fwd-{seq}"),
                    from_mid: self.mid.clone(),
                    to_mid: to_chat_id.to_string(),
                    content_type: 0,
                    text: Some(text.to_string()),
                    related_message_id: Some(message.id.clone()),
                    message_relation_type: Some(0),
                    ..Default::default()
                };
                self.store.add_message(to_chat_id, out.clone(), false)?;
                Ok(out)
            }
            1 | 2 | 14 => {
                let seq = self.next_seq();
                let kind = match message.content_type {
                    1 => MediaKind::Image,
                    2 => MediaKind::Video,
                    _ => MediaKind::File,
                };
                let src_oid = message
                    .content_metadata
                    .get("OID")
                    .map(String::as_str)
                    .unwrap_or(message.id.as_str());
                let sid = kind.v2_sid();
                let path = format!("/oa/r/talk/{sid}/reqid-{seq}/copy.obs");
                let payload = obs_copy_payload(src_oid, sid, &format!("fwd-{seq}"), sid);
                let body = serde_json::to_vec(&payload).map_err(|e| LineError::new(e.to_string()))?;
                let resp = self.transport.post(
                    &path,
                    &body,
                    &self.device.headers(),
                    Some(&self.access_token),
                )?;
                if resp.status >= 400 {
                    return Err(LineError::with_code(
                        format!("forward media HTTP {}", resp.status),
                        resp.status as i64,
                    ));
                }
                let out = Message {
                    id: resp
                        .headers
                        .get("x-obs-oid")
                        .cloned()
                        .unwrap_or_else(|| format!("fwd-{seq}")),
                    from_mid: self.mid.clone(),
                    to_mid: to_chat_id.to_string(),
                    content_type: message.content_type,
                    content_metadata: message.content_metadata.clone(),
                    related_message_id: Some(message.id.clone()),
                    message_relation_type: Some(0),
                    ..Default::default()
                };
                self.store.add_message(to_chat_id, out.clone(), false)?;
                Ok(out)
            }
            7 => Err(LineError::new(
                "forwarding sticker messages is not supported on LINE for Android",
            )),
            _ => Err(LineError::new(format!(
                "forwarding content type {} is not supported",
                message.content_type
            ))),
        }
    }

    fn get_announcements(&self, chat_id: &str) -> LineResult<Vec<Value>> {
        Self::require_group_chat(chat_id)?;
        let body = CompactWriter::write_request(
            "getChatRoomAnnouncements",
            &[(2, ThriftValue::String(chat_id.to_string()))],
            1,
        );
        let resp = self
            .transport
            .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("getChatRoomAnnouncements HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let parsed = match parse_thrift_reply(&resp.body) {
            Ok(v) => v,
            Err(e) if matches!(e.code, Some(0 | 5 | 9 | 10)) => return Ok(Vec::new()),
            Err(_) => return Ok(serde_json::from_slice(&resp.body).unwrap_or_default()),
        };
        let Some(ThriftValue::List(_, list)) = parsed else {
            return Ok(Vec::new());
        };
        let mut items = Vec::new();
        for entry in list {
            let ThriftValue::Struct(fields) = entry else {
                continue;
            };
            let seq = fields
                .iter()
                .find(|(id, _)| *id == 1)
                .and_then(|(_, v)| match v {
                    ThriftValue::I64(n) => Some(*n),
                    _ => None,
                })
                .unwrap_or(0);
            let a_type = match fields.iter().find(|(id, _)| *id == 2).and_then(|(_, v)| match v {
                ThriftValue::I32(n) => Some(*n),
                _ => None,
            }) {
                Some(0) => "MESSAGE",
                Some(1) => "NOTE",
                Some(2) => "CHANNEL",
                _ => "UNKNOWN",
            };
            let text = fields
                .iter()
                .find(|(id, _)| *id == 3)
                .and_then(|(_, v)| match v {
                    ThriftValue::Struct(c) => c.iter().find(|(cid, _)| *cid == 2).and_then(|(_, tv)| thrift_str(tv)),
                    _ => None,
                })
                .unwrap_or_default();
            let created_time = fields
                .iter()
                .find(|(id, _)| *id == 5)
                .and_then(|(_, v)| match v {
                    ThriftValue::I64(n) => Some(*n),
                    _ => None,
                })
                .unwrap_or(0);
            items.push(json!({
                "seq": seq,
                "type": a_type,
                "text": text,
                "created_time": created_time,
            }));
        }
        items.sort_by(|a, b| b["seq"].as_i64().cmp(&a["seq"].as_i64()));
        items.truncate(5);
        Ok(items)
    }

    fn get_notes(&self, chat_id: &str, limit: usize) -> LineResult<Value> {
        Self::require_group_chat(chat_id)?;
        let ctoken = self.note_token()?;
        let region = self.region_code.lock().unwrap().clone();
        notes::get_group_notes(
            self.transport.as_ref(),
            &self.device.config,
            &self.device,
            &self.mid,
            &self.access_token,
            &ctoken,
            &region,
            chat_id,
            limit,
        )
    }

    fn get_note_comments(&self, chat_id: &str, post_id: &str, limit: usize) -> LineResult<Value> {
        Self::require_group_chat(chat_id)?;
        let ctoken = self.note_token()?;
        let region = self.region_code.lock().unwrap().clone();
        notes::get_group_note_comments(
            self.transport.as_ref(),
            &self.device.config,
            &self.device,
            &self.mid,
            &self.access_token,
            &ctoken,
            &region,
            chat_id,
            post_id,
            limit,
        )
    }

    fn comment_note(&self, chat_id: &str, post_id: &str, text: &str) -> LineResult<Value> {
        Self::require_group_chat(chat_id)?;
        let ctoken = self.note_token()?;
        let region = self.region_code.lock().unwrap().clone();
        notes::comment_group_note(
            self.transport.as_ref(),
            &self.device.config,
            &self.device,
            &self.mid,
            &self.access_token,
            &ctoken,
            &region,
            chat_id,
            post_id,
            text,
        )
    }

    fn send_media(
        &self,
        chat_id: &str,
        data: &[u8],
        name: &str,
        as_file: bool,
    ) -> LineResult<Value> {
        let kind = Self::media_kind_from_name(name, as_file);
        let is_square = matches!(chat_id.as_bytes().first(), Some(b'm' | b't'));
        let seq = self.next_seq();
        let path = obs_upload_path(kind, false, is_square, &seq.to_string());
        let mut headers = self.device.headers();
        if let Some(mime) = name.rsplit('.').next().and_then(mime_from_extension) {
            headers.insert("content-type".to_string(), mime.to_string());
        }
        headers.insert("x-lai".to_string(), seq.to_string());
        let resp = self
            .transport
            .post(&path, data, &headers, Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("upload HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let oid = resp
            .headers
            .get("x-obs-oid")
            .cloned()
            .unwrap_or_else(|| format!("oid-{seq}"));
        let ct = match kind {
            MediaKind::Image => 1,
            MediaKind::Video => 2,
            MediaKind::Audio => 3,
            MediaKind::File => 14,
        };
        let mut meta = BTreeMap::new();
        meta.insert("OID".to_string(), oid.clone());
        meta.insert("FILE_SIZE".to_string(), data.len().to_string());
        meta.insert("FILE_NAME".to_string(), name.to_string());
        let msg = Message {
            id: oid.clone(),
            from_mid: self.mid.clone(),
            to_mid: chat_id.to_string(),
            content_type: ct,
            content_metadata: meta,
            ..Default::default()
        };
        self.store.add_message(chat_id, msg, false)?;
        Ok(json!({
            "id": oid,
            "flow": 1,
            "content_type": ct,
            "name": name,
            "size": data.len(),
            "path": path,
        }))
    }

    fn send_image_group(&self, chat_id: &str, items: &[Vec<u8>]) -> LineResult<Vec<Value>> {
        let mut out = Vec::with_capacity(items.len());
        for (i, data) in items.iter().enumerate() {
            out.push(self.send_media(chat_id, data, &format!("image_{i}.jpg"), false)?);
        }
        Ok(out)
    }

    fn is_e2ee_chat(&self, chat_id: &str) -> bool {
        if self.plain_chats.lock().unwrap().contains(chat_id) {
            return false;
        }
        let state = self.e2ee.lock().unwrap();
        if state.own_key_dropped {
            return false;
        }
        state.public_keys.contains_key(chat_id) || state.group_keys.contains_key(chat_id)
    }

    fn download_media(&self, message: &Message, preview: bool) -> LineResult<DownloadedMedia> {
        let oid = message
            .content_metadata
            .get("OID")
            .map(String::as_str)
            .unwrap_or(message.id.as_str());
        let kind = match message.content_type {
            1 => MediaKind::Image,
            2 => MediaKind::Video,
            3 => MediaKind::Audio,
            _ => MediaKind::File,
        };
        let is_v2 = message.content_metadata.contains_key("ENC_KM");
        let path = if preview {
            obs_preview_path(kind, oid, is_v2)
                .ok_or_else(|| LineError::new("preview is not available for this media type"))?
        } else if is_v2 {
            let sid = message
                .content_metadata
                .get("SID")
                .map(String::as_str)
                .unwrap_or_else(|| kind.v2_sid());
            format!("/r/talk/{sid}/{oid}")
        } else {
            format!("/r/talk/m/{oid}")
        };
        let resp = self
            .transport
            .get(&path, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("download HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let data = if is_v2 {
            let km = message.content_metadata.get("ENC_KM").unwrap();
            crate::media_crypto::decrypt_media_v2(&resp.body, km, kind == MediaKind::Video && !preview)
                .map_err(LineError::new)?
        } else {
            resp.body
        };
        let mime = resp.headers.get("content-type").cloned();
        Ok(DownloadedMedia { data, mime })
    }

    fn send_sticker(
        &self,
        chat_id: &str,
        package_id: &str,
        sticker_id: &str,
        version: &str,
    ) -> LineResult<Message> {
        AndroidBackend::send_sticker(self, chat_id, package_id, sticker_id, version)
    }
}

impl<T: Transport> AndroidBackend<T> {
    pub fn negotiate_1to1(&self, peer_mid: &str) -> LineResult<Option<(i32, [u8; 32])>> {
        let body = CompactWriter::write_request(
            "negotiateE2EEPublicKey",
            &[(1, ThriftValue::String(peer_mid.to_string()))],
            1,
        );
        let resp =
            self.transport
                .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("negotiateE2EEPublicKey HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let parsed = parse_thrift_reply(&resp.body)?;
        let Some(ThriftValue::Struct(res_fields)) = parsed else {
            return Ok(None);
        };
        let Some((_, ThriftValue::Struct(pk_fields))) = res_fields.iter().find(|(id, _)| *id == 2) else {
            return Ok(None);
        };
        let key_id = pk_fields
            .iter()
            .find(|(id, _)| *id == 2)
            .and_then(|(_, v)| match v {
                ThriftValue::I32(i) => Some(*i),
                _ => None,
            });
        let key_data = pk_fields
            .iter()
            .find(|(id, _)| *id == 4)
            .and_then(|(_, v)| match v {
                ThriftValue::Binary(b) if b.len() == 32 => {
                    let mut arr = [0u8; 32];
                    arr.copy_from_slice(b);
                    Some(arr)
                }
                _ => None,
            });
        if let (Some(kid), Some(data)) = (key_id, key_data) {
            self.e2ee
                .lock()
                .unwrap()
                .public_keys
                .entry(peer_mid.to_string())
                .or_default()
                .insert(kid, data);
            return Ok(Some((kid, data)));
        }
        Ok(None)
    }

    pub fn send_text_with_e2ee_retry(&self, chat_id: &str, text: &str) -> LineResult<Message> {
        let seq = self.next_seq();
        let mut meta = BTreeMap::new();
        meta.insert("e2eeVersion".to_string(), "2".to_string());
        let mut use_e2ee = true;
        for attempt in 0..3 {
            let (path, body) = if use_e2ee {
                let chunks = self.encrypt_text_chunks(chat_id, text, 2).ok_or_else(|| {
                    LineError::new("E2EE key missing for chat; refusing silent plaintext fallback")
                })?;
                let b = compact::e2ee_body(E2EE_TEXT_V1, seq, chat_id, Some(&meta), &chunks)
                    .map_err(|e| LineError::new(e.to_string()))?;
                (PATH_E2EE, b)
            } else {
                let b = compact::text_v2_body(seq, chat_id, text, None)
                    .map_err(|e| LineError::new(e.to_string()))?;
                (PATH_PLAIN, b)
            };
            let mut headers = self.device.headers();
            headers.insert("x-lai".to_string(), seq.to_string());
            let resp =
                self.transport
                    .post(path, &body, &headers, Some(&self.access_token))?;
            if resp.status >= 400 {
                return Err(LineError::with_code(
                    format!("HTTP {}", resp.status),
                    resp.status as i64,
                ));
            }
            match compact::parse_reply(&resp.body).map_err(|e| LineError::new(e.to_string()))? {
                CompactReply::Ok { id, created_time } => {
                    let msg = Message {
                        id,
                        from_mid: self.mid.clone(),
                        to_mid: chat_id.to_string(),
                        content_type: 0,
                        text: Some(text.to_string()),
                        content_metadata: if use_e2ee { meta } else { BTreeMap::new() },
                        created_time,
                        ..Default::default()
                    };
                    self.store.add_message(chat_id, msg.clone(), false)?;
                    return Ok(msg);
                }
                CompactReply::Err { code } => {
                    if attempt == 2 {
                        return Err(LineError::with_code(
                            format!("TalkException code {code}"),
                            code as i64,
                        ));
                    }
                    match code {
                        82 | 84 | 86 | 88 | 90 => {
                            let has_own = self.e2ee.lock().unwrap().latest_my_key_id().is_some();
                            if code == 82 && !has_own {
                                return Err(LineError::with_code(
                                    "TalkException code 82 without own key",
                                    82,
                                ));
                            }
                            let _ = self.negotiate_1to1(chat_id);
                        }
                        87 | 89 => {
                            let mut s = self.settings.lock().unwrap();
                            s.e2ee_enable = false;
                            s.media_flow_map.clear();
                            use_e2ee = false;
                        }
                        98 | 100 => {
                            self.plain_chats.lock().unwrap().insert(chat_id.to_string());
                            use_e2ee = false;
                        }
                        99 => {
                            let _ = self.negotiate_1to1(chat_id);
                        }
                        83 => {
                            self.e2ee.lock().unwrap().drop_own_key();
                            return Err(LineError::with_code("TalkException code 83", 83));
                        }
                        _ => {
                            return Err(LineError {
                                message: format!("TalkException code {code}"),
                                code: Some(code as i64),
                                need_login: matches!(code, 1 | 7 | 8),
                            });
                        }
                    }
                }
            }
        }
        Err(LineError::new("E2EE retry attempts exhausted"))
    }

    pub fn send_media_with_flow(
        &self,
        chat_id: &str,
        data: &[u8],
        name: &str,
        as_file: bool,
        v2_flow: bool,
        cached_oid: Option<&str>,
    ) -> LineResult<Value> {
        let kind = Self::media_kind_from_name(name, as_file);
        let sid = kind.v2_sid();
        let seq = self.next_seq();
        if let Some(src_oid) = cached_oid {
            let path = format!("/oa/r/talk/{sid}/reqid-{seq}/copy.obs");
            let payload = obs_copy_payload(src_oid, sid, &format!("copy-{seq}"), sid);
            let body = serde_json::to_vec(&payload).map_err(|e| LineError::new(e.to_string()))?;
            let resp = self
                .transport
                .post(&path, &body, &self.device.headers(), Some(&self.access_token))?;
            if resp.status < 400 {
                let oid = resp
                    .headers
                    .get("x-obs-oid")
                    .cloned()
                    .unwrap_or_else(|| format!("copy-{seq}"));
                return Ok(json!({
                    "id": oid,
                    "flow": if v2_flow { 2 } else { 1 },
                    "copied": true,
                    "path": path,
                }));
            }
        }
        if !v2_flow {
            return self.send_media(chat_id, data, name, as_file);
        }
        let key_bytes = crate::e2ee::random_bytes::<32>();
        let km_b64 = crate::media_crypto::derive_media_key_material(&key_bytes);
        let is_video = kind == MediaKind::Video;
        let ct = crate::media_crypto::encrypt_media_v2(data, &km_b64, is_video)
            .map_err(LineError::new)?;
        let hash_bytes = crate::media_crypto::android_chunk_hashes(&ct);
        let is_square = matches!(chat_id.as_bytes().first(), Some(b'm' | b't'));
        let path = obs_upload_path(kind, true, is_square, &seq.to_string());
        let mut headers = self.device.headers();
        headers.insert("x-lai".to_string(), seq.to_string());
        let obs_params = json!({
            "ver": "2.0",
            "name": name,
            "oid": format!("reqid-{seq}"),
            "size": ct.len(),
            "type": match kind {
                MediaKind::Image => "image",
                MediaKind::Video => "video",
                MediaKind::Audio => "audio",
                MediaKind::File => "file",
            }
        });
        use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
        headers.insert(
            "x-obs-params".to_string(),
            BASE64.encode(obs_params.to_string().as_bytes()),
        );
        let resp = self
            .transport
            .post(&path, &ct, &headers, Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("upload v2 HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let oid = resp
            .headers
            .get("x-obs-oid")
            .cloned()
            .ok_or_else(|| LineError::new("OBS upload missing x-obs-oid"))?;

        if is_video {
            let hash_path = format!("/r/talk/emv/{oid}__ud-hash");
            let _ = self.transport.post(
                &hash_path,
                &hash_bytes,
                &self.device.headers(),
                Some(&self.access_token),
            );
        }

        let ct_id = match kind {
            MediaKind::Image => 1,
            MediaKind::Video => 2,
            MediaKind::Audio => 3,
            MediaKind::File => 14,
        };
        let mut meta = BTreeMap::new();
        meta.insert("OID".to_string(), oid.clone());
        meta.insert("SID".to_string(), sid.to_string());
        meta.insert("FILE_SIZE".to_string(), data.len().to_string());
        meta.insert("ENC_KM".to_string(), km_b64.clone());
        let msg_fields = vec![
            (1, ThriftValue::String(self.mid.clone())),
            (2, ThriftValue::String(chat_id.to_string())),
            (15, ThriftValue::I32(ct_id)),
            (
                18,
                ThriftValue::Map(
                    CompactType::Binary,
                    CompactType::Binary,
                    meta.iter()
                        .map(|(k, v)| (ThriftValue::String(k.clone()), ThriftValue::String(v.clone())))
                        .collect(),
                ),
            ),
        ];
        let send_body = CompactWriter::write_request(
            "sendMessage",
            &[(1, ThriftValue::I32(seq)), (2, ThriftValue::Struct(msg_fields))],
            1,
        );
        let _ = self.transport.post(
            TALK_PATH,
            &send_body,
            &self.device.headers(),
            Some(&self.access_token),
        );
        let local_msg = Message {
            id: oid.clone(),
            from_mid: self.mid.clone(),
            to_mid: chat_id.to_string(),
            content_type: ct_id,
            content_metadata: meta,
            ..Default::default()
        };
        self.store.add_message(chat_id, local_msg, false)?;

        Ok(json!({
            "id": oid,
            "flow": 2,
            "sid": sid,
            "chunks": hash_bytes.len() / 32,
            "path": path,
            "key_material": km_b64,
        }))
    }
}

impl<T: Transport> AndroidBackend<T> {
    pub fn get_last_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
    ) -> LineResult<Option<Value>> {
        let body = CompactWriter::write_request(
            "getLastE2EEGroupSharedKey",
            &[
                (1, ThriftValue::I32(key_version)),
                (2, ThriftValue::String(chat_mid.to_string())),
            ],
            1,
        );
        let resp =
            self.transport
                .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("getLastE2EEGroupSharedKey HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        match parse_thrift_reply(&resp.body) {
            Ok(Some(v)) => Ok(Some(crate::structs::convert_struct(&v, "E2EEGroupSharedKey"))),
            Ok(None) => Ok(None),
            Err(e) if e.code == Some(5) => Ok(None),
            Err(e) => Err(e),
        }
    }

    pub fn register_group_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        members: &[String],
        key_ids: &[i32],
        encrypted_keys: &[Vec<u8>],
    ) -> LineResult<Option<Value>> {
        let body = CompactWriter::write_request(
            "registerE2EEGroupKey",
            &[
                (1, ThriftValue::I32(key_version)),
                (2, ThriftValue::String(chat_mid.to_string())),
                (
                    3,
                    ThriftValue::List(
                        CompactType::Binary,
                        members.iter().map(|m| ThriftValue::String(m.clone())).collect(),
                    ),
                ),
                (
                    4,
                    ThriftValue::List(
                        CompactType::I32,
                        key_ids.iter().map(|&id| ThriftValue::I32(id)).collect(),
                    ),
                ),
                (
                    5,
                    ThriftValue::List(
                        CompactType::Binary,
                        encrypted_keys
                            .iter()
                            .map(|k| ThriftValue::Binary(k.clone()))
                            .collect(),
                    ),
                ),
            ],
            1,
        );
        let resp =
            self.transport
                .post(TALK_PATH, &body, &self.device.headers(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("registerE2EEGroupKey HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        match parse_thrift_reply(&resp.body) {
            Ok(Some(v)) => Ok(Some(crate::structs::convert_struct(&v, "E2EEGroupSharedKey"))),
            Ok(None) => Ok(None),
            Err(e) => Err(e),
        }
    }
}
