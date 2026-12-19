use crate::sqlite_db::SCHEMA_SQL;
use line_core::{LineError, LineResult, LocalChatRow, Message, MessageStore};
use rusqlite::{params, Connection};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Mutex;

pub struct SqliteStore {
    conn: Mutex<Connection>,
}

impl SqliteStore {
    pub fn open(path: &Path) -> LineResult<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| LineError::new(e.to_string()))?;
        }
        let conn = Connection::open(path).map_err(|e| LineError::new(e.to_string()))?;
        conn.execute_batch(SCHEMA_SQL)
            .map_err(|e| LineError::new(e.to_string()))?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn open_in_memory() -> LineResult<Self> {
        let conn = Connection::open_in_memory().map_err(|e| LineError::new(e.to_string()))?;
        conn.execute_batch(SCHEMA_SQL)
            .map_err(|e| LineError::new(e.to_string()))?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn put_reaction(
        &self,
        server_message_id: i64,
        member_id: &str,
        chat_id: &str,
        reaction: &str,
        created_time: i64,
    ) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "INSERT OR REPLACE INTO reactions (server_message_id, member_id, chat_id, reaction, created_time) VALUES (?1, ?2, ?3, ?4, ?5)",
            params![server_message_id, member_id, chat_id, reaction, created_time],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    pub fn delete_reaction(&self, server_message_id: i64, member_id: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "DELETE FROM reactions WHERE server_message_id = ?1 AND member_id = ?2",
            params![server_message_id, member_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    pub fn reactions(&self, server_message_id: i64) -> LineResult<Vec<(String, String)>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn
            .prepare("SELECT member_id, reaction FROM reactions WHERE server_message_id = ?1")
            .map_err(|e| LineError::new(e.to_string()))?;
        let rows = stmt
            .query_map(params![server_message_id], |r| Ok((r.get(0)?, r.get(1)?)))
            .map_err(|e| LineError::new(e.to_string()))?;
        let mut out = Vec::new();
        for item in rows {
            out.push(item.map_err(|e| LineError::new(e.to_string()))?);
        }
        Ok(out)
    }

    pub fn mark_unsent(&self, chat_id: &str, message_id: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE chat_history SET content = NULL, parameter = '{\"UNSENT\":\"true\"}' WHERE chat_id = ?1 AND server_id = ?2",
            params![chat_id, message_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    pub fn edit_message(&self, chat_id: &str, message_id: &str, text: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE chat_history SET content = ?1 WHERE chat_id = ?2 AND server_id = ?3",
            params![text, chat_id, message_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    pub fn hide_chat(&self, chat_id: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE chat SET is_archived = 1 WHERE chat_id = ?1",
            params![chat_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    pub fn remove_all_messages(&self, chat_id: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute("DELETE FROM chat_history WHERE chat_id = ?1", params![chat_id])
            .map_err(|e| LineError::new(e.to_string()))?;
        conn.execute(
            "UPDATE chat SET message_count = 0, read_message_count = 0, last_message_id = NULL WHERE chat_id = ?1",
            params![chat_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }
}

impl MessageStore for SqliteStore {
    fn chats(&self) -> LineResult<Vec<LocalChatRow>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn
            .prepare(
                "SELECT chat_id, message_count, read_message_count, read_up, last_message_id, last_created_time, is_archived FROM chat ORDER BY last_created_time DESC",
            )
            .map_err(|e| LineError::new(e.to_string()))?;
        let rows = stmt
            .query_map([], |r| {
                Ok(LocalChatRow {
                    chat_id: r.get(0)?,
                    message_count: r.get(1)?,
                    read_message_count: r.get(2)?,
                    read_up: r.get(3)?,
                    last_message_id: r.get(4)?,
                    last_created_time: r.get(5)?,
                    is_archived: r.get::<_, i64>(6)? != 0,
                })
            })
            .map_err(|e| LineError::new(e.to_string()))?;
        let mut out = Vec::new();
        for item in rows {
            out.push(item.map_err(|e| LineError::new(e.to_string()))?);
        }
        Ok(out)
    }

    fn chat(&self, chat_id: &str) -> LineResult<Option<LocalChatRow>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn
            .prepare(
                "SELECT chat_id, message_count, read_message_count, read_up, last_message_id, last_created_time, is_archived FROM chat WHERE chat_id = ?1",
            )
            .map_err(|e| LineError::new(e.to_string()))?;
        let mut rows = stmt
            .query_map(params![chat_id], |r| {
                Ok(LocalChatRow {
                    chat_id: r.get(0)?,
                    message_count: r.get(1)?,
                    read_message_count: r.get(2)?,
                    read_up: r.get(3)?,
                    last_message_id: r.get(4)?,
                    last_created_time: r.get(5)?,
                    is_archived: r.get::<_, i64>(6)? != 0,
                })
            })
            .map_err(|e| LineError::new(e.to_string()))?;
        match rows.next() {
            Some(Ok(row)) => Ok(Some(row)),
            Some(Err(e)) => Err(LineError::new(e.to_string())),
            None => Ok(None),
        }
    }

    fn upsert_chat(&self, row: LocalChatRow) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "INSERT OR REPLACE INTO chat (chat_id, message_count, read_message_count, read_up, last_message_id, last_created_time, is_archived) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                row.chat_id,
                row.message_count,
                row.read_message_count,
                row.read_up,
                row.last_message_id,
                row.last_created_time,
                if row.is_archived { 1i64 } else { 0i64 }
            ],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    fn messages(
        &self,
        chat_id: &str,
        limit: usize,
        before: Option<(i64, &str)>,
    ) -> LineResult<Vec<Message>> {
        let conn = self.conn.lock().unwrap();
        let mut out = Vec::new();
        if let Some((bt, bid)) = before {
            let mut stmt = conn
                .prepare(
                    "SELECT server_id, chat_id, from_mid, content, created_time, type, parameter FROM chat_history WHERE chat_id = ?1 AND (created_time < ?2 OR (created_time = ?2 AND server_id < ?3)) ORDER BY created_time DESC, server_id DESC LIMIT ?4",
                )
                .map_err(|e| LineError::new(e.to_string()))?;
            let rows = stmt
                .query_map(params![chat_id, bt, bid, limit as i64], map_msg_row)
                .map_err(|e| LineError::new(e.to_string()))?;
            for item in rows {
                out.push(item.map_err(|e| LineError::new(e.to_string()))?);
            }
        } else {
            let mut stmt = conn
                .prepare(
                    "SELECT server_id, chat_id, from_mid, content, created_time, type, parameter FROM chat_history WHERE chat_id = ?1 ORDER BY created_time DESC, server_id DESC LIMIT ?2",
                )
                .map_err(|e| LineError::new(e.to_string()))?;
            let rows = stmt
                .query_map(params![chat_id, limit as i64], map_msg_row)
                .map_err(|e| LineError::new(e.to_string()))?;
            for item in rows {
                out.push(item.map_err(|e| LineError::new(e.to_string()))?);
            }
        }
        Ok(out)
    }

    fn add_message(&self, chat_id: &str, message: Message, count_unread: bool) -> LineResult<()> {
        let param_json = if message.content_metadata.is_empty() {
            None
        } else {
            serde_json::to_string(&message.content_metadata).ok()
        };
        {
            let conn = self.conn.lock().unwrap();
            conn.execute(
                "INSERT INTO chat_history (server_id, chat_id, from_mid, content, created_time, type, parameter) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                params![
                    message.id,
                    chat_id,
                    message.from_mid,
                    message.text,
                    message.created_time,
                    message.content_type,
                    param_json
                ],
            )
            .map_err(|e| LineError::new(e.to_string()))?;
        }
        let mut row = self.chat(chat_id)?.unwrap_or_else(|| LocalChatRow {
            chat_id: chat_id.to_string(),
            ..Default::default()
        });
        row.message_count += 1;
        if !count_unread {
            row.read_message_count += 1;
            row.read_up = Some(message.id.clone());
        }
        if message.created_time >= row.last_created_time {
            row.last_created_time = message.created_time;
            row.last_message_id = Some(message.id);
        }
        self.upsert_chat(row)
    }

    fn mark_read(&self, chat_id: &str, read_up: &str) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE chat SET read_message_count = message_count, read_up = ?1 WHERE chat_id = ?2",
            params![read_up, chat_id],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }

    fn local_revision(&self) -> LineResult<i64> {
        let conn = self.conn.lock().unwrap();
        let res: rusqlite::Result<i64> =
            conn.query_row("SELECT local_revision FROM sync_state LIMIT 1", [], |r| r.get(0));
        match res {
            Ok(rev) => Ok(rev),
            Err(rusqlite::Error::QueryReturnedNoRows) => Ok(0),
            Err(e) => Err(LineError::new(e.to_string())),
        }
    }

    fn set_local_revision(&self, rev: i64) -> LineResult<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "INSERT OR REPLACE INTO sync_state (account_mid, local_revision) VALUES ('default', ?1)",
            params![rev],
        )
        .map_err(|e| LineError::new(e.to_string()))?;
        Ok(())
    }
}

fn map_msg_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Message> {
    let param: Option<String> = r.get(6)?;
    let meta: BTreeMap<String, String> = param
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    Ok(Message {
        id: r.get(0)?,
        to_mid: r.get(1)?,
        from_mid: r.get(2)?,
        text: r.get(3)?,
        created_time: r.get(4)?,
        content_type: r.get(5)?,
        content_metadata: meta,
        ..Default::default()
    })
}
