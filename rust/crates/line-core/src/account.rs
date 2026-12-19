use crate::error::{LineError, LineResult};
use crate::traits::Backend;
use crate::types::{Message, MessageBox, ReadRanges};
use std::collections::BTreeMap;

/// Platform-independent rules shared across all LINE platforms (`src/account/account.py`).
pub struct Account<B: Backend> {
    backend: B,
}

impl<B: Backend> Account<B> {
    pub fn new(backend: B) -> Self {
        Self { backend }
    }

    pub fn backend(&self) -> &B {
        &self.backend
    }

    pub fn platform(&self) -> &str {
        self.backend.platform()
    }

    pub fn mid(&self) -> &str {
        self.backend.mid()
    }

    pub fn list_recent_chats(&self) -> LineResult<Vec<MessageBox>> {
        self.backend.check_ready()?;
        let caps = self.backend.capabilities();
        if !caps.chat_list_supported {
            return Err(LineError::unsupported("list_recent_chats"));
        }
        self.backend.message_boxes()
    }

    pub fn list_unread(&self) -> LineResult<Vec<MessageBox>> {
        self.backend.check_ready()?;
        let caps = self.backend.capabilities();
        if !caps.box_unread_counts {
            let reason = caps
                .unread_unsupported_reason
                .unwrap_or_else(|| "unread counts are not supported on this platform".to_string());
            return Err(LineError::new(reason));
        }
        let boxes = self.backend.message_boxes()?;
        Ok(boxes
            .into_iter()
            .filter(|b| b.unread_count.parse::<i64>().unwrap_or(0) > 0 && !b.archived)
            .collect())
    }

    pub fn get_messages(&self, chat_id: &str, limit: usize) -> LineResult<Vec<Message>> {
        self.backend.check_ready()?;
        let caps = self.backend.capabilities();
        if !caps.history_supported {
            let reason = caps
                .history_unsupported_reason
                .unwrap_or_else(|| "chat history is not supported on this platform".to_string());
            return Err(LineError::new(reason));
        }
        let mut msgs = self.backend.recent_messages(chat_id)?;
        msgs.sort_by(|a, b| b.created_time.cmp(&a.created_time).then_with(|| b.id.cmp(&a.id)));
        msgs.truncate(limit);
        Ok(msgs)
    }

    pub fn send_message(
        &self,
        chat_id: &str,
        text: &str,
        metadata: Option<&BTreeMap<String, String>>,
        reply_to: Option<&str>,
    ) -> LineResult<Message> {
        self.backend.check_ready()?;
        if text.is_empty() {
            return Err(LineError::new("message text cannot be empty"));
        }
        self.backend.send_text(chat_id, text, metadata, reply_to)
    }

    pub fn get_read_status(&self, chat_id: &str) -> LineResult<ReadRanges> {
        self.backend.check_ready()?;
        self.backend.read_ranges(chat_id)
    }

    pub fn unsend_message(&self, message: &Message, now_ms: i64) -> LineResult<()> {
        self.backend.check_ready()?;
        let limit = self.backend.unsend_time_limit_ms();
        if message.created_time > 0 && now_ms.saturating_sub(message.created_time) > limit {
            return Err(LineError::new("message is past the unsend time limit"));
        }
        self.backend.unsend(&message.id)
    }

    pub fn react(&self, chat_id: &str, message_id: &str, reaction: Option<&str>) -> LineResult<()> {
        self.backend.check_ready()?;
        self.backend.react(chat_id, message_id, reaction)
    }

    pub fn forward_message(
        &self,
        from_chat_id: &str,
        message: &Message,
        to_chat_id: &str,
    ) -> LineResult<Message> {
        self.backend.check_ready()?;
        self.backend
            .forward_message(from_chat_id, message, to_chat_id)
    }

    pub fn get_announcements(&self, chat_id: &str) -> LineResult<Vec<serde_json::Value>> {
        self.backend.check_ready()?;
        self.backend.get_announcements(chat_id)
    }

