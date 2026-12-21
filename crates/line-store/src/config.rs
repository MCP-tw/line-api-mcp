use std::collections::BTreeMap;

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{Map, Value};

use crate::{now_ms, now_secs, Result, Store};

pub const REVISION_KEY: &str = "REVISION_KEY";
pub const E2EE_KEY: &str = "function.e2ee";
pub const FLOW_KEYS: [(i32, &str); 4] = [
    (1, "function.media.message.flow.v2.image"),
    (2, "function.media.message.flow.v2.video"),
    (3, "function.media.message.flow.v2.audio"),
    (14, "function.media.message.flow.v2.file"),
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MediaFlow {
    pub image: i64,
    pub video: i64,
    pub audio: i64,
    pub file: i64,
    pub expires_at: i64,
}

impl MediaFlow {
    pub fn for_content_type(&self, content_type: i32) -> Option<i64> {
        match content_type {
            1 => Some(self.image),
            2 => Some(self.video),
            3 => Some(self.audio),
            14 => Some(self.file),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObsTable {
    ObsId,
    Encryption,
}

impl ObsTable {
    pub fn name(self) -> &'static str {
        match self {
            Self::ObsId => "message_content_obs_id_cache",
            Self::Encryption => "message_content_encryption_cache",
        }
    }
}

pub struct AccountConfig {
    store: Store,
    mid: String,
    current: BTreeMap<String, String>,
    pub revision: i64,
    pub loaded: bool,
}

impl AccountConfig {
    pub(crate) fn load(store: Store, mid: &str) -> Result<Self> {
        let current = store.read(|c| stored_map(c, mid))?;
        Ok(Self {
            store,
            mid: mid.to_string(),
            loaded: !current.is_empty(),
            current,
            revision: 0,
        })
    }

    pub fn current(&self) -> &BTreeMap<String, String> {
        &self.current
    }

    pub fn flag(&self, key: &str) -> bool {
        self.current.get(key).is_some_and(|v| v == "Y")
    }

    pub fn apply_configurations(
        &mut self,
        revision: i64,
        config_map: &BTreeMap<String, String>,
    ) -> Result<bool> {
        if config_map.is_empty() {
            return Ok(false);
        }
        let old_flags: Vec<bool> = FLOW_KEYS.iter().map(|(_, k)| self.flag(k)).collect();
        let mid = self.mid.as_str();
        self.store.write(|tx| {
            let mut stored = stored_map(tx, mid)?;
            stored.extend(config_map.iter().map(|(k, v)| (k.clone(), v.clone())));
            tx.execute(
                "INSERT INTO config (mid, config_map, revision, saved_at) VALUES (?1, ?2, ?3, ?4) \
                 ON CONFLICT (mid) DO UPDATE SET config_map = ?2, revision = ?3, saved_at = ?4",
                params![mid, serde_json::to_string(&stored)?, revision, now_secs()],
            )?;
            Ok(())
        })?;
        self.current = config_map.clone();
        self.revision = revision;
        self.loaded = true;
        if FLOW_KEYS
            .iter()
            .zip(old_flags)
            .any(|((_, k), old)| self.flag(k) != old)
        {
            self.clear_media_flows()?;
        }
        Ok(true)
    }

    pub fn set_value(&mut self, key: &str, value: &str) -> Result<()> {
        let mid = self.mid.as_str();
        self.current = self.store.write(|tx| {
            let mut stored = stored_map(tx, mid)?;
            stored.insert(key.to_string(), value.to_string());
            tx.execute(
                "INSERT INTO config (mid, config_map) VALUES (?1, ?2) ON CONFLICT (mid) DO UPDATE SET config_map = ?2",
                params![mid, serde_json::to_string(&stored)?],
            )?;
            Ok(stored)
        })?;
        Ok(())
    }

    pub fn set_enable_e2ee(&mut self, enabled: bool) -> Result<()> {
        self.set_value(E2EE_KEY, if enabled { "Y" } else { "N" })
    }

    pub fn e2ee_enable(&self) -> Result<bool> {
        self.store.read(|c| {
            Ok(c.query_row(
                "SELECT e2ee_enable FROM config WHERE mid = ?",
                [&self.mid],
                |r| r.get(0),
            )
            .optional()?
            .unwrap_or(false))
        })
    }

    pub fn set_e2ee_enable(&self, enabled: bool) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT INTO config (mid, e2ee_enable) VALUES (?1, ?2) ON CONFLICT (mid) DO UPDATE SET e2ee_enable = ?2",
                params![self.mid, enabled],
            )?;
            Ok(())
        })
    }

    pub fn e2ee_send_enabled(&self) -> Result<bool> {
        Ok(self.e2ee_enable()? && self.flag(E2EE_KEY))
    }

    pub fn media_flow(&self, chat_mid: &str, now: Option<i64>) -> Result<Option<MediaFlow>> {
        let now = now.unwrap_or_else(now_ms);
        self.store.read(|c| {
            Ok(c.query_row(
                "SELECT image, video, audio, file, expires_at FROM media_flow \
                 WHERE mid = ? AND chat_mid = ? AND expires_at > ?",
                params![self.mid, chat_mid, now],
                |r| {
                    Ok(MediaFlow {
                        image: r.get(0)?,
                        video: r.get(1)?,
                        audio: r.get(2)?,
                        file: r.get(3)?,
                        expires_at: r.get(4)?,
                    })
                },
            )
            .optional()?)
        })
    }

    pub fn save_media_flow(&self, chat_mid: &str, flow: &MediaFlow) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT OR REPLACE INTO media_flow (mid, chat_mid, image, video, audio, file, expires_at) \
                 VALUES (?, ?, ?, ?, ?, ?, ?)",
                params![
                    self.mid,
                    chat_mid,
                    flow.image,
                    flow.video,
                    flow.audio,
                    flow.file,
                    flow.expires_at
                ],
            )?;
            Ok(())
        })
    }

    pub fn delete_media_flow(&self, chat_mid: &str) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "DELETE FROM media_flow WHERE mid = ? AND chat_mid = ?",
                params![self.mid, chat_mid],
            )?;
            Ok(())
        })
    }

    pub fn clear_media_flows(&self) -> Result<()> {
        self.store.write(|tx| {
            tx.execute("DELETE FROM media_flow WHERE mid = ?", [&self.mid])?;
            Ok(())
        })
    }

    pub fn obs_cache_find(
        &self,
        table: ObsTable,
        sampled: &str,
        file_hash: &str,
    ) -> Result<Option<Map<String, Value>>> {
        self.store.read(|c| {
            let row: Option<String> = c
                .query_row(
                    "SELECT (SELECT row FROM obs_cache WHERE mid = ?1 AND tbl = ?2 AND file_hash = ?4) FROM obs_cache \
                     WHERE mid = ?1 AND tbl = ?2 AND sampled_data_hash = ?3 LIMIT 1",
                    params![self.mid, table.name(), sampled, file_hash],
                    |r| r.get(0),
                )
                .optional()?
                .flatten();
            row.map(|s| Ok(serde_json::from_str(&s)?)).transpose()
        })
    }

    pub fn obs_cache_put(&self, table: ObsTable, row: &Map<String, Value>) -> Result<()> {
        let text = |k: &str| {
            row.get(k)
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_string()
        };
        self.store.write(|tx| {
            tx.execute(
                "INSERT OR REPLACE INTO obs_cache (mid, tbl, file_hash, sampled_data_hash, row) VALUES (?, ?, ?, ?, ?)",
                params![
                    self.mid,
                    table.name(),
                    text("file_hash"),
                    text("sampled_data_hash"),
                    serde_json::to_string(row)?
                ],
            )?;
            Ok(())
        })
    }
}

pub(crate) fn forget(store: &Store, mid: &str) -> Result<bool> {
    store.write(|tx| {
        let mut n = 0;
        for table in ["config", "media_flow", "obs_cache"] {
            n += tx.execute(&format!("DELETE FROM {table} WHERE mid = ?"), [mid])?;
        }
        Ok(n > 0)
    })
}

fn stored_map(c: &Connection, mid: &str) -> Result<BTreeMap<String, String>> {
    let raw: Option<String> = c
        .query_row("SELECT config_map FROM config WHERE mid = ?", [mid], |r| {
            r.get(0)
        })
        .optional()?;
    Ok(raw
        .map(|s| serde_json::from_str(&s))
        .transpose()?
        .unwrap_or_default())
}
