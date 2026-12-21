use line_core::{LineError, LineResult};
use std::path::{Path, PathBuf};
use std::process::Command;

pub const SCHEMA_SQL: &str = "\
CREATE TABLE IF NOT EXISTS sync_state (
  account_mid TEXT PRIMARY KEY,
  local_revision INTEGER DEFAULT 0,
  global_revision INTEGER DEFAULT 0,
  individual_revision INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS full_sync (
  mid TEXT PRIMARY KEY,
  next_local_revision INTEGER NOT NULL,
  trigger_reasons TEXT NOT NULL,
  categories TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat (
  chat_id TEXT PRIMARY KEY,
  message_count INTEGER DEFAULT 0,
  read_message_count INTEGER DEFAULT 0,
  read_up TEXT,
  last_message_id TEXT,
  last_created_time INTEGER DEFAULT 0,
  is_archived INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chat_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  server_id TEXT,
  chat_id TEXT,
  from_mid TEXT,
  content TEXT,
  created_time INTEGER DEFAULT 0,
  type INTEGER DEFAULT 0,
  parameter TEXT
);
CREATE TABLE IF NOT EXISTS uen_job (
  mid TEXT NOT NULL,
  job_key TEXT NOT NULL,
  execution_time INTEGER NOT NULL,
  PRIMARY KEY (mid, job_key)
);
CREATE TABLE IF NOT EXISTS reactions (
  server_message_id INTEGER,
  member_id TEXT,
  chat_id TEXT,
  reaction TEXT,
  created_time INTEGER,
  PRIMARY KEY (server_message_id, member_id)
);
CREATE TABLE IF NOT EXISTS scheduled_message (
  mid TEXT NOT NULL,
  id INTEGER NOT NULL,
  type TEXT NOT NULL,
  PRIMARY KEY (mid, id)
);";

pub struct SqliteLocalDb {
    path: PathBuf,
}

impl SqliteLocalDb {
    pub fn new(path: &Path) -> Self {
        Self {
            path: path.to_path_buf(),
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn cli_available() -> bool {
        Command::new("sqlite3")
            .arg("--version")
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false)
    }

    pub fn init_schema(&self) -> LineResult<()> {
        if let Some(parent) = self.path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| LineError::new(e.to_string()))?;
        }
        self.exec(SCHEMA_SQL)
    }

    pub fn exec(&self, sql: &str) -> LineResult<()> {
        let out = Command::new("sqlite3")
            .arg(&self.path)
            .arg(sql)
            .output()
            .map_err(|e| LineError::new(format!("sqlite3 unavailable: {e}")))?;
        if !out.status.success() {
            return Err(LineError::new(
                String::from_utf8_lossy(&out.stderr).trim().to_string(),
            ));
        }
        Ok(())
    }

    pub fn query_json(&self, sql: &str) -> LineResult<serde_json::Value> {
        let out = Command::new("sqlite3")
            .arg("-json")
            .arg(&self.path)
            .arg(sql)
            .output()
            .map_err(|e| LineError::new(format!("sqlite3 unavailable: {e}")))?;
        if !out.status.success() {
            return Err(LineError::new(
                String::from_utf8_lossy(&out.stderr).trim().to_string(),
            ));
        }
        let text = String::from_utf8_lossy(&out.stdout);
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return Ok(serde_json::Value::Array(Vec::new()));
        }
        serde_json::from_str(trimmed).map_err(|e| LineError::new(e.to_string()))
    }
}

fn sql_escape(s: &str) -> String {
    s.replace('\'', "''")
}

impl line_core::MessageStore for SqliteLocalDb {
    fn chats(&self) -> LineResult<Vec<line_core::LocalChatRow>> {
        let val = self.query_json(
            "SELECT chat_id, message_count, read_message_count, read_up, last_message_id, last_created_time, is_archived FROM chat ORDER BY last_created_time DESC;",
        )?;
        let mut out = Vec::new();
        if let Some(arr) = val.as_array() {
            for r in arr {
                out.push(line_core::LocalChatRow {
                    chat_id: r["chat_id"].as_str().unwrap_or("").to_string(),
                    message_count: r["message_count"].as_i64().unwrap_or(0),
                    read_message_count: r["read_message_count"].as_i64().unwrap_or(0),
                    read_up: r["read_up"].as_str().map(String::from),
                    last_message_id: r["last_message_id"].as_str().map(String::from),
                    last_created_time: r["last_created_time"].as_i64().unwrap_or(0),
                    is_archived: r["is_archived"].as_i64().unwrap_or(0) != 0,
                });
            }
        }
        Ok(out)
    }

