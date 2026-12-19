use crate::config::{AUTH_PATH, RELATION_PATH, TALK_PATH, TOKEN_REFRESH_PATH};
use crate::structs;
use line_core::{LineError, LineResult, Message, Transport};
use line_thrift::{CompactReader, CompactType, CompactWriter, ThriftValue};
use serde_json::Value;
use std::collections::BTreeMap;

pub struct AndroidClient<T: Transport> {
    pub mid: String,
    pub access_token: String,
    transport: T,
}

impl<T: Transport> AndroidClient<T> {
    pub fn new(mid: impl Into<String>, access_token: impl Into<String>, transport: T) -> Self {
        Self {
            mid: mid.into(),
            access_token: access_token.into(),
            transport,
        }
    }

    pub fn call_raw(&self, path: &str, method: &str, args: &[(i16, ThriftValue)]) -> LineResult<Value> {
        let body = CompactWriter::write_request(method, args, 1);
        let resp = self
            .transport
            .post(path, &body, &BTreeMap::new(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let mut reader = CompactReader::new(&resp.body);
        reader
            .read_message_begin()
            .map_err(|e| LineError::new(e.to_string()))?;
        let val = reader
            .read_value(CompactType::Struct)
            .map_err(|e| LineError::new(e.to_string()))?;
        let ThriftValue::Struct(fields) = val else {
            return Err(LineError::new("expected reply struct"));
        };
        if let Some((_, exc)) = fields.iter().find(|(id, _)| *id == 1) {
            let exc_json = structs::convert_raw(exc);
            let code = exc_json.get("_1").and_then(|v| v.as_i64());
            let reason = exc_json
                .get("_2")
                .and_then(|v| v.as_str())
                .unwrap_or("TalkException");
            let need_login = matches!(code, Some(1 | 7 | 8));
            return Err(LineError {
                message: reason.to_string(),
                code,
                need_login,
            });
        }
        if let Some((_, ok)) = fields.iter().find(|(id, _)| *id == 0) {
            return Ok(structs::convert_raw(ok));
        }
        Ok(Value::Null)
    }

    pub fn get_profile(&self, sync_reason: i32) -> LineResult<Value> {
        let body = CompactWriter::write_request("getProfile", &[(1, ThriftValue::I32(sync_reason))], 1);
        let resp = self
            .transport
            .post(TALK_PATH, &body, &BTreeMap::new(), Some(&self.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        let mut reader = CompactReader::new(&resp.body);
        reader
            .read_message_begin()
            .map_err(|e| LineError::new(e.to_string()))?;
        let val = reader
            .read_value(CompactType::Struct)
            .map_err(|e| LineError::new(e.to_string()))?;
        let ThriftValue::Struct(fields) = val else {
            return Err(LineError::new("expected reply struct"));
        };
        if let Some((_, ok)) = fields.iter().find(|(id, _)| *id == 0) {
            return Ok(structs::convert_struct(ok, "Profile"));
        }
        self.call_raw(TALK_PATH, "getProfile", &[(1, ThriftValue::I32(sync_reason))])
    }

    pub fn get_contacts_v3(&self, mids: &[String], sync_reason: i32) -> LineResult<Value> {
        let items = mids
            .iter()
            .map(|m| ThriftValue::String(m.clone()))
            .collect();
        let req = ThriftValue::Struct(vec![
            (1, ThriftValue::List(CompactType::Binary, items)),
            (2, ThriftValue::I32(sync_reason)),
        ]);
        self.call_raw(RELATION_PATH, "getContactsV3", &[(1, req)])
    }

    pub fn get_message_read_range(&self, chat_ids: &[String], sync_reason: i32) -> LineResult<Value> {
        let items = chat_ids
            .iter()
            .map(|c| ThriftValue::String(c.clone()))
            .collect();
        self.call_raw(
            TALK_PATH,
            "getMessageReadRange",
            &[
                (1, ThriftValue::List(CompactType::Binary, items)),
                (2, ThriftValue::I32(sync_reason)),
            ],
        )
    }

    pub fn unsend_message(&self, seq: i32, message_id: &str) -> LineResult<()> {
        self.call_raw(
            TALK_PATH,
            "unsendMessage",
            &[
                (1, ThriftValue::I32(seq)),
                (2, ThriftValue::String(message_id.to_string())),
            ],
        )?;
        Ok(())
    }

    pub fn send_chat_checked(&self, seq: i32, chat_id: &str, message_id: &str) -> LineResult<()> {
        self.call_raw(
            TALK_PATH,
            "sendChatChecked",
            &[
                (1, ThriftValue::I32(seq)),
                (2, ThriftValue::String(chat_id.to_string())),
                (3, ThriftValue::String(message_id.to_string())),
            ],
        )?;
        Ok(())
    }

    pub fn send_message_thrift(&self, seq: i32, msg: &Message) -> LineResult<Value> {
        let mut fields = vec![
            (1, ThriftValue::String(msg.from_mid.clone())),
            (2, ThriftValue::String(msg.to_mid.clone())),
            (15, ThriftValue::I32(msg.content_type)),
        ];
        if let Some(ref text) = msg.text {
            fields.push((10, ThriftValue::String(text.clone())));
        }
        if !msg.content_metadata.is_empty() {
            let entries = msg
                .content_metadata
                .iter()
                .map(|(k, v)| (ThriftValue::String(k.clone()), ThriftValue::String(v.clone())))
                .collect();
            fields.push((
                18,
                ThriftValue::Map(CompactType::Binary, CompactType::Binary, entries),
            ));
        }
        if let Some(ref reply_id) = msg.related_message_id {
            fields.push((21, ThriftValue::String(reply_id.clone())));
        }
        if let Some(rel_type) = msg.message_relation_type {
            fields.push((22, ThriftValue::I32(rel_type)));
        }
        self.call_raw(
            TALK_PATH,
            "sendMessage",
            &[(1, ThriftValue::I32(seq)), (2, ThriftValue::Struct(fields))],
        )
    }

    pub fn logout_v2(&self) -> LineResult<()> {
        self.call_raw(AUTH_PATH, "logoutV2", &[])?;
        Ok(())
    }

    pub fn refresh_access_token(&self, refresh_token: &str) -> LineResult<Value> {
        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(refresh_token.to_string()))]);
        self.call_raw(TOKEN_REFRESH_PATH, "refresh", &[(1, req)])
    }
}

pub fn predefined_reaction_code(name: &str) -> Option<i32> {
    match name {
        "nice" => Some(2),
        "love" => Some(3),
        "fun" => Some(4),
        "amazing" => Some(5),
        "sad" => Some(6),
        "omg" => Some(7),
        _ => None,
    }
}

impl<T: Transport> AndroidClient<T> {
    pub fn react(&self, seq: i32, message_id: i64, reaction: Option<&str>) -> LineResult<()> {
        if message_id == -1 || message_id == 0 {
            return Err(LineError::new(format!("invalid server message id: {message_id}")));
        }
        match reaction.filter(|s| !s.is_empty()) {
            Some(r) => {
                let code = predefined_reaction_code(r)
                    .ok_or_else(|| LineError::new(format!("unsupported reaction: {r}")))?;
                let req = ThriftValue::Struct(vec![
                    (1, ThriftValue::I32(seq)),
                    (2, ThriftValue::I64(message_id)),
                    (3, ThriftValue::Struct(vec![(1, ThriftValue::I32(code))])),
                ]);
                self.call_raw(TALK_PATH, "react", &[(1, req)])?;
            }
            None => {
                let req = ThriftValue::Struct(vec![
                    (1, ThriftValue::I32(seq)),
                    (2, ThriftValue::I64(message_id)),
                ]);
                self.call_raw(TALK_PATH, "cancelReaction", &[(1, req)])?;
            }
        }
        Ok(())
    }

