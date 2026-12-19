//! Thrift struct field maps and converters (`src/native/structs.py`).

use line_thrift::ThriftValue;
use serde_json::{Map, Value};
use std::collections::BTreeMap;

/// Spec describing how to convert a raw Thrift field value into JSON-friendly structure.
#[derive(Debug, Clone, Copy)]
pub enum Spec {
    Str,
    Bytes,
    Int,
    Bool,
    Float,
    Raw,
    ListStr,
    ListBytes,
    ListInt,
    ListRaw,
    ListStruct(&'static str),
    MapStr,
    MapInt,
    MapStruct(&'static str),
    MapListStruct(&'static str),
    Struct(&'static str),
}

pub fn struct_fields(name: &str) -> Option<&'static [(i16, &'static str, Spec)]> {
    static MESSAGE: &[(i16, &str, Spec)] = &[
        (1, "from", Spec::Str),
        (2, "to", Spec::Str),
        (3, "toType", Spec::Int),
        (4, "id", Spec::Str),
        (5, "createdTime", Spec::Int),
        (6, "deliveredTime", Spec::Int),
        (10, "text", Spec::Str),
        (11, "location", Spec::Struct("Location")),
        (14, "hasContent", Spec::Bool),
        (15, "contentType", Spec::Int),
        (17, "contentPreview", Spec::Bytes),
        (18, "contentMetadata", Spec::MapStr),
        (19, "sessionId", Spec::Int),
        (20, "chunks", Spec::ListBytes),
        (21, "relatedMessageId", Spec::Str),
        (22, "messageRelationType", Spec::Int),
        (23, "readCount", Spec::Int),
        (24, "relatedMessageServiceCode", Spec::Int),
        (25, "appExtensionType", Spec::Int),
        (27, "reactions", Spec::ListRaw),
    ];
    static LOCATION: &[(i16, &str, Spec)] = &[
        (1, "title", Spec::Str),
        (2, "address", Spec::Str),
        (3, "latitude", Spec::Float),
        (4, "longitude", Spec::Float),
        (5, "phone", Spec::Str),
        (6, "categoryId", Spec::Str),
        (7, "provider", Spec::Int),
    ];
    static PROFILE: &[(i16, &str, Spec)] = &[
        (1, "mid", Spec::Str),
        (3, "userid", Spec::Str),
        (10, "phone", Spec::Str),
        (11, "email", Spec::Str),
        (12, "regionCode", Spec::Str),
        (20, "displayName", Spec::Str),
        (21, "phoneticName", Spec::Str),
        (22, "pictureStatus", Spec::Str),
        (23, "thumbnailUrl", Spec::Str),
        (24, "statusMessage", Spec::Str),
        (33, "picturePath", Spec::Str),
    ];
    static CHAT: &[(i16, &str, Spec)] = &[
        (1, "type", Spec::Int),
        (2, "chatMid", Spec::Str),
        (3, "createdTime", Spec::Int),
        (4, "notificationDisabled", Spec::Bool),
        (5, "favoriteTimestamp", Spec::Int),
        (6, "chatName", Spec::Str),
        (7, "picturePath", Spec::Str),
        (8, "extra", Spec::Struct("ChatExtra")),
    ];
    static CHAT_EXTRA: &[(i16, &str, Spec)] = &[
        (1, "groupExtra", Spec::Struct("GroupExtra")),
        (2, "peerToPeerExtra", Spec::Raw),
    ];
    static GROUP_EXTRA: &[(i16, &str, Spec)] = &[
        (1, "creator", Spec::Str),
        (2, "preventedJoinByTicket", Spec::Bool),
        (3, "invitationTicket", Spec::Str),
        (4, "memberMids", Spec::MapInt),
        (5, "inviteeMids", Spec::MapInt),
    ];
    static E2EE_PUB: &[(i16, &str, Spec)] = &[
        (1, "version", Spec::Int),
        (2, "keyId", Spec::Int),
        (4, "keyData", Spec::Bytes),
        (5, "createdTime", Spec::Int),
    ];
    static E2EE_NEG: &[(i16, &str, Spec)] = &[
        (1, "allowedTypes", Spec::ListInt),
        (2, "publicKey", Spec::Struct("E2EEPublicKey")),
        (3, "specVersion", Spec::Int),
    ];
    static E2EE_GSK: &[(i16, &str, Spec)] = &[
        (1, "keyVersion", Spec::Int),
        (2, "groupKeyId", Spec::Int),
        (3, "creator", Spec::Str),
        (4, "creatorKeyId", Spec::Int),
        (5, "receiver", Spec::Str),
        (6, "receiverKeyId", Spec::Int),
        (7, "encryptedSharedKey", Spec::Bytes),
        (8, "allowedTypes", Spec::ListInt),
        (9, "specVersion", Spec::Int),
    ];
    static GET_CHATS: &[(i16, &str, Spec)] = &[(1, "chats", Spec::ListStruct("Chat"))];
    static GET_ALL_CHAT_MIDS: &[(i16, &str, Spec)] = &[
        (1, "memberChatMids", Spec::ListStr),
        (2, "invitedChatMids", Spec::ListStr),
    ];
    static GET_PROFILES: &[(i16, &str, Spec)] = &[(1, "profiles", Spec::ListStruct("Profile"))];
    static CONFIGURATIONS: &[(i16, &str, Spec)] =
        &[(1, "revision", Spec::Int), (2, "configMap", Spec::MapStr)];
    static MSG_BOX_V2_ID: &[(i16, &str, Spec)] =
        &[(1, "deliveredTime", Spec::Int), (2, "messageId", Spec::Int)];
    static MSG_BOX: &[(i16, &str, Spec)] = &[
        (1, "id", Spec::Str),
        (2, "midType", Spec::Int),
        (4, "lastDeliveredMessageId", Spec::Struct("MessageBoxV2MessageId")),
        (5, "lastSeenMessageId", Spec::Int),
        (6, "unreadCount", Spec::Int),
        (7, "lastMessages", Spec::ListStruct("Message")),
        (8, "lastRemovedMessageId", Spec::Int),
        (9, "lastRemovedTime", Spec::Int),
        (10, "hiddenAtMessageId", Spec::Int),
    ];
    static MSG_BOX_LIST: &[(i16, &str, Spec)] = &[
        (1, "messageBoxes", Spec::ListStruct("MessageBox")),
        (2, "hasNext", Spec::Bool),
    ];
    static READ_RANGE_ENTRY: &[(i16, &str, Spec)] = &[
        (1, "startMessageId", Spec::Int),
        (2, "endMessageId", Spec::Int),
        (3, "startTime", Spec::Int),
        (4, "endTime", Spec::Int),
    ];
    static READ_RANGE: &[(i16, &str, Spec)] = &[
        (1, "chatId", Spec::Str),
        (2, "ranges", Spec::MapListStruct("TMessageReadRangeEntry")),
    ];
    static OPERATION: &[(i16, &str, Spec)] = &[
        (1, "revision", Spec::Int),
        (2, "createdTime", Spec::Int),
        (3, "type", Spec::Int),
        (4, "reqSeq", Spec::Int),
        (5, "checksum", Spec::Str),
        (7, "status", Spec::Int),
        (10, "param1", Spec::Str),
        (11, "param2", Spec::Str),
        (12, "param3", Spec::Str),
        (20, "message", Spec::Struct("Message")),
    ];
    static OP_RESPONSE: &[(i16, &str, Spec)] = &[
        (1, "operations", Spec::ListStruct("Operation")),
        (2, "hasMoreOps", Spec::Bool),
        (3, "globalEvents", Spec::Struct("TGlobalEvents")),
        (4, "individualEvents", Spec::Struct("TIndividualEvents")),
    ];
    static GLOBAL_EVENTS: &[(i16, &str, Spec)] = &[
        (1, "events", Spec::MapStruct("GlobalEvent")),
        (2, "lastRevision", Spec::Int),
    ];
    static INDIV_EVENTS: &[(i16, &str, Spec)] =
        &[(1, "events", Spec::ListInt), (2, "lastRevision", Spec::Int)];
    static GLOBAL_EVENT: &[(i16, &str, Spec)] = &[
        (1, "type", Spec::Int),
        (2, "minDelayInMinutes", Spec::Int),
        (3, "maxDelayInMinutes", Spec::Int),
        (4, "createTimeMillis", Spec::Int),
        (5, "maxDelayHardLimit", Spec::Bool),
    ];
    static FULL_SYNC_RESP: &[(i16, &str, Spec)] =
        &[(1, "reasons", Spec::ListInt), (2, "nextRevision", Spec::Int)];
    static SYNC_RESP: &[(i16, &str, Spec)] = &[
        (1, "operationResponse", Spec::Struct("OperationResponse")),
        (2, "fullSyncResponse", Spec::Struct("FullSyncResponse")),
        (3, "partialFullSyncResponse", Spec::Raw),
    ];
    static REFRESH_RESP: &[(i16, &str, Spec)] = &[
        (1, "accessToken", Spec::Str),
        (2, "durationUntilRefreshInSec", Spec::Int),
        (3, "retryPolicy", Spec::Raw),
        (4, "tokenIssueTimeEpochSec", Spec::Int),
        (5, "refreshToken", Spec::Str),
    ];
    static MEDIA_FLOW_RESP: &[(i16, &str, Spec)] =
        &[(1, "flowMap", Spec::MapInt), (2, "cacheTtlMillis", Spec::Int)];

    static CONTACT: &[(i16, &str, Spec)] = &[
        (1, "mid", Spec::Str),
        (2, "createdTime", Spec::Int),
        (10, "type", Spec::Int),
        (11, "status", Spec::Int),
        (21, "relation", Spec::Int),
        (22, "displayName", Spec::Str),
        (23, "phoneticName", Spec::Str),
        (24, "pictureStatus", Spec::Str),
        (25, "thumbnailUrl", Spec::Str),
        (26, "statusMessage", Spec::Str),
        (27, "displayNameOverridden", Spec::Str),
        (37, "picturePath", Spec::Str),
    ];
    static CONTACT_ENTRY: &[(i16, &str, Spec)] = &[
        (1, "userStatus", Spec::Int),
        (2, "snapshotTimeMillis", Spec::Int),
        (3, "contact", Spec::Struct("Contact")),
    ];
    static GET_CONTACTS_V2: &[(i16, &str, Spec)] =
        &[(1, "contacts", Spec::MapStruct("ContactEntry"))];
    static GET_CONTACTS_V3: &[(i16, &str, Spec)] = &[(1, "responses", Spec::ListRaw)];
    static GET_PROFILE_RESP: &[(i16, &str, Spec)] = &[(1, "profile", Spec::Struct("Profile"))];
    static RELATION_IDS_RESP: &[(i16, &str, Spec)] =
        &[(1, "mids", Spec::ListStr), (2, "nextPageToken", Spec::Str)];
    static SETTINGS_GET_RESP: &[(i16, &str, Spec)] = &[(1, "value", Spec::Raw)];

    match name {
        "Contact" => Some(CONTACT),
        "ContactEntry" => Some(CONTACT_ENTRY),
        "GetContactsV2Response" => Some(GET_CONTACTS_V2),
        "GetContactsV3Response" => Some(GET_CONTACTS_V3),
        "GetProfileResponse" => Some(GET_PROFILE_RESP),
        "RelationIdsResponse" => Some(RELATION_IDS_RESP),
        "SettingsGetResponse" => Some(SETTINGS_GET_RESP),
        "Message" => Some(MESSAGE),
        "Location" => Some(LOCATION),
        "Profile" => Some(PROFILE),
        "Chat" => Some(CHAT),
        "ChatExtra" => Some(CHAT_EXTRA),
        "GroupExtra" => Some(GROUP_EXTRA),
        "E2EEPublicKey" => Some(E2EE_PUB),
        "E2EENegotiationResult" => Some(E2EE_NEG),
        "E2EEGroupSharedKey" => Some(E2EE_GSK),
        "GetChatsResponse" => Some(GET_CHATS),
        "GetAllChatMidsResponse" => Some(GET_ALL_CHAT_MIDS),
        "GetProfilesResponse" => Some(GET_PROFILES),
        "Configurations" => Some(CONFIGURATIONS),
        "MessageBoxV2MessageId" => Some(MSG_BOX_V2_ID),
        "MessageBox" => Some(MSG_BOX),
        "MessageBoxList" => Some(MSG_BOX_LIST),
        "TMessageReadRangeEntry" => Some(READ_RANGE_ENTRY),
        "TMessageReadRange" => Some(READ_RANGE),
        "Operation" => Some(OPERATION),
        "OperationResponse" => Some(OP_RESPONSE),
        "TGlobalEvents" => Some(GLOBAL_EVENTS),
        "TIndividualEvents" => Some(INDIV_EVENTS),
        "GlobalEvent" => Some(GLOBAL_EVENT),
        "FullSyncResponse" => Some(FULL_SYNC_RESP),
        "SyncResponse" => Some(SYNC_RESP),
        "RefreshAccessTokenResponse" => Some(REFRESH_RESP),
        "DetermineMediaMessageFlowResponse" => Some(MEDIA_FLOW_RESP),
        _ => None,
    }
}

/// Fields of `Message` written when sending (`structs.MESSAGE_WRITE`).
pub fn message_write_fields() -> BTreeMap<&'static str, (u8, i16)> {
    let mut m = BTreeMap::new();
    m.insert("from", (11, 1));
    m.insert("to", (11, 2));
    m.insert("toType", (8, 3));
    m.insert("id", (11, 4));
    m.insert("createdTime", (10, 5));
    m.insert("deliveredTime", (10, 6));
    m.insert("text", (11, 10));
    m.insert("hasContent", (2, 14));
    m.insert("contentType", (8, 15));
    m.insert("contentMetadata", (13, 18));
    m.insert("sessionId", (3, 19));
    m.insert("chunks", (15, 20));
    m.insert("relatedMessageId", (11, 21));
    m.insert("messageRelationType", (8, 22));
    m.insert("relatedMessageServiceCode", (8, 24));
    m.insert("reactions", (15, 27));
    m
}

fn thrift_key_to_string(v: &ThriftValue) -> String {
    match v {
        ThriftValue::String(s) => s.clone(),
        ThriftValue::Binary(b) => String::from_utf8_lossy(b).into_owned(),
        ThriftValue::I32(i) => i.to_string(),
        ThriftValue::I64(i) => i.to_string(),
        ThriftValue::I16(i) => i.to_string(),
        ThriftValue::Byte(i) => i.to_string(),
        _ => format!("{v:?}"),
    }
}

/// Convert a raw Thrift value to a named `serde_json::Value` using the spec map.
pub fn convert_value(val: &ThriftValue, spec: Spec) -> Value {
    match spec {
        Spec::Str => match val {
            ThriftValue::String(s) => Value::String(s.clone()),
            ThriftValue::Binary(b) => Value::String(String::from_utf8_lossy(b).into_owned()),
            _ => convert_raw(val),
        },
        Spec::Bytes => match val {
            ThriftValue::Binary(b) => Value::Array(b.iter().map(|&x| Value::from(x)).collect()),
            ThriftValue::String(s) => {
                Value::Array(s.as_bytes().iter().map(|&x| Value::from(x)).collect())
            }
            _ => convert_raw(val),
        },
        Spec::Int | Spec::Bool | Spec::Float | Spec::Raw => convert_raw(val),
        Spec::ListStr => convert_list(val, Spec::Str),
        Spec::ListBytes => convert_list(val, Spec::Bytes),
        Spec::ListInt => convert_list(val, Spec::Int),
        Spec::ListRaw => convert_list(val, Spec::Raw),
        Spec::ListStruct(name) => convert_list(val, Spec::Struct(name)),
        Spec::MapStr => convert_map(val, Spec::Str),
        Spec::MapInt => convert_map(val, Spec::Int),
        Spec::MapStruct(name) => convert_map(val, Spec::Struct(name)),
        Spec::MapListStruct(name) => convert_map(val, Spec::ListStruct(name)),
        Spec::Struct(name) => convert_struct(val, name),
    }
}

fn convert_list(val: &ThriftValue, inner: Spec) -> Value {
    match val {
        ThriftValue::List(_, items) | ThriftValue::Set(_, items) => {
            Value::Array(items.iter().map(|v| convert_value(v, inner)).collect())
        }
        _ => convert_raw(val),
    }
}

fn convert_map(val: &ThriftValue, inner: Spec) -> Value {
    match val {
        ThriftValue::Map(_, _, entries) => {
            let mut m = Map::new();
            for (k, v) in entries {
                m.insert(thrift_key_to_string(k), convert_value(v, inner));
            }
            Value::Object(m)
        }
        _ => convert_raw(val),
    }
}

pub fn convert_raw(val: &ThriftValue) -> Value {
    match val {
        ThriftValue::Bool(b) => Value::Bool(*b),
        ThriftValue::Byte(b) => Value::from(*b),
        ThriftValue::I16(v) => Value::from(*v),
        ThriftValue::I32(v) => Value::from(*v),
        ThriftValue::I64(v) => Value::from(*v),
        ThriftValue::Double(f) => Value::from(*f),
        ThriftValue::String(s) => Value::String(s.clone()),
        ThriftValue::Binary(b) => Value::Array(b.iter().map(|&x| Value::from(x)).collect()),
        ThriftValue::List(_, items) | ThriftValue::Set(_, items) => {
            Value::Array(items.iter().map(convert_raw).collect())
        }
        ThriftValue::Map(_, _, entries) => {
            let mut m = Map::new();
            for (k, v) in entries {
                m.insert(thrift_key_to_string(k), convert_raw(v));
            }
            Value::Object(m)
        }
        ThriftValue::Struct(fields) => {
            let mut m = Map::new();
            for (fid, fv) in fields {
                m.insert(format!("_{fid}"), convert_raw(fv));
            }
            Value::Object(m)
        }
    }
}

pub fn convert_struct(val: &ThriftValue, name: &str) -> Value {
    let ThriftValue::Struct(fields) = val else {
        return convert_raw(val);
    };
    let Some(map) = struct_fields(name) else {
        return convert_raw(val);
    };
    let mut out = Map::new();
    for (fid, fv) in fields {
        if let Some((_, key, spec)) = map.iter().find(|(id, _, _)| id == fid) {
            out.insert((*key).to_string(), convert_value(fv, *spec));
        } else {
            out.insert(format!("_{fid}"), convert_raw(fv));
        }
    }
    Value::Object(out)
}
