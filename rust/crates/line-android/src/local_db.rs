use line_core::{LineError, LineResult, LocalChatRow, Message, MessageStore};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Mutex;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ReactionRecord {
    pub server_message_id: i64,
    pub member_id: String,
    pub chat_id: String,
    pub reaction: String,
    pub created_time: i64,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct State {
    chats: BTreeMap<String, LocalChatRow>,
    messages: BTreeMap<String, Vec<Message>>,
    reactions: BTreeMap<i64, BTreeMap<String, ReactionRecord>>,
    local_revision: i64,
}

#[derive(Default)]
pub struct InMemoryLocalDb {
    state: Mutex<State>,
}

impl InMemoryLocalDb {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn save_to_file(&self, path: &Path) -> LineResult<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| LineError::new(e.to_string()))?;
        }
        let s = self.state.lock().unwrap();
        let json = serde_json::to_string(&*s).map_err(|e| LineError::new(e.to_string()))?;
        std::fs::write(path, json).map_err(|e| LineError::new(e.to_string()))
    }

    pub fn load_from_file(&self, path: &Path) -> LineResult<()> {
        if !path.exists() {
            return Ok(());
        }
        let raw = std::fs::read_to_string(path).map_err(|e| LineError::new(e.to_string()))?;
        let loaded: State = serde_json::from_str(&raw).map_err(|e| LineError::new(e.to_string()))?;
        *self.state.lock().unwrap() = loaded;
        Ok(())
    }

    pub fn mark_unsent(&self, chat_id: &str, message_id: &str) -> bool {
        let mut s = self.state.lock().unwrap();
        if let Some(list) = s.messages.get_mut(chat_id) {
            for m in list.iter_mut() {
                if m.id == message_id {
                    m.text = None;
                    m.content_metadata
                        .insert("UNSENT".to_string(), "true".to_string());
                    return true;
                }
            }
        }
        false
    }

    pub fn edit_message(&self, chat_id: &str, message_id: &str, new_text: &str) -> bool {
        let mut s = self.state.lock().unwrap();
        if let Some(list) = s.messages.get_mut(chat_id) {
            for m in list.iter_mut() {
                if m.id == message_id {
                    m.text = Some(new_text.to_string());
                    return true;
                }
            }
        }
        false
    }

    pub fn hide_chat(&self, chat_id: &str) {
        let mut s = self.state.lock().unwrap();
        if let Some(c) = s.chats.get_mut(chat_id) {
            c.is_archived = true;
        }
    }

    pub fn remove_all_messages(&self, chat_id: &str) {
        let mut s = self.state.lock().unwrap();
        s.messages.remove(chat_id);
        if let Some(c) = s.chats.get_mut(chat_id) {
            c.message_count = 0;
            c.read_message_count = 0;
            c.last_message_id = None;
        }
    }

    pub fn put_reaction(
        &self,
        server_message_id: i64,
        member_id: &str,
        chat_id: &str,
        reaction: &str,
        created_time: i64,
    ) {
        let mut s = self.state.lock().unwrap();
        s.reactions
            .entry(server_message_id)
            .or_default()
            .insert(
                member_id.to_string(),
                ReactionRecord {
                    server_message_id,
                    member_id: member_id.to_string(),
                    chat_id: chat_id.to_string(),
                    reaction: reaction.to_string(),
                    created_time,
                },
            );
    }

    pub fn delete_reaction(&self, server_message_id: i64, member_id: &str) {
        let mut s = self.state.lock().unwrap();
        if let Some(map) = s.reactions.get_mut(&server_message_id) {
            map.remove(member_id);
            if map.is_empty() {
                s.reactions.remove(&server_message_id);
            }
        }
    }

    pub fn reactions(&self, server_message_id: i64) -> Vec<ReactionRecord> {
        let s = self.state.lock().unwrap();
        s.reactions
            .get(&server_message_id)
            .map(|m| m.values().cloned().collect())
            .unwrap_or_default()
    }

    pub fn clear_all(&self) {
        *self.state.lock().unwrap() = State::default();
    }
}

impl MessageStore for InMemoryLocalDb {
    fn chats(&self) -> LineResult<Vec<LocalChatRow>> {
        let s = self.state.lock().unwrap();
        let mut rows: Vec<LocalChatRow> = s.chats.values().cloned().collect();
        rows.sort_by(|a, b| b.last_created_time.cmp(&a.last_created_time));
        Ok(rows)
    }

    fn chat(&self, chat_id: &str) -> LineResult<Option<LocalChatRow>> {
        let s = self.state.lock().unwrap();
        Ok(s.chats.get(chat_id).cloned())
    }

    fn upsert_chat(&self, row: LocalChatRow) -> LineResult<()> {
        let mut s = self.state.lock().unwrap();
        s.chats.insert(row.chat_id.clone(), row);
        Ok(())
    }

    fn messages(
        &self,
        chat_id: &str,
        limit: usize,
        before: Option<(i64, &str)>,
    ) -> LineResult<Vec<Message>> {
        let s = self.state.lock().unwrap();
        let Some(list) = s.messages.get(chat_id) else {
            return Ok(Vec::new());
        };
        let mut filtered: Vec<Message> = list
            .iter()
            .filter(|m| match before {
                None => true,
                Some((bt, bid)) => (m.created_time, m.id.as_str()) < (bt, bid),
            })
            .cloned()
            .collect();
        filtered.sort_by(|a, b| b.created_time.cmp(&a.created_time).then_with(|| b.id.cmp(&a.id)));
        filtered.truncate(limit);
        Ok(filtered)
    }

    fn add_message(&self, chat_id: &str, message: Message, count_unread: bool) -> LineResult<()> {
        let mut s = self.state.lock().unwrap();
        let entry = s.chats.entry(chat_id.to_string()).or_insert_with(|| LocalChatRow {
            chat_id: chat_id.to_string(),
            ..Default::default()
        });
        entry.message_count += 1;
        if !count_unread {
            entry.read_message_count += 1;
            entry.read_up = Some(message.id.clone());
        }
        if message.created_time >= entry.last_created_time {
            entry.last_created_time = message.created_time;
            entry.last_message_id = Some(message.id.clone());
        }
        s.messages
            .entry(chat_id.to_string())
            .or_default()
            .push(message);
        Ok(())
    }

    fn mark_read(&self, chat_id: &str, read_up: &str) -> LineResult<()> {
        let mut s = self.state.lock().unwrap();
        if let Some(chat) = s.chats.get_mut(chat_id) {
            chat.read_message_count = chat.message_count;
            chat.read_up = Some(read_up.to_string());
        }
        Ok(())
    }

    fn local_revision(&self) -> LineResult<i64> {
        Ok(self.state.lock().unwrap().local_revision)
    }

    fn set_local_revision(&self, rev: i64) -> LineResult<()> {
        self.state.lock().unwrap().local_revision = rev;
        Ok(())
    }
}
