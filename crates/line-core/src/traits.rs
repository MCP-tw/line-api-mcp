use crate::error::{LineError, LineResult};
use crate::types::{
    BackendCapabilities, Contact, DownloadedMedia, Group, LocalChatRow, Message, MessageBox,
    ReadRanges,
};
use std::collections::BTreeMap;

/// Identity and protocol policy for a native LINE app variant (`src/native/device.py::Device`).
pub trait Device: Send + Sync {
    fn name(&self) -> &str;
    fn label(&self) -> String;
    fn device_type(&self) -> &str;
    fn host(&self) -> String;

    fn talk_path(&self) -> &str {
        "/S4"
    }
    fn auth_path(&self) -> &str {
        "/RS4"
    }
    fn sync_path(&self) -> &str {
        "/SYNC4"
    }
    fn token_refresh_path(&self) -> &str {
        "/EXT/auth/tokenrefresh/v1"
    }
    fn sqr_path(&self) -> &str {
        "/acct/lgn/sq/v1"
    }
    fn sqr_lp_path(&self) -> &str {
        "/acct/lp/lgn/sq/v1"
    }

    fn thrift_seqid(&self) -> i32 {
        0
    }
    fn send_saved_certificate(&self) -> bool {
        false
    }
    fn auto_login_required(&self) -> Option<bool> {
        Some(true)
    }
    fn honor_retry_after(&self) -> bool {
        false
    }
    fn honor_x_lc(&self) -> bool {
        false
    }
    fn honor_next_access(&self) -> bool {
        true
    }
    fn honor_refresh_required(&self) -> bool {
        false
    }
    fn keychain_strict(&self) -> bool {
        false
    }
    fn pin_poll_timeout_secs(&self) -> Option<u64> {
        None
    }

    fn app_name(&self) -> String;
    fn user_agent(&self) -> String;
    fn headers(&self) -> BTreeMap<String, String>;
    fn system_name(&self) -> String;
    fn model_name(&self) -> String;
}

/// Abstract HTTP/Thrift transport used by native platform clients.
pub trait Transport: Send + Sync {
    fn post(
        &self,
        path: &str,
        body: &[u8],
        extra_headers: &BTreeMap<String, String>,
        access_token: Option<&str>,
    ) -> LineResult<TransportResponse>;

    fn get(
        &self,
        path: &str,
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        Err(LineError::new(format!("GET {path} is not supported by this transport")))
    }
}

#[derive(Debug, Clone)]
pub struct TransportResponse {
    pub status: u16,
    pub headers: BTreeMap<String, String>,
    pub body: Vec<u8>,
}

/// Abstract local message & chat database (mirrors `src/android/local_db.py`).
pub trait MessageStore: Send + Sync {
    fn chats(&self) -> LineResult<Vec<LocalChatRow>>;
    fn chat(&self, chat_id: &str) -> LineResult<Option<LocalChatRow>>;
    fn upsert_chat(&self, row: LocalChatRow) -> LineResult<()>;
    fn messages(
        &self,
        chat_id: &str,
        limit: usize,
        before: Option<(i64, &str)>,
    ) -> LineResult<Vec<Message>>;
    fn add_message(&self, chat_id: &str, message: Message, count_unread: bool) -> LineResult<()>;
    fn mark_read(&self, chat_id: &str, read_up: &str) -> LineResult<()>;
    fn local_revision(&self) -> LineResult<i64>;
    fn set_local_revision(&self, rev: i64) -> LineResult<()>;
}

/// Low-level calls of one logged-in platform session (`src/account/backend.py::Backend`).
pub trait Backend: Send + Sync {
    fn platform(&self) -> &str;
    fn mid(&self) -> &str;
    fn profile(&self) -> BTreeMap<String, serde_json::Value>;
    fn capabilities(&self) -> BackendCapabilities {
        BackendCapabilities::default()
    }

    // ── lists ──
    fn all_contact_ids(&self) -> LineResult<Vec<String>>;
    fn contacts(&self, mids: &[String], force: bool) -> LineResult<BTreeMap<String, Contact>>;
    fn group_member_contacts(&self, mids: &[String]) -> LineResult<BTreeMap<String, Contact>> {
        self.contacts(mids, false)
    }
    fn all_chat_mids(&self, include_invited: bool) -> LineResult<Vec<String>>;
    fn groups(&self, chat_mids: &[String], force: bool) -> LineResult<BTreeMap<String, Group>>;
    fn message_boxes(&self) -> LineResult<Vec<MessageBox>>;
    fn message_box(&self, _chat_id: &str) -> LineResult<Option<MessageBox>> {
        Ok(None)
    }

