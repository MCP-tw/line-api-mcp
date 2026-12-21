use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{Result, Store};

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Subscription {
    pub chat_id: String,
    pub name: String,
    pub since: i64,
    pub from_mids: Vec<String>,
    pub only_mentions: bool,
    pub keywords: Vec<String>,
    pub include_official: bool,
    pub auto_reply: bool,
    pub instructions: String,
    pub replies: Vec<f64>,
    pub unanswered: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Pending {
    pub chat_id: String,
    pub name: String,
    pub messages: Vec<Value>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct WatchSession {
    pub owner: i64,
    pub claude_start: String,
    pub channel: bool,
    pub cursor: i64,
    pub subs: Vec<Subscription>,
    pub pending: Vec<Pending>,
}

pub struct Watch<'a> {
    store: &'a Store,
    claude_pid: i64,
}

impl Store {
    pub fn watch_pids(&self) -> Result<Vec<i64>> {
        self.read(|c| {
            let mut stmt =
                c.prepare_cached("SELECT claude_pid FROM watch_session ORDER BY claude_pid")?;
            let rows = stmt.query_map([], |r| r.get(0))?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }
}

impl<'a> Watch<'a> {
    pub(crate) fn new(store: &'a Store, claude_pid: i64) -> Self {
        Self { store, claude_pid }
    }

    pub fn session(&self) -> Result<Option<WatchSession>> {
        self.store.read(|c| {
            let row = c
                .query_row(
                    "SELECT owner, claude_start, channel, cursor, subs, pending FROM watch_session WHERE claude_pid = ?",
                    [self.claude_pid],
                    |r| {
                        Ok((
                            r.get(0)?,
                            r.get(1)?,
                            r.get(2)?,
                            r.get(3)?,
                            r.get::<_, String>(4)?,
                            r.get::<_, String>(5)?,
                        ))
                    },
                )
                .optional()?;
            row.map(|(owner, claude_start, channel, cursor, subs, pending)| {
                Ok(WatchSession {
                    owner,
                    claude_start,
                    channel,
                    cursor,
                    subs: serde_json::from_str(&subs)?,
                    pending: serde_json::from_str(&pending)?,
                })
            })
            .transpose()
        })
    }

    pub fn save(&self, s: &WatchSession) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT OR REPLACE INTO watch_session (claude_pid, owner, claude_start, channel, cursor, subs, pending) \
                 VALUES (?, ?, ?, ?, ?, ?, ?)",
                params![
                    self.claude_pid,
                    s.owner,
                    s.claude_start,
                    s.channel,
                    s.cursor,
                    serde_json::to_string(&s.subs)?,
                    serde_json::to_string(&s.pending)?
                ],
            )?;
            Ok(())
        })
    }

    pub fn forget(&self) -> Result<()> {
        self.store.write(|tx| {
            for table in ["watch_session", "watch_event", "watch_offset"] {
                tx.execute(
                    &format!("DELETE FROM {table} WHERE claude_pid = ?"),
                    [self.claude_pid],
                )?;
            }
            Ok(())
        })
    }

    pub fn push_event(&self, event: &str) -> Result<i64> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT INTO watch_event (claude_pid, event) VALUES (?, ?)",
                params![self.claude_pid, event],
            )?;
            Ok(tx.last_insert_rowid())
        })
    }

    pub fn events_after(&self, reader: &str) -> Result<Vec<(i64, String)>> {
        self.store.read(|c| self.unread(c, reader))
    }

    pub fn set_offset(&self, reader: &str, event_id: i64) -> Result<()> {
        self.store.write(|tx| self.put_offset(tx, reader, event_id))
    }

    pub fn take_events(&self, reader: &str) -> Result<Vec<String>> {
        self.store.write(|tx| {
            let events = self.unread(tx, reader)?;
            if let Some((last, _)) = events.last() {
                self.put_offset(tx, reader, *last)?;
            }
            Ok(events.into_iter().map(|(_, e)| e).collect())
        })
    }

    fn unread(&self, c: &Connection, reader: &str) -> Result<Vec<(i64, String)>> {
        let mut stmt = c.prepare_cached(
            "SELECT id, event FROM watch_event WHERE claude_pid = ?1 AND id > COALESCE(\
             (SELECT event_id FROM watch_offset WHERE claude_pid = ?1 AND reader = ?2), 0) ORDER BY id",
        )?;
        let rows = stmt.query_map(params![self.claude_pid, reader], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    fn put_offset(&self, c: &Connection, reader: &str, event_id: i64) -> Result<()> {
        c.execute(
            "INSERT OR REPLACE INTO watch_offset (claude_pid, reader, event_id) VALUES (?, ?, ?)",
            params![self.claude_pid, reader, event_id],
        )?;
        Ok(())
    }
}