    pub fn get_notes(&self, chat_id: &str, limit: usize) -> LineResult<serde_json::Value> {
        self.backend.check_ready()?;
        self.backend.get_notes(chat_id, limit)
    }

    pub fn get_note_comments(
        &self,
        chat_id: &str,
        post_id: &str,
        limit: usize,
    ) -> LineResult<serde_json::Value> {
        self.backend.check_ready()?;
        self.backend.get_note_comments(chat_id, post_id, limit)
    }

    pub fn comment_note(
        &self,
        chat_id: &str,
        post_id: &str,
        text: &str,
    ) -> LineResult<serde_json::Value> {
        self.backend.check_ready()?;
        self.backend.comment_note(chat_id, post_id, text)
    }

    pub fn send_media(
        &self,
        chat_id: &str,
        data: &[u8],
        name: &str,
        as_file: bool,
    ) -> LineResult<serde_json::Value> {
        self.backend.check_ready()?;
        self.backend.send_media(chat_id, data, name, as_file)
    }

    pub fn send_image_group(
        &self,
        chat_id: &str,
        items: &[Vec<u8>],
    ) -> LineResult<Vec<serde_json::Value>> {
        self.backend.check_ready()?;
        self.backend.send_image_group(chat_id, items)
    }

    pub fn search_contacts(
        &self,
        query: &str,
        limit: usize,
    ) -> LineResult<Vec<crate::types::Contact>> {
        self.backend.check_ready()?;
        let ids = self.backend.all_contact_ids()?;
        let map = self.backend.contacts(&ids, false)?;
        let q = query.to_lowercase();
        let mut out: Vec<_> = map
            .into_values()
            .filter(|c| {
                q.is_empty()
                    || c.display_name.to_lowercase().contains(&q)
                    || c.display_name_overridden
                        .as_deref()
                        .unwrap_or("")
                        .to_lowercase()
                        .contains(&q)
            })
            .collect();
        out.sort_by(|a, b| a.display_name.cmp(&b.display_name));
        out.truncate(limit);
        Ok(out)
    }

    pub fn search_groups(
        &self,
        query: &str,
        limit: usize,
        include_invited: bool,
    ) -> LineResult<Vec<crate::types::Group>> {
        self.backend.check_ready()?;
        let mids = self.backend.all_chat_mids(include_invited)?;
        let map = self.backend.groups(&mids, false)?;
        let q = query.to_lowercase();
        let mut out: Vec<_> = map
            .into_values()
            .filter(|g| q.is_empty() || g.chat_name.to_lowercase().contains(&q))
            .collect();
        out.sort_by(|a, b| a.chat_name.cmp(&b.chat_name));
        out.truncate(limit);
        Ok(out)
    }

    pub fn get_group_members(
        &self,
        chat_id: &str,
        include_invitees: bool,
    ) -> LineResult<Vec<crate::types::Contact>> {
        self.backend.check_ready()?;
        let map = self.backend.groups(&[chat_id.to_string()], false)?;
        let Some(group) = map.get(chat_id) else {
            return Err(LineError::new(format!("group not found: {chat_id}")));
        };
        let mut mids: Vec<String> = Vec::new();
        if let Some(ref ge) = group.extra.group_extra {
            mids.extend(ge.member_mids.keys().cloned());
            if include_invitees {
                mids.extend(ge.invitee_mids.keys().cloned());
            }
        }
        let contacts = self.backend.group_member_contacts(&mids)?;
        Ok(mids
            .into_iter()
            .filter_map(|m| contacts.get(&m).cloned())
            .collect())
    }

    pub fn search_messages(
        &self,
        chat_id: &str,
        query: &str,
        limit: usize,
    ) -> LineResult<Vec<Message>> {
        self.backend.check_ready()?;
        let q = query.to_lowercase();
        let mut out: Vec<Message> = self
            .backend
            .recent_messages(chat_id)?
            .into_iter()
            .filter(|m| m.text.as_deref().unwrap_or("").to_lowercase().contains(&q))
            .collect();
        out.sort_by(|a, b| b.created_time.cmp(&a.created_time));
        out.truncate(limit);
        Ok(out)
    }
}