    pub fn get_chat_room_announcements(&self, chat_mid: &str) -> LineResult<Vec<Value>> {
        let res = match self.call_raw(
            TALK_PATH,
            "getChatRoomAnnouncements",
            &[(2, ThriftValue::String(chat_mid.to_string()))],
        ) {
            Ok(v) => v,
            Err(e) if matches!(e.code, Some(0 | 5 | 9 | 10)) => return Ok(Vec::new()),
            Err(e) => return Err(e),
        };
        let Some(arr) = res.as_array() else {
            return Ok(Vec::new());
        };
        let mut items = Vec::new();
        for raw in arr {
            let seq = raw.get("_1").and_then(|v| v.as_i64()).unwrap_or(0);
            let a_type = match raw.get("_2").and_then(|v| v.as_i64()).unwrap_or(0) {
                0 => "MESSAGE",
                1 => "NOTE",
                2 => "CHANNEL",
                _ => "UNKNOWN",
            };
            let contents = raw.get("_3");
            let text = contents
                .and_then(|c| c.get("_2"))
                .and_then(|v| v.as_array())
                .map(|bytes| {
                    let u: Vec<u8> = bytes.iter().filter_map(|b| b.as_u64().map(|x| x as u8)).collect();
                    String::from_utf8_lossy(&u).into_owned()
                })
                .unwrap_or_default();
            items.push(serde_json::json!({
                "seq": seq,
                "type": a_type,
                "text": text,
                "created_time": raw.get("_5").and_then(|v| v.as_i64()).unwrap_or(0),
            }));
        }
        items.sort_by(|a, b| b["seq"].as_i64().cmp(&a["seq"].as_i64()));
        items.truncate(5);
        Ok(items)
    }