    fn chat(&self, chat_id: &str) -> LineResult<Option<line_core::LocalChatRow>> {
        let rows = self.chats()?;
        Ok(rows.into_iter().find(|r| r.chat_id == chat_id))
    }

    fn upsert_chat(&self, row: line_core::LocalChatRow) -> LineResult<()> {
        let sql = format!(
            "INSERT OR REPLACE INTO chat (chat_id, message_count, read_message_count, read_up, last_message_id, last_created_time, is_archived) VALUES ('{}', {}, {}, {}, {}, {}, {});",
            sql_escape(&row.chat_id),
            row.message_count,
            row.read_message_count,
            row.read_up.as_deref().map(|s| format!("'{}'", sql_escape(s))).unwrap_or_else(|| "NULL".to_string()),
            row.last_message_id.as_deref().map(|s| format!("'{}'", sql_escape(s))).unwrap_or_else(|| "NULL".to_string()),
            row.last_created_time,
            if row.is_archived { 1 } else { 0 }
        );
        self.exec(&sql)
    }

    fn messages(
        &self,
        chat_id: &str,
        limit: usize,
        _before: Option<(i64, &str)>,
    ) -> LineResult<Vec<line_core::Message>> {
        let sql = format!(
            "SELECT server_id, chat_id, from_mid, content, created_time, type FROM chat_history WHERE chat_id='{}' ORDER BY created_time DESC LIMIT {};",
            sql_escape(chat_id),
            limit
        );
        let val = self.query_json(&sql)?;
        let mut out = Vec::new();
        if let Some(arr) = val.as_array() {
            for r in arr {
                out.push(line_core::Message {
                    id: r["server_id"].as_str().unwrap_or("").to_string(),
                    from_mid: r["from_mid"].as_str().unwrap_or("").to_string(),
                    to_mid: r["chat_id"].as_str().unwrap_or("").to_string(),
                    text: r["content"].as_str().map(String::from),
                    created_time: r["created_time"].as_i64().unwrap_or(0),
                    content_type: r["type"].as_i64().unwrap_or(0) as i32,
                    ..Default::default()
                });
            }
        }
        Ok(out)
    }

    fn add_message(&self, chat_id: &str, message: line_core::Message, count_unread: bool) -> LineResult<()> {
        let sql = format!(
            "INSERT INTO chat_history (server_id, chat_id, from_mid, content, created_time, type) VALUES ('{}', '{}', '{}', {}, {}, {});",
            sql_escape(&message.id),
            sql_escape(chat_id),
            sql_escape(&message.from_mid),
            message.text.as_deref().map(|s| format!("'{}'", sql_escape(s))).unwrap_or_else(|| "NULL".to_string()),
            message.created_time,
            message.content_type
        );
        self.exec(&sql)?;
        let mut row = self.chat(chat_id)?.unwrap_or_else(|| line_core::LocalChatRow {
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
        let sql = format!(
            "UPDATE chat SET read_message_count = message_count, read_up = '{}' WHERE chat_id = '{}';",
            sql_escape(read_up),
            sql_escape(chat_id)
        );
        self.exec(&sql)
    }

    fn local_revision(&self) -> LineResult<i64> {
        let val = self.query_json("SELECT local_revision FROM sync_state LIMIT 1;")?;
        Ok(val
            .as_array()
            .and_then(|a| a.first())
            .and_then(|r| r["local_revision"].as_i64())
            .unwrap_or(0))
    }

    fn set_local_revision(&self, rev: i64) -> LineResult<()> {
        let sql = format!(
            "INSERT OR REPLACE INTO sync_state (account_mid, local_revision) VALUES ('default', {rev});"
        );
        self.exec(&sql)
    }
}
