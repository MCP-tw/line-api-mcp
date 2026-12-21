use std::any::Any;
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::sync::Arc;

use line_android::login::{LoginEvents, LoginResult};
use line_store::{Package, Store};
use serde::Serialize;
use serde_json::Value;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Error {
    pub message: String,
    pub need_login: bool,
}

impl Error {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            need_login: false,
        }
    }

    pub fn login(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            need_login: true,
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for Error {}

impl From<line_store::Error> for Error {
    fn from(e: line_store::Error) -> Self {
        Self::new(e.to_string())
    }
}

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "method", content = "args", rename_all = "snake_case")]
pub enum Call {
    Whoami {},
    SearchContacts {
        query: String,
        limit: i64,
        refresh: bool,
    },
    SearchGroups {
        query: String,
        limit: i64,
        include_invited: bool,
        refresh: bool,
    },
    ListRecentChats {
        limit: i64,
        refresh: bool,
        exclude_official: bool,
    },
    GetMessages {
        chat_id: String,
        count: i64,
        before_message_id: Option<String>,
        mark_as_read: bool,
        refresh: bool,
    },
    SendMessage {
        chat_id: String,
        text: String,
        reply_to_message_id: Option<String>,
    },
    UnsendMessage {
        chat_id: String,
        message_id: String,
    },
    ListUnread {
        limit: i64,
        messages_per_chat: i64,
        exclude_official: bool,
        refresh: bool,
    },
    GetGroupMembers {
        chat_id: String,
        include_invitees: bool,
    },
    SearchMessages {
        chat_id: String,
        query: String,
        max_pages: i64,
        limit: i64,
    },
    GetReadStatus {
        chat_id: String,
        message_ids: Option<Vec<String>>,
        count: i64,
        mine_only: bool,
        refresh: bool,
    },
    SendMedia {
        chat_id: String,
        file_path: String,
        quality: String,
        as_file: bool,
    },
    SendImages {
        chat_id: String,
        file_paths: Vec<String>,
        quality: String,
    },
    GetMedia {
        chat_id: String,
        message_id: String,
        original: bool,
        save: bool,
    },
    GetStickerImage {
        chat_id: Option<String>,
        message_id: Option<String>,
        package_id: Option<String>,
        sticker_id: Option<String>,
    },
    ListFrequentStickers {
        limit: i64,
        days: Option<i64>,
    },
    ListOwnedStickers {
        refresh: bool,
    },
    ListPackageStickers {
        package_id: String,
    },
    SendSticker {
        chat_id: String,
        package_id: String,
        sticker_id: String,
        reply_to_message_id: Option<String>,
    },
    React {
        chat_id: String,
        message_id: String,
        reaction: String,
    },
    ForwardMessage {
        from_chat_id: String,
        message_id: String,
        to_chat_id: String,
    },
    GetAnnouncements {
        chat_id: String,
    },
    GetNotes {
        chat_id: String,
        limit: i64,
    },
    GetNoteComments {
        chat_id: String,
        post_id: String,
        limit: i64,
    },
    CommentNote {
        chat_id: String,
        post_id: String,
        text: String,
    },
    CallStart {
        chat_id: String,
        audio_file: Option<String>,
        record_to: Option<String>,
        max_seconds: Option<i64>,
    },
    CallAnswer {
        call_id: String,
        audio_file: Option<String>,
        record_to: Option<String>,
        max_seconds: Option<i64>,
    },
    CallDecline {
        call_id: String,
    },
    CallHangup,
    CallStatus,
    CreatePost {
        chat_id: String,
        text: String,
    },
    UpdatePost {
        chat_id: Option<String>,
        post_id: String,
        text: String,
    },
    DeletePost {
        chat_id: Option<String>,
        post_id: String,
    },
    LikePost {
        chat_id: Option<String>,
        post_id: String,
        like: String,
    },
    SharePost {
        chat_id: Option<String>,
        post_id: String,
        to_chat_id: String,
    },
    SendLocation {
        chat_id: String,
        latitude: f64,
        longitude: f64,
        title: Option<String>,
        address: Option<String>,
    },
    ListAlbums {
        chat_id: Option<String>,
        cursor: Option<String>,
    },
    GetAlbumPhotos {
        chat_id: String,
        album_id: String,
        cursor: Option<String>,
    },
    GetAlbumPhoto {
        chat_id: String,
        album_id: String,
        oid: String,
        save: bool,
    },
    CreateAlbum {
        chat_id: String,
        title: String,
    },
    RenameAlbum {
        chat_id: String,
        album_id: String,
        title: String,
    },
    DeleteAlbum {
        chat_id: String,
        album_id: String,
    },
    AddAlbumPhotos {
        chat_id: String,
        album_id: String,
        file_paths: Vec<String>,
    },
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Reply {
    pub value: Value,
    pub data: Option<Vec<u8>>,
}

impl From<Value> for Reply {
    fn from(value: Value) -> Self {
        Self { value, data: None }
    }
}

pub trait Account: Send + Sync {
    fn as_any(&self) -> &dyn Any;
    fn mid(&self) -> String;
    fn store(&self) -> Store;
    fn call(&self, call: &Call) -> Result<Reply>;
    fn names(&self, ids: &[String]) -> Result<HashMap<String, String>>;
    fn official_chats(&self, ids: &[String]) -> Result<HashSet<String>>;
    fn format_message(&self, message: &Value, names: &HashMap<String, String>) -> Value;
    fn owned_package(&self, package_id: &str) -> Result<Package>;
    fn session_replaced(&self) -> bool;
    fn ensure_events(&self) -> Result<()>;
    fn stop_events(&self);
    fn events_status(&self) -> Option<Value>;
    fn check_ready(&self) -> Result<()>;
    fn before_action(&self);
}

pub trait Backend: Send + Sync {
    fn open(&self) -> Result<Arc<dyn Account>>;
    fn has_saved_login(&self) -> bool;
    fn login(&self, events: &mut dyn LoginEvents) -> Result<Option<LoginResult>>;
    fn login_email(
        &self,
        email: &str,
        password: &str,
        events: &mut dyn LoginEvents,
    ) -> Result<Option<LoginResult>>;
    fn logout(&self, account: Option<Arc<dyn Account>>, forget_certificate: bool) -> Value;
    fn store(&self) -> Store;
}