    pub fn issue_channel_token(&self, channel_id: &str) -> LineResult<Value> {
        self.call_raw(
            crate::config::CHANNEL_PATH,
            "issueChannelToken",
            &[(1, ThriftValue::String(channel_id.to_string()))],
        )
    }

    pub fn get_channel_info(&self, channel_id: &str, locale: &str) -> LineResult<Value> {
        self.call_raw(
            crate::config::CHANNEL_PATH,
            "getChannelInfo",
            &[
                (2, ThriftValue::String(channel_id.to_string())),
                (3, ThriftValue::String(locale.to_string())),
            ],
        )
    }

    pub fn determine_media_message_flow(&self, chat_mid: &str) -> LineResult<Value> {
        self.call_raw(
            TALK_PATH,
            "determineMediaMessageFlow",
            &[(1, ThriftValue::String(chat_mid.to_string()))],
        )
    }

    pub fn acquire_encrypted_access_token(&self, feature_type: i32) -> LineResult<Value> {
        self.call_raw(
            TALK_PATH,
            "acquireEncryptedAccessToken",
            &[(1, ThriftValue::I32(feature_type))],
        )
    }

    pub fn send_square_message(
        &self,
        seq: i32,
        square_chat_mid: &str,
        from_member_mid: &str,
        text: &str,
    ) -> LineResult<Value> {
        let msg = ThriftValue::Struct(vec![
            (1, ThriftValue::String(from_member_mid.to_string())),
            (2, ThriftValue::String(square_chat_mid.to_string())),
            (10, ThriftValue::String(text.to_string())),
            (15, ThriftValue::I32(0)),
        ]);
        let sq_msg = ThriftValue::Struct(vec![
            (1, msg),
            (3, ThriftValue::I32(3)),
            (4, ThriftValue::I64(0)),
            (5, ThriftValue::I32(1)),
        ]);
        self.call_raw(
            crate::config::SQUARE_PATH,
            "sendMessage",
            &[
                (1, ThriftValue::I32(seq)),
                (2, ThriftValue::String(square_chat_mid.to_string())),
                (3, sq_msg),
            ],
        )
    }
}
