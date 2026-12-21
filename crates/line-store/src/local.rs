use rusqlite::{params, OptionalExtension};
use serde_json::{json, Map, Value};

use crate::{now_ms, Result, Store};

const READ_RANGES: &str = "readRanges";
const PROFILE: &str = "profile";

#[derive(Debug, Clone, PartialEq)]
pub struct ReadRanges {
    pub synced_at: i64,
    pub ranges: Value,
}

pub struct LocalStore<'a> {
    store: &'a Store,
    mid: &'a str,
}

impl<'a> LocalStore<'a> {
    pub(crate) fn new(store: &'a Store, mid: &'a str) -> Self {
        Self { store, mid }
    }

    pub fn section(&self, name: &str) -> Result<Map<String, Value>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT key, value FROM local WHERE mid = ? AND section = ? ORDER BY rowid",
            )?;
            let rows = stmt.query_map(params![self.mid, name], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
            })?;
            let mut out = Map::new();
            for row in rows {
                let (k, v) = row?;
                out.insert(k, serde_json::from_str(&v)?);
            }
            Ok(out)
        })
    }

    pub fn get(&self, name: &str, key: &str) -> Result<Option<Value>> {
        self.store.read(|c| {
            let v: Option<String> = c
                .query_row(
                    "SELECT value FROM local WHERE mid = ? AND section = ? AND key = ?",
                    params![self.mid, name, key],
                    |r| r.get(0),
                )
                .optional()?;
            Ok(v.map(|s| serde_json::from_str(&s)).transpose()?)
        })
    }

    pub fn put(&self, name: &str, key: &str, value: Option<&Value>) -> Result<()> {
        self.store.write(|tx| {
            match value {
                Some(v) => tx.execute(
                    "INSERT INTO local (mid, section, key, value) VALUES (?1, ?2, ?3, ?4) \
                     ON CONFLICT (mid, section, key) DO UPDATE SET value = ?4",
                    params![self.mid, name, key, serde_json::to_string(v)?],
                )?,
                None => tx.execute(
                    "DELETE FROM local WHERE mid = ? AND section = ? AND key = ?",
                    params![self.mid, name, key],
                )?,
            };
            Ok(())
        })
    }

    pub fn put_many<'v>(
        &self,
        name: &str,
        items: impl IntoIterator<Item = (&'v str, &'v Value)>,
    ) -> Result<()> {
        self.store.write(|tx| {
            let mut stmt = tx.prepare_cached(
                "INSERT INTO local (mid, section, key, value) VALUES (?1, ?2, ?3, ?4) \
                 ON CONFLICT (mid, section, key) DO UPDATE SET value = ?4",
            )?;
            for (key, value) in items {
                stmt.execute(params![self.mid, name, key, serde_json::to_string(value)?])?;
            }
            Ok(())
        })
    }

    pub fn read_ranges(&self, chat_id: &str) -> Result<Option<ReadRanges>> {
        Ok(self.get(READ_RANGES, chat_id)?.and_then(|row| {
            let synced_at = row.get("syncedAt").and_then(Value::as_i64).unwrap_or(0);
            (synced_at > 0).then(|| ReadRanges {
                synced_at,
                ranges: row.get("ranges").cloned().unwrap_or(Value::Null),
            })
        }))
    }

    pub fn save_read_ranges(&self, chat_id: &str, ranges: &Value) -> Result<()> {
        self.put(
            READ_RANGES,
            chat_id,
            Some(&json!({"syncedAt": now_ms(), "ranges": ranges})),
        )
    }

    pub fn profile(&self) -> Result<Option<Map<String, Value>>> {
        Ok(match self.get(PROFILE, "")? {
            Some(Value::Object(p)) if !p.is_empty() => Some(p),
            _ => None,
        })
    }

    pub fn save_profile(&self, profile: &Map<String, Value>) -> Result<()> {
        self.put(PROFILE, "", Some(&Value::Object(profile.clone())))
    }

    pub fn forget(&self) -> Result<bool> {
        self.store
            .write(|tx| Ok(tx.execute("DELETE FROM local WHERE mid = ?", [self.mid])? > 0))
    }
}
