use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::{int, text};

pub const CHAT_TYPE: [(char, i64); 3] = [('u', 1), ('r', 2), ('c', 3)];
pub const FULL_SYNC_CATEGORIES: [&str; 18] = [
    "profile",
    "extended_profile",
    "settings",
    "general_storage_settings",
    "contact",
    "group",
    "message",
    "announcement",
    "chat_room_bgm",
    "read_count",
    "lyp_premium_user_status",
    "ai_assistant_subscription_status",
    "ai_subscription_status",
    "multi_profile",
    "premium_backup_status",
    "message_request_box",
    "gcs",
    "scheduled_message",
];
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SyncState {
    pub local_revision: i64,
    pub global_revision: i64,
    pub individual_revision: i64,
    pub initial_full_sync_prepared: bool,
    pub other_full_sync_requested: bool,
    pub last_partial_full_syncs: BTreeMap<i64, i64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SyncProgress {
    pub retry: i64,
    pub api: bool,
}

impl Default for SyncProgress {
    fn default() -> Self {
        Self {
            retry: 0,
            api: true,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FullSync {
    pub next_local_revision: i64,
    pub trigger_reasons: Vec<i64>,
    pub categories: Vec<String>,
    pub requested_at: i64,
    pub progress: BTreeMap<String, SyncProgress>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Chat {
    pub chat_id: String,
    pub chat_type: Option<i64>,
    pub last_from_mid: Option<String>,
    pub last_message: Option<String>,
    pub last_message_id: Option<String>,
    pub last_created_time: Option<i64>,
    pub message_count: i64,
    pub read_message_count: i64,
    pub read_up: Option<String>,
    pub is_archived: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct HistoryRow {
    pub local_id: i64,
    pub server_id: String,
    pub chat_id: String,
    pub from_mid: Option<String>,
    pub content_type: Option<i64>,
    pub content: Option<String>,
    pub created_time: Option<i64>,
    pub delivered_time: Option<i64>,
    pub parameter: Option<String>,
    pub message: Value,
    pub kind: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reaction {
    pub member_id: String,
    pub reaction_time_millis: i64,
    pub reaction_type: String,
    pub custom_reaction: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StickerUsage {
    pub package_id: String,
    pub sticker_id: String,
    pub count: i64,
    pub last_used_ms: i64,
}

pub fn chat_id_of(message: &Value, me: &str) -> Option<String> {
    let to = text(message.get("to")).filter(|t| !t.is_empty())?;
    if to.starts_with(['u', 'U']) {
        let from = text(message.get("from"));
        return if from.as_deref() == Some(me) {
            Some(to)
        } else {
            from
        };
    }
    Some(to)
}

pub fn preview(message: &Value) -> String {
    match message.get("text").and_then(Value::as_str) {
        Some(t) if !t.is_empty() => t.to_string(),
        _ => format!("[type {}]", int(message.get("contentType"))),
    }
}
