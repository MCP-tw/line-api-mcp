use rusqlite::{params, Connection, OptionalExtension};

use crate::{Result, Store};

pub const I32_MAX: i64 = i32::MAX as i64;
pub const REQ_SEQ_MAX: i64 = 2_147_482_647;
const CHAT_HISTORY_ID: &str = "chatHistoryId";
const REQ_SEQ: &str = "reqSeq";

pub struct Counters<'a> {
    store: &'a Store,
    mid: &'a str,
}

impl<'a> Counters<'a> {
    pub(crate) fn new(store: &'a Store, mid: &'a str) -> Self {
        Self { store, mid }
    }

    pub fn get(&self, name: &str) -> Result<Option<i64>> {
        self.store.read(|c| get(c, self.mid, name))
    }

    pub fn next(
        &self,
        name: &str,
        start: i64,
        max_value: i64,
        wrap_to: Option<i64>,
    ) -> Result<i64> {
        self.store.write(|tx| {
            let n = get(tx, self.mid, name)?.map_or(start, |last| last + 1);
            let n = if n > max_value {
                wrap_to.unwrap_or(start)
            } else {
                n
            };
            set(tx, self.mid, name, n)?;
            Ok(n)
        })
    }

    pub fn chat_history_id(&self) -> Result<i64> {
        self.next(CHAT_HISTORY_ID, 1, I32_MAX, Some(1))
    }

    pub fn req_seq(&self) -> Result<i64> {
        let mut memory = self
            .store
            .0
            .req_seq
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let a = memory.get(self.mid).copied().unwrap_or(-1);
        let a = self.store.write(|tx| {
            let mut a = if a <= 0 {
                let a = get(tx, self.mid, REQ_SEQ)?.unwrap_or(1) + 1000;
                set(tx, self.mid, REQ_SEQ, a)?;
                a
            } else {
                let a = a + 1;
                if a % 1000 == 0 {
                    set(tx, self.mid, REQ_SEQ, a)?;
                }
                a
            };
            if a > REQ_SEQ_MAX {
                set(tx, self.mid, REQ_SEQ, 1)?;
                a = 1;
            }
            Ok(a)
        })?;
        memory.insert(self.mid.to_string(), a);
        Ok(a)
    }

    pub fn forget(&self) -> Result<bool> {
        self.store
            .0
            .req_seq
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(self.mid);
        self.store
            .write(|tx| Ok(tx.execute("DELETE FROM counter WHERE mid = ?", [self.mid])? > 0))
    }
}

fn get(c: &Connection, mid: &str, name: &str) -> Result<Option<i64>> {
    Ok(c.query_row(
        "SELECT value FROM counter WHERE mid = ? AND name = ?",
        params![mid, name],
        |r| r.get(0),
    )
    .optional()?)
}

fn set(c: &Connection, mid: &str, name: &str, value: i64) -> Result<()> {
    c.execute(
        "INSERT OR REPLACE INTO counter (mid, name, value) VALUES (?, ?, ?)",
        params![mid, name, value],
    )?;
    Ok(())
}