    // ── messages ──
    fn recent_messages(&self, chat_id: &str) -> LineResult<Vec<Message>>;
    fn previous_messages(&self, chat_id: &str, anchor: &Message, count: usize) -> LineResult<Vec<Message>>;
    fn read_ranges(&self, chat_id: &str) -> LineResult<ReadRanges>;
    fn send_chat_checked(&self, chat_id: &str, message_id: &str) -> LineResult<()>;
    fn send_text(
        &self,
        chat_id: &str,
        text: &str,
        metadata: Option<&BTreeMap<String, String>>,
        reply_to: Option<&str>,
    ) -> LineResult<Message>;
    fn is_e2ee_chat(&self, _chat_id: &str) -> bool {
        false
    }
    fn unsend(&self, message_id: &str) -> LineResult<()>;
    fn unsend_time_limit_ms(&self) -> i64 {
        24 * 60 * 60 * 1000
    }
    fn react(&self, _chat_id: &str, _message_id: &str, _reaction: Option<&str>) -> LineResult<()> {
        Err(LineError::new(
            "message reactions are only supported on LINE for Android",
        ))
    }

    fn forward_message(
        &self,
        _from_chat_id: &str,
        _message: &Message,
        _to_chat_id: &str,
    ) -> LineResult<Message> {
        Err(LineError::new(
            "forwarding messages is only supported on LINE for Android",
        ))
    }

    fn get_announcements(&self, _chat_id: &str) -> LineResult<Vec<serde_json::Value>> {
        Err(LineError::new(
            "reading group announcements is only supported on LINE for Android",
        ))
    }

    fn get_notes(&self, _chat_id: &str, _limit: usize) -> LineResult<serde_json::Value> {
        Err(LineError::new(
            "reading group notes is only supported on LINE for Android",
        ))
    }

    fn get_note_comments(
        &self,
        _chat_id: &str,
        _post_id: &str,
        _limit: usize,
    ) -> LineResult<serde_json::Value> {
        Err(LineError::new(
            "reading group note comments is only supported on LINE for Android",
        ))
    }

    fn comment_note(
        &self,
        _chat_id: &str,
        _post_id: &str,
        _text: &str,
    ) -> LineResult<serde_json::Value> {
        Err(LineError::new(
            "commenting on group notes is only supported on LINE for Android",
        ))
    }

    fn send_media(
        &self,
        _chat_id: &str,
        _data: &[u8],
        _name: &str,
        _as_file: bool,
    ) -> LineResult<serde_json::Value> {
        Err(LineError::unsupported("send_media"))
    }

    fn send_image_group(
        &self,
        _chat_id: &str,
        _items: &[Vec<u8>],
    ) -> LineResult<Vec<serde_json::Value>> {
        Err(LineError::unsupported("send_image_group"))
    }

    fn download_media(&self, _message: &Message, _preview: bool) -> LineResult<DownloadedMedia> {
        Err(LineError::unsupported("download_media"))
    }

    fn send_sticker(
        &self,
        _chat_id: &str,
        _package_id: &str,
        _sticker_id: &str,
        _version: &str,
    ) -> LineResult<Message> {
        Err(LineError::unsupported("send_sticker"))
    }

    // ── lifecycle hooks ──
    fn check_ready(&self) -> LineResult<()> {
        Ok(())
    }
}

/// Platform entry point for opening a saved session, checking availability, and logging out.
/// Mirrors `src/account/backend.py::Platform`.
pub trait Platform: Send + Sync {
    fn name(&self) -> &str;
    fn label(&self) -> String;
    fn check(&self) -> LineResult<()> {
        Ok(())
    }
    fn notice(&self) -> Option<String> {
        None
    }
    fn has_saved_login(&self) -> bool;
    fn open(&self) -> LineResult<Box<dyn Backend>>;
    fn logout(&self, forget_certificate: bool) -> LineResult<()>;
}
