use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

/// Normalized message representation (field names match LINE's Thrift IDL).
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Message {
    #[serde(default)]
    pub id: String,
    #[serde(rename = "from", default)]
    pub from_mid: String,
    #[serde(rename = "to", default)]
    pub to_mid: String,
    #[serde(rename = "contentType", default)]
    pub content_type: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(rename = "contentMetadata", default)]
    pub content_metadata: BTreeMap<String, String>,
    #[serde(rename = "createdTime", default)]
    pub created_time: i64,
    #[serde(rename = "deliveredTime", default)]
    pub delivered_time: i64,
    #[serde(rename = "relatedMessageId", default, skip_serializing_if = "Option::is_none")]
    pub related_message_id: Option<String>,
    #[serde(rename = "messageRelationType", default, skip_serializing_if = "Option::is_none")]
    pub message_relation_type: Option<i32>,
    #[serde(rename = "appExtensionType", default, skip_serializing_if = "Option::is_none")]
    pub app_extension_type: Option<i32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub location: Option<serde_json::Value>,
    #[serde(rename = "_e2eeError", default, skip_serializing_if = "Option::is_none")]
    pub e2ee_error: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct MessageBox {
    pub id: String,
    #[serde(rename = "unreadCount")]
    pub unread_count: String,
    #[serde(rename = "lastSeenMessageId")]
    pub last_seen_message_id: String,
    #[serde(rename = "lastMessages", default)]
    pub last_messages: Vec<Message>,
    #[serde(default)]
    pub archived: bool,
    #[serde(rename = "lastDeliveredMessageId", default, skip_serializing_if = "Option::is_none")]
    pub last_delivered_message_id: Option<LastDeliveredMessageId>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct LastDeliveredMessageId {
    #[serde(rename = "deliveredTime")]
    pub delivered_time: i64,
    #[serde(rename = "messageId", default, skip_serializing_if = "Option::is_none")]
    pub message_id: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct Contact {
    pub mid: String,
    #[serde(rename = "displayName", default)]
    pub display_name: String,
    #[serde(rename = "displayNameOverridden", default, skip_serializing_if = "Option::is_none")]
    pub display_name_overridden: Option<String>,
    #[serde(rename = "statusMessage", default)]
    pub status_message: String,
    #[serde(rename = "type", default)]
    pub contact_type: i32,
    #[serde(rename = "capableBuddy", default)]
    pub capable_buddy: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct GroupExtra {
    #[serde(rename = "memberMids", default)]
    pub member_mids: BTreeMap<String, i64>,
    #[serde(rename = "inviteeMids", default)]
    pub invitee_mids: BTreeMap<String, i64>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChatExtra {
    #[serde(rename = "groupExtra", default, skip_serializing_if = "Option::is_none")]
    pub group_extra: Option<GroupExtra>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct Group {
    #[serde(rename = "chatMid")]
    pub chat_mid: String,
    #[serde(rename = "chatName", default)]
    pub chat_name: String,
    #[serde(default)]
    pub extra: ChatExtra,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct ReadRangeEntry {
    #[serde(rename = "startMessageId")]
    pub start_message_id: i64,
    #[serde(rename = "endMessageId")]
    pub end_message_id: i64,
}

pub type ReadRanges = BTreeMap<String, Vec<ReadRangeEntry>>;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DownloadedMedia {
    pub data: Vec<u8>,
    pub mime: Option<String>,
}

/// Capabilities declared by a platform `Backend`.
/// Mirrors the class attributes on `src/account/backend.py::Backend`.
#[derive(Debug, Clone)]
pub struct BackendCapabilities {
    pub e2ee_enabled: bool,
    pub box_unread_counts: bool,
    pub box_last_messages: bool,
    pub unread_unsupported_reason: Option<String>,
    pub chat_list_supported: bool,
    pub history_supported: bool,
    pub history_unsupported_reason: Option<String>,
    pub read_ranges_once: bool,
    pub media_send_supported: bool,
    pub square_mentions_supported: bool,
}

impl Default for BackendCapabilities {
    fn default() -> Self {
        Self {
            e2ee_enabled: false,
            box_unread_counts: true,
            box_last_messages: true,
            unread_unsupported_reason: None,
            chat_list_supported: true,
            history_supported: true,
            history_unsupported_reason: None,
            read_ranges_once: false,
            media_send_supported: true,
            square_mentions_supported: false,
        }
    }
}

/// A local chat table row (mirrors `android_local.db` `chat` table).
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct LocalChatRow {
    pub chat_id: String,
    pub message_count: i64,
    pub read_message_count: i64,
    pub read_up: Option<String>,
    pub last_message_id: Option<String>,
    pub last_created_time: i64,
    pub is_archived: bool,
}
