use std::collections::BTreeMap;

use rusqlite::{params, params_from_iter, Connection, OptionalExtension, Row};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::{now_ms, Error, Result, Store};

pub const CHAT_TYPE: [(char, i64); 3] = [('u', 1), ('r', 2), ('c', 3)];
pub const FULL_SYNC_CATEGORIES: [&str; 18] = [
    "profile",
    "extended_profile",
    "settings",
    "general_storage_settings",
    "contact",
    "group",
    "message",
    "announcement",
    "chat_room_bgm",
    "read_count",
    "lyp_premium_user_status",
    "ai_assistant_subscription_status",
    "ai_subscription_status",
    "multi_profile",
    "premium_backup_status",
    "message_request_box",
    "gcs",
    "scheduled_message",
];
const TABLES: [&str; 6] = [
    "sync_state",
    "full_sync",
    "chat",
    "chat_history",
    "uen_job",
    "reactions",
];
const PREDEFINED_REACTION: [(i64, &str); 6] = [
    (2, "nice"),
    (3, "love"),
    (4, "fun"),
    (5, "amazing"),
    (6, "sad"),
    (7, "omg"),
];

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SyncState {
    pub local_revision: i64,
    pub global_revision: i64,
    pub individual_revision: i64,
    pub initial_full_sync_prepared: bool,
    pub other_full_sync_requested: bool,
    pub last_partial_full_syncs: BTreeMap<i64, i64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SyncProgress {
    pub retry: i64,
    pub api: bool,
}

impl Default for SyncProgress {
    fn default() -> Self {
        Self {
            retry: 0,
            api: true,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FullSync {
    pub next_local_revision: i64,
    pub trigger_reasons: Vec<i64>,
    pub categories: Vec<String>,
    pub requested_at: i64,
    pub progress: BTreeMap<String, SyncProgress>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Chat {
    pub chat_id: String,
    pub chat_type: Option<i64>,
    pub last_from_mid: Option<String>,
    pub last_message: Option<String>,
    pub last_message_id: Option<String>,
    pub last_created_time: Option<i64>,
    pub message_count: i64,
    pub read_message_count: i64,
    pub read_up: Option<String>,
    pub is_archived: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct HistoryRow {
    pub local_id: i64,
    pub server_id: String,
    pub chat_id: String,
    pub from_mid: Option<String>,
    pub content_type: Option<i64>,
    pub content: Option<String>,
    pub created_time: Option<i64>,
    pub delivered_time: Option<i64>,
    pub parameter: Option<String>,
    pub message: Value,
    pub kind: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reaction {
    pub member_id: String,
    pub reaction_time_millis: i64,
    pub reaction_type: String,
    pub custom_reaction: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StickerUsage {
    pub package_id: String,
    pub sticker_id: String,
    pub count: i64,
    pub last_used_ms: i64,
}

pub fn chat_id_of(message: &Value, me: &str) -> Option<String> {
    let to = text(message.get("to")).filter(|t| !t.is_empty())?;
    if to.starts_with(['u', 'U']) {
        let from = text(message.get("from"));
        return if from.as_deref() == Some(me) {
            Some(to)
        } else {
            from
        };
    }
    Some(to)
}

pub fn preview(message: &Value) -> String {
    match message.get("text").and_then(Value::as_str) {
        Some(t) if !t.is_empty() => t.to_string(),
        _ => format!("[type {}]", int(message.get("contentType"))),
    }
}

pub fn paid_reaction_json(
    product_id: &str,
    emoji_id: &str,
    resource_type: i64,
    version: i64,
) -> String {
    json!({"paidReactionType": {"productId": product_id, "emojiId": emoji_id,
                                "resourceType": resource_type, "version": version}})
    .to_string()
}

pub fn message_reactions(message: &Value) -> Result<Vec<Reaction>> {
    let mut out = Vec::new();
    for gf in message
        .get("reactions")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let member = text(field(gf, 1, "fromUserMid")).unwrap_or_default();
        let at = int(field(gf, 2, "atMillis"));
        let hf = field(gf, 3, "reactionType");
        let predefined = hf
            .and_then(|h| field(h, 1, "predefinedReactionType"))
            .filter(|v| !v.is_null());
        let paid = hf
            .and_then(|h| field(h, 2, "paidReactionType"))
            .filter(|v| !v.is_null());
        if let Some(pre) = predefined {
            let code = int(Some(pre));
            let kind = PREDEFINED_REACTION
                .iter()
                .find(|(c, _)| *c == code)
                .map(|(_, k)| *k)
                .ok_or_else(|| {
                    Error::Invalid(format!("unknown predefined reaction type {code}"))
                })?;
            out.push(Reaction {
                member_id: member,
                reaction_time_millis: at,
                reaction_type: kind.into(),
                custom_reaction: None,
            });
        } else if let Some(paid) = paid {
            let rt = int(field(paid, 3, "resourceType"));
            let custom = paid_reaction_json(
                &text(field(paid, 1, "productId")).unwrap_or_else(|| "None".into()),
                &text(field(paid, 2, "emojiId")).unwrap_or_else(|| "None".into()),
                if matches!(rt, 1 | 2) { rt } else { 1 },
                int(field(paid, 4, "version")),
            );
            out.push(Reaction {
                member_id: member,
                reaction_time_millis: at,
                reaction_type: String::new(),
                custom_reaction: Some(custom),
            });
        }
    }
    Ok(out)
}

pub struct Messages<'a> {
    store: &'a Store,
    mid: &'a str,
}

impl<'a> Messages<'a> {
    pub(crate) fn new(store: &'a Store, mid: &'a str) -> Self {
        Self { store, mid }
    }

    pub fn sync_state(&self) -> Result<SyncState> {
        self.store.read(|c| sync_state(c, self.mid))
    }

    pub fn update_sync_state(&self, f: impl FnOnce(&mut SyncState)) -> Result<SyncState> {
        self.store.write(|tx| {
            let mut s = sync_state(tx, self.mid)?;
            f(&mut s);
            let partial: BTreeMap<String, i64> = s
                .last_partial_full_syncs
                .iter()
                .map(|(k, v)| (k.to_string(), *v))
                .collect();
            tx.execute(
                "INSERT OR REPLACE INTO sync_state (mid, local_revision, global_revision, individual_revision, \
                 initial_full_sync_prepared, other_full_sync_requested, last_partial_full_syncs) \
                 VALUES (?, ?, ?, ?, ?, ?, ?)",
                params![
                    self.mid,
                    s.local_revision,
                    s.global_revision,
                    s.individual_revision,
                    s.initial_full_sync_prepared,
                    s.other_full_sync_requested,
                    serde_json::to_string(&partial)?
                ],
            )?;
            Ok(s)
        })
    }

    pub fn full_sync(&self) -> Result<Option<FullSync>> {
        self.store.read(|c| {
            let row = c
                .query_row(
                    "SELECT next_local_revision, trigger_reasons, categories, requested_at, progress \
                     FROM full_sync WHERE mid = ?",
                    [self.mid],
                    |r| {
                        Ok((
                            r.get(0)?,
                            r.get::<_, String>(1)?,
                            r.get::<_, String>(2)?,
                            r.get(3)?,
                            r.get::<_, String>(4)?,
                        ))
                    },
                )
                .optional()?;
            row.map(|(next_local_revision, reasons, categories, requested_at, progress)| {
                Ok(FullSync {
                    next_local_revision,
                    trigger_reasons: serde_json::from_str(&reasons)?,
                    categories: serde_json::from_str(&categories)?,
                    requested_at,
                    progress: serde_json::from_str(&progress)?,
                })
            })
            .transpose()
        })
    }

    pub fn save_full_sync(
        &self,
        next_local_revision: i64,
        trigger_reasons: &[i64],
        categories: &[String],
        progress: Option<&BTreeMap<String, SyncProgress>>,
    ) -> Result<()> {
        let progress = match progress {
            Some(p) => p.clone(),
            None => categories
                .iter()
                .map(|c| (c.clone(), SyncProgress::default()))
                .collect(),
        };
        self.store.write(|tx| {
            tx.execute(
                "INSERT OR REPLACE INTO full_sync (mid, next_local_revision, trigger_reasons, categories, requested_at, \
                 progress) VALUES (?, ?, ?, ?, ?, ?)",
                params![
                    self.mid,
                    next_local_revision,
                    serde_json::to_string(trigger_reasons)?,
                    serde_json::to_string(categories)?,
                    now_ms(),
                    serde_json::to_string(&progress)?
                ],
            )?;
            Ok(())
        })
    }

    pub fn put_uen_job(&self, key: &str, execution_time: i64) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT OR REPLACE INTO uen_job (mid, job_key, execution_time) VALUES (?, ?, ?)",
                params![self.mid, key, execution_time],
            )?;
            Ok(())
        })
    }

    pub fn uen_jobs(&self) -> Result<BTreeMap<String, i64>> {
        self.store.read(|c| {
            let mut stmt =
                c.prepare_cached("SELECT job_key, execution_time FROM uen_job WHERE mid = ?")?;
            let rows = stmt.query_map([self.mid], |r| Ok((r.get(0)?, r.get(1)?)))?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn add_message(
        &self,
        chat_id: &str,
        message: &Value,
        count_unread: bool,
        update_last: bool,
    ) -> Result<bool> {
        let id = text(message.get("id")).unwrap_or_default();
        if id.is_empty() {
            return Ok(false);
        }
        let reactions = message_reactions(message)?;
        let created = int(message.get("createdTime"));
        let from = text(message.get("from"));
        let delivered = Some(int(message.get("deliveredTime"))).filter(|t| *t != 0);
        self.store.write(|tx| {
            self.ensure_chat_in(tx, chat_id)?;
            self.replace_reactions(tx, &id, chat_id, &reactions)?;
            let inserted = tx.execute(
                "INSERT OR IGNORE INTO chat_history (mid, server_id, chat_id, from_mid, type, content, created_time, \
                 delivered_time, parameter, message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                params![
                    self.mid,
                    id,
                    chat_id,
                    from,
                    int(message.get("contentType")),
                    message.get("text").and_then(Value::as_str),
                    created,
                    delivered,
                    metadata(message),
                    message.to_string()
                ],
            )?;
            if inserted == 0 {
                return Ok(false);
            }
            if update_last {
                tx.execute(
                    "UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ?, last_created_time = ? \
                     WHERE mid = ? AND chat_id = ? AND (last_created_time IS NULL OR last_created_time <= ?)",
                    params![from, preview(message), id, created, self.mid, chat_id, created],
                )?;
            }
            if count_unread {
                tx.execute(
                    "UPDATE chat SET message_count = message_count + 1 WHERE mid = ? AND chat_id = ?",
                    params![self.mid, chat_id],
                )?;
            }
            Ok(true)
        })
    }

    pub fn write_synced_chat(
        &self,
        chat_id: &str,
        chat_type: i64,
        last_seen_id: i64,
        delivered_time: Option<i64>,
        hidden: bool,
    ) -> Result<()> {
        self.store.write(|tx| {
            self.ensure_chat_in(tx, chat_id)?;
            let total: i64 = tx.query_row(
                "SELECT COUNT(*) FROM chat_history WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
                |r| r.get(0),
            )?;
            let unread: i64 = tx.query_row(
                "SELECT COUNT(*) FROM chat_history WHERE mid = ?1 AND chat_id = ?2 AND \
                 (from_mid IS NULL OR from_mid != ?1) AND CAST(server_id AS INTEGER) > ?3",
                params![self.mid, chat_id, last_seen_id],
                |r| r.get(0),
            )?;
            let last = tx
                .query_row(
                    "SELECT server_id, from_mid, message, created_time FROM chat_history WHERE mid = ? AND chat_id = ? \
                     ORDER BY created_time DESC, server_id DESC LIMIT 1",
                    params![self.mid, chat_id],
                    |r| Ok(LastRow { server_id: r.get(0)?, from_mid: r.get(1)?, message: r.get(2)?, created_time: r.get(3)? }),
                )
                .optional()?;
            let newest = last.as_ref().and_then(|l| l.created_time).unwrap_or(0);
            let when = Some(delivered_time.unwrap_or(0).max(newest)).filter(|t| *t != 0);
            tx.execute(
                "UPDATE chat SET type = ?, message_count = ?, read_message_count = ?, read_up = ?, is_archived = ?, \
                 last_created_time = COALESCE(?, last_created_time) WHERE mid = ? AND chat_id = ?",
                params![chat_type, total, total - unread, last_seen_id.to_string(), hidden, when, self.mid, chat_id],
            )?;
            if let Some(l) = last {
                tx.execute(
                    "UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ? WHERE mid = ? AND chat_id = ?",
                    params![l.from_mid, preview(&parse(&l.message)?), l.server_id, self.mid, chat_id],
                )?;
            }
            Ok(())
        })
    }

    pub fn create_chat_if_missing(&self, chat_id: &str, created_time: Option<i64>) -> Result<bool> {
        self.store.write(|tx| {
            Ok(tx.execute(
                "INSERT OR IGNORE INTO chat (mid, chat_id, type, last_created_time) VALUES (?, ?, ?, ?)",
                params![self.mid, chat_id, chat_type(chat_id), created_time.filter(|t| *t != 0)],
            )? > 0)
        })
    }

    pub fn delete_chat(&self, chat_id: &str) -> Result<usize> {
        self.store.write(|tx| {
            tx.execute(
                "DELETE FROM reactions WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?;
            let n = tx.execute(
                "DELETE FROM chat_history WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?;
            Ok(n + tx.execute(
                "DELETE FROM chat WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?)
        })
    }

    pub fn unsend_message(&self, server_id: &str, kind: &str) -> Result<Option<Value>> {
        self.store.write(|tx| {
            let Some(row) = self.row_in(tx, server_id)? else { return Ok(None) };
            if row.kind.as_deref().is_some_and(|k| !k.is_empty()) {
                return Ok(None);
            }
            if let Ok(sid) = server_id.parse::<i64>() {
                tx.execute("DELETE FROM reactions WHERE mid = ? AND server_message_id = ?", params![self.mid, sid])?;
            }
            let old = row.message.clone();
            let mut new: Map<String, Value> = old
                .as_object()
                .into_iter()
                .flatten()
                .filter(|(k, _)| !matches!(k.as_str(), "text" | "contentMetadata" | "chunks" | "location"))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect();
            new.insert("contentMetadata".into(), json!({}));
            new.insert("_unsent".into(), json!(kind));
            tx.execute(
                "UPDATE chat_history SET kind = ?, content = NULL, parameter = NULL, message = ? WHERE mid = ? AND server_id = ?",
                params![kind, Value::Object(new).to_string(), self.mid, server_id],
            )?;
            let chat_id = row.chat_id.as_str();
            let Some(latest) = self.latest_normal(tx, chat_id)? else {
                self.zero_chat(tx, Some(chat_id))?;
                return Ok(Some(old));
            };
            let read_up: Option<Option<String>> = tx
                .query_row("SELECT read_up FROM chat WHERE mid = ? AND chat_id = ?", params![self.mid, chat_id], |r| r.get(0))
                .optional()?;
            if let Some(read_up) = read_up {
                let mine = row.from_mid.as_deref().is_none_or(|f| f.is_empty() || f == self.mid);
                let read_up = read_up.and_then(|r| r.parse::<i64>().ok()).unwrap_or(0);
                let sid = server_id.parse::<i64>().map_err(|e| Error::Invalid(e.to_string()))?;
                let delta = if read_up >= sid || mine { 0 } else { -1 };
                self.set_last(tx, chat_id, &latest, delta)?;
            }
            Ok(Some(old))
        })
    }

    pub fn clear_chat_history(&self, chat_id: &str) -> Result<usize> {
        self.store.write(|tx| {
            tx.execute(
                "DELETE FROM reactions WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?;
            let n = tx.execute(
                "DELETE FROM chat_history WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?;
            self.zero_chat(tx, Some(chat_id))?;
            Ok(n)
        })
    }

    pub fn remove_all_messages(&self) -> Result<usize> {
        self.store.write(|tx| {
            tx.execute("DELETE FROM reactions WHERE mid = ?", [self.mid])?;
            let n = tx.execute("DELETE FROM chat_history WHERE mid = ?", [self.mid])?;
            self.zero_chat(tx, None)?;
            Ok(n)
        })
    }

    pub fn latest_server_id(&self, chat_id: &str) -> Result<i64> {
        self.store.read(|c| {
            let n: Option<i64> = c.query_row(
                "SELECT MAX(CAST(server_id AS INTEGER)) FROM chat_history WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
                |r| r.get(0),
            )?;
            Ok(n.unwrap_or(0))
        })
    }

    pub fn set_archived(&self, chat_id: &str, hidden: bool) -> Result<bool> {
        self.store.write(|tx| {
            Ok(tx.execute(
                "UPDATE chat SET is_archived = ?3 WHERE mid = ?1 AND chat_id = ?2 AND is_archived != ?3",
                params![self.mid, chat_id, hidden],
            )? > 0)
        })
    }

    pub fn own_sticker_usage(
        &self,
        limit: i64,
        since_ms: Option<i64>,
    ) -> Result<Vec<StickerUsage>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT CAST(json_extract(parameter, '$.STKPKGID') AS TEXT) AS p, \
                 CAST(json_extract(parameter, '$.STKID') AS TEXT) AS s, COUNT(*), MAX(created_time) \
                 FROM chat_history WHERE mid = ?1 AND from_mid = ?1 AND type = 7 AND (kind IS NULL OR kind = '') \
                 AND (?2 IS NULL OR created_time >= ?2) AND p IS NOT NULL AND s IS NOT NULL \
                 GROUP BY p, s ORDER BY COUNT(*) DESC, MAX(created_time) DESC LIMIT ?3",
            )?;
            let rows = stmt.query_map(params![self.mid, since_ms, limit.max(1)], |r| {
                Ok(StickerUsage {
                    package_id: r.get(0)?,
                    sticker_id: r.get(1)?,
                    count: r.get(2)?,
                    last_used_ms: r.get::<_, Option<i64>>(3)?.unwrap_or(0),
                })
            })?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn replace_message(
        &self,
        server_id: &str,
        message: &Value,
        recompute_last: bool,
    ) -> Result<bool> {
        self.store.write(|tx| {
            let chat_id: Option<String> = tx
                .query_row(
                    "SELECT chat_id FROM chat_history WHERE mid = ? AND server_id = ?",
                    params![self.mid, server_id],
                    |r| r.get(0),
                )
                .optional()?;
            let Some(chat_id) = chat_id else { return Ok(false) };
            tx.execute(
                "UPDATE chat_history SET content = ?, parameter = ?, message = ? WHERE mid = ? AND server_id = ?",
                params![
                    message.get("text").and_then(Value::as_str),
                    metadata(message),
                    message.to_string(),
                    self.mid,
                    server_id
                ],
            )?;
            if recompute_last {
                if let Some(latest) = self.latest_normal(tx, &chat_id)? {
                    self.set_last(tx, &chat_id, &latest, 0)?;
                }
            }
            Ok(true)
        })
    }

    pub fn row(&self, server_id: &str) -> Result<Option<HistoryRow>> {
        self.store.read(|c| self.row_in(c, server_id))
    }

    pub fn message_by_id(&self, chat_id: &str, server_id: &str) -> Result<Option<Value>> {
        self.store.read(|c| {
            let m: Option<String> = c
                .query_row(
                    "SELECT message FROM chat_history WHERE mid = ? AND chat_id = ? AND server_id = ? \
                     AND (kind IS NULL OR kind = '')",
                    params![self.mid, chat_id, server_id],
                    |r| r.get(0),
                )
                .optional()?;
            m.filter(|m| !m.is_empty()).map(|m| parse(&m)).transpose()
        })
    }

    pub fn replace_with_failed(
        &self,
        server_id: &str,
        copy_key: &str,
        copy_message: &Value,
        parameter: &Value,
        created_time: i64,
    ) -> Result<bool> {
        self.store.write(|tx| {
            let Some(row) = self.row_in(tx, server_id)? else { return Ok(false) };
            let chat_id = row.chat_id.as_str();
            let latest = self.latest_normal(tx, chat_id)?;
            let read_up: Option<Option<String>> = tx
                .query_row("SELECT read_up FROM chat WHERE mid = ? AND chat_id = ?", params![self.mid, chat_id], |r| r.get(0))
                .optional()?;
            tx.execute("DELETE FROM chat_history WHERE mid = ? AND server_id = ?", params![self.mid, server_id])?;
            if let Ok(sid) = server_id.parse::<i64>() {
                tx.execute("DELETE FROM reactions WHERE mid = ? AND server_message_id = ?", params![self.mid, sid])?;
            }
            if latest.is_some_and(|l| l.server_id == server_id) {
                match self.latest_normal(tx, chat_id)? {
                    Some(now) => self.set_last(tx, chat_id, &now, 0)?,
                    None => self.zero_chat(tx, Some(chat_id))?,
                }
            }
            if read_up.flatten().as_deref() == Some(server_id) {
                let t = row.created_time.unwrap_or(0);
                let prev: Option<String> = tx
                    .query_row(
                        "SELECT server_id FROM chat_history WHERE mid = ?1 AND chat_id = ?2 AND from_mid != ?1 \
                         AND kind IS NULL AND (created_time < ?3 OR (created_time = ?3 AND rowid < ?4)) \
                         ORDER BY created_time DESC, rowid DESC LIMIT 1",
                        params![self.mid, chat_id, t, row.local_id],
                        |r| r.get(0),
                    )
                    .optional()?;
                if let Some(prev) = prev {
                    tx.execute("UPDATE chat SET read_up = ? WHERE mid = ? AND chat_id = ?", params![prev, self.mid, chat_id])?;
                }
            }
            tx.execute(
                "INSERT OR REPLACE INTO chat_history (mid, server_id, chat_id, from_mid, type, content, created_time, \
                 delivered_time, parameter, message, kind, status) VALUES (?1, ?2, ?3, ?1, ?4, ?5, ?6, ?7, ?8, ?9, ?10, 'FAILED')",
                params![
                    self.mid,
                    copy_key,
                    chat_id,
                    row.content_type,
                    row.content,
                    created_time,
                    row.delivered_time,
                    parameter.to_string(),
                    copy_message.to_string(),
                    row.kind
                ],
            )?;
            Ok(true)
        })
    }

    pub fn put_reaction(&self, server_id: i64, chat_id: &str, reaction: &Reaction) -> Result<()> {
        self.store
            .write(|tx| put_reaction(tx, self.mid, server_id, chat_id, reaction))
    }

    pub fn delete_reaction(&self, server_id: i64, member: &str) -> Result<usize> {
        self.store.write(|tx| {
            Ok(tx.execute(
                "DELETE FROM reactions WHERE mid = ? AND server_message_id = ? AND member_id = ?",
                params![self.mid, server_id, member],
            )?)
        })
    }

    pub fn reactions(&self, server_id: &str) -> Result<Vec<Reaction>> {
        let Ok(sid) = server_id.parse::<i64>() else {
            return Ok(Vec::new());
        };
        self.store.read(|c| reactions(c, self.mid, sid))
    }

    pub fn ensure_chat(&self, chat_id: &str) -> Result<()> {
        self.store.write(|tx| self.ensure_chat_in(tx, chat_id))
    }

    pub fn chat_ids(&self) -> Result<Vec<String>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached("SELECT chat_id FROM chat WHERE mid = ?")?;
            let rows = stmt.query_map([self.mid], |r| r.get(0))?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn clear_unread(&self, chat_id: &str, read_up: Option<&str>) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "UPDATE chat SET read_message_count = message_count WHERE mid = ? AND chat_id = ?",
                params![self.mid, chat_id],
            )?;
            if let Some(read_up) = read_up {
                tx.execute(
                    "UPDATE chat SET read_up = ? WHERE mid = ? AND chat_id = ?",
                    params![read_up, self.mid, chat_id],
                )?;
            }
            Ok(())
        })
    }

    pub fn chats(&self) -> Result<Vec<Chat>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(&format!(
                "{CHAT_SELECT} WHERE mid = ? ORDER BY last_created_time DESC"
            ))?;
            let rows = stmt.query_map([self.mid], chat_row)?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn chat(&self, chat_id: &str) -> Result<Option<Chat>> {
        self.store.read(|c| {
            Ok(c.query_row(
                &format!("{CHAT_SELECT} WHERE mid = ? AND chat_id = ?"),
                params![self.mid, chat_id],
                chat_row,
            )
            .optional()?)
        })
    }

    pub fn messages(
        &self,
        chat_id: &str,
        limit: i64,
        before: Option<(i64, &str)>,
    ) -> Result<Vec<Value>> {
        self.store.read(|c| {
            let raw: Vec<String> = match before {
                None => {
                    let mut stmt = c.prepare_cached(
                        "SELECT message FROM chat_history WHERE mid = ? AND chat_id = ? \
                         ORDER BY created_time DESC, server_id DESC LIMIT ?",
                    )?;
                    let rows = stmt.query_map(params![self.mid, chat_id, limit], |r| r.get(0))?;
                    rows.collect::<rusqlite::Result<_>>()?
                }
                Some((t, sid)) => {
                    let mut stmt = c.prepare_cached(
                        "SELECT message FROM chat_history WHERE mid = ?1 AND chat_id = ?2 AND \
                         (created_time < ?3 OR (created_time = ?3 AND server_id < ?4)) \
                         ORDER BY created_time DESC, server_id DESC LIMIT ?5",
                    )?;
                    let rows = stmt.query_map(params![self.mid, chat_id, t, sid, limit], |r| r.get(0))?;
                    rows.collect::<rusqlite::Result<_>>()?
                }
            };
            raw.iter()
                .map(|s| {
                    let mut m = parse(s)?;
                    let sid = m
                        .get("id")
                        .and_then(|v| text(Some(v)))
                        .and_then(|s| s.parse::<i64>().ok());
                    let rs = match sid {
                        Some(sid) => reactions(c, self.mid, sid)?,
                        None => Vec::new(),
                    };
                    if let (false, Some(obj)) = (rs.is_empty(), m.as_object_mut()) {
                        let list = rs.into_iter().map(|r| {
                            json!({"member_id": r.member_id, "reaction_time_millis": r.reaction_time_millis,
                                   "reaction_type": r.reaction_type, "custom_reaction": r.custom_reaction})
                        });
                        obj.insert("_reactions".into(), Value::Array(list.collect()));
                    }
                    Ok(m)
                })
                .collect()
        })
    }

    pub fn last_rowid(&self) -> Result<i64> {
        self.store.read(|c| {
            Ok(c.query_row(
                "SELECT COALESCE(MAX(rowid), 0) FROM chat_history",
                [],
                |r| r.get(0),
            )?)
        })
    }

    pub fn new_messages(
        &self,
        after_rowid: i64,
        chat_ids: Option<&[String]>,
    ) -> Result<(i64, Vec<(String, Value)>)> {
        self.store.read(|c| {
            let last: i64 = c.query_row("SELECT COALESCE(MAX(rowid), 0) FROM chat_history", [], |r| r.get(0))?;
            if last <= after_rowid || chat_ids.is_some_and(<[String]>::is_empty) {
                return Ok((last, Vec::new()));
            }
            let filter = chat_ids.map_or(String::new(), |ids| format!("AND chat_id IN ({}) ", vec!["?"; ids.len()].join(",")));
            let sql = format!(
                "SELECT chat_id, message FROM chat_history WHERE rowid > ? AND rowid <= ? AND mid = ? {filter}ORDER BY rowid"
            );
            let mut args: Vec<rusqlite::types::Value> = vec![after_rowid.into(), last.into(), self.mid.to_string().into()];
            args.extend(chat_ids.into_iter().flatten().map(|id| id.clone().into()));
            let mut stmt = c.prepare(&sql)?;
            let rows = stmt.query_map(params_from_iter(args), |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
            let out = rows
                .map(|row| {
                    let (chat, m) = row?;
                    Ok((chat, parse(&m)?))
                })
                .collect::<Result<_>>()?;
            Ok((last, out))
        })
    }

    pub fn set_parameter(&self, server_id: &str, key: &str, value: &str) -> Result<bool> {
        self.store.write(|tx| {
            let par: Option<Option<String>> = tx
                .query_row(
                    "SELECT parameter FROM chat_history WHERE mid = ? AND server_id = ?",
                    params![self.mid, server_id],
                    |r| r.get(0),
                )
                .optional()?;
            let Some(par) = par else { return Ok(false) };
            let mut map = match par.as_deref().map(serde_json::from_str::<Value>) {
                Some(Ok(Value::Object(m))) => m,
                _ => Map::new(),
            };
            map.insert(key.into(), json!(value));
            tx.execute(
                "UPDATE chat_history SET parameter = ? WHERE mid = ? AND server_id = ?",
                params![Value::Object(map).to_string(), self.mid, server_id],
            )?;
            Ok(true)
        })
    }

    pub fn message(&self, server_id: &str) -> Result<Option<Value>> {
        self.store.read(|c| {
            let m: Option<String> = c
                .query_row(
                    "SELECT message FROM chat_history WHERE mid = ? AND server_id = ?",
                    params![self.mid, server_id],
                    |r| r.get(0),
                )
                .optional()?;
            m.map(|m| parse(&m)).transpose()
        })
    }

    pub fn forget(&self) -> Result<bool> {
        self.store.write(|tx| {
            let mut n = 0;
            for t in TABLES {
                n += tx.execute(&format!("DELETE FROM {t} WHERE mid = ?"), [self.mid])?;
            }
            Ok(n > 0)
        })
    }

    fn ensure_chat_in(&self, c: &Connection, chat_id: &str) -> Result<()> {
        c.execute(
            "INSERT OR IGNORE INTO chat (mid, chat_id, type) VALUES (?, ?, ?)",
            params![self.mid, chat_id, chat_type(chat_id)],
        )?;
        Ok(())
    }

    fn row_in(&self, c: &Connection, server_id: &str) -> Result<Option<HistoryRow>> {
        let row = c
            .query_row(
                "SELECT rowid, server_id, chat_id, from_mid, type, content, created_time, delivered_time, parameter, \
                 message, kind, status FROM chat_history WHERE mid = ? AND server_id = ?",
                params![self.mid, server_id],
                |r| {
                    Ok((
                        HistoryRow {
                            local_id: r.get(0)?,
                            server_id: r.get(1)?,
                            chat_id: r.get(2)?,
                            from_mid: r.get(3)?,
                            content_type: r.get(4)?,
                            content: r.get(5)?,
                            created_time: r.get(6)?,
                            delivered_time: r.get(7)?,
                            parameter: r.get(8)?,
                            message: Value::Null,
                            kind: r.get(10)?,
                            status: r.get(11)?,
                        },
                        r.get::<_, String>(9)?,
                    ))
                },
            )
            .optional()?;
        row.map(|(mut h, m)| {
            h.message = parse(&m)?;
            Ok(h)
        })
        .transpose()
    }

    fn latest_normal(&self, c: &Connection, chat_id: &str) -> Result<Option<LastRow>> {
        Ok(c.query_row(
            "SELECT server_id, from_mid, message, created_time FROM chat_history WHERE mid = ? AND chat_id = ? \
             AND kind IS NULL AND status IS NULL ORDER BY created_time DESC, server_id DESC LIMIT 1",
            params![self.mid, chat_id],
            |r| {
                Ok(LastRow {
                    server_id: r.get(0)?,
                    from_mid: r.get(1)?,
                    message: r.get(2)?,
                    created_time: r.get(3)?,
                })
            },
        )
        .optional()?)
    }

    fn zero_chat(&self, c: &Connection, chat_id: Option<&str>) -> Result<()> {
        c.execute(
            "UPDATE chat SET last_message = NULL, last_message_id = NULL, last_from_mid = NULL, message_count = 0, \
             read_message_count = 0 WHERE mid = ?1 AND (?2 IS NULL OR chat_id = ?2)",
            params![self.mid, chat_id],
        )?;
        Ok(())
    }

    fn set_last(
        &self,
        c: &Connection,
        chat_id: &str,
        row: &LastRow,
        count_delta: i64,
    ) -> Result<()> {
        c.execute(
            "UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ?, \
             last_created_time = COALESCE(?, last_created_time), message_count = MAX(message_count + ?, 0) \
             WHERE mid = ? AND chat_id = ?",
            params![
                row.from_mid,
                preview(&parse(&row.message)?),
                row.server_id,
                row.created_time,
                count_delta,
                self.mid,
                chat_id
            ],
        )?;
        Ok(())
    }

    fn replace_reactions(
        &self,
        c: &Connection,
        server_id: &str,
        chat_id: &str,
        rows: &[Reaction],
    ) -> Result<()> {
        let Ok(sid) = server_id.parse::<i64>() else {
            return Ok(());
        };
        c.execute(
            "DELETE FROM reactions WHERE mid = ? AND server_message_id = ?",
            params![self.mid, sid],
        )?;
        rows.iter()
            .try_for_each(|r| put_reaction(c, self.mid, sid, chat_id, r))
    }
}

struct LastRow {
    server_id: String,
    from_mid: Option<String>,
    message: String,
    created_time: Option<i64>,
}

const CHAT_SELECT: &str =
    "SELECT chat_id, type, last_from_mid, last_message, last_message_id, last_created_time, \
                           message_count, read_message_count, read_up, is_archived FROM chat";

fn chat_row(r: &Row) -> rusqlite::Result<Chat> {
    Ok(Chat {
        chat_id: r.get(0)?,
        chat_type: r.get(1)?,
        last_from_mid: r.get(2)?,
        last_message: r.get(3)?,
        last_message_id: r.get(4)?,
        last_created_time: r.get(5)?,
        message_count: r.get(6)?,
        read_message_count: r.get(7)?,
        read_up: r.get(8)?,
        is_archived: r.get(9)?,
    })
}

fn sync_state(c: &Connection, mid: &str) -> Result<SyncState> {
    let row = c
        .query_row(
            "SELECT local_revision, global_revision, individual_revision, initial_full_sync_prepared, \
             other_full_sync_requested, last_partial_full_syncs FROM sync_state WHERE mid = ?",
            [mid],
            |r| {
                Ok((
                    SyncState {
                        local_revision: r.get(0)?,
                        global_revision: r.get(1)?,
                        individual_revision: r.get(2)?,
                        initial_full_sync_prepared: r.get(3)?,
                        other_full_sync_requested: r.get(4)?,
                        last_partial_full_syncs: BTreeMap::new(),
                    },
                    r.get::<_, String>(5)?,
                ))
            },
        )
        .optional()?;
    let Some((mut s, partial)) = row else {
        return Ok(SyncState::default());
    };
    let partial: BTreeMap<String, i64> = serde_json::from_str(&partial)?;
    s.last_partial_full_syncs = partial
        .into_iter()
        .filter_map(|(k, v)| Some((k.parse().ok()?, v)))
        .collect();
    Ok(s)
}

fn reactions(c: &Connection, mid: &str, sid: i64) -> Result<Vec<Reaction>> {
    let mut stmt = c.prepare_cached(
        "SELECT member_id, reaction_time_millis, reaction_type, custom_reaction FROM reactions \
         WHERE mid = ? AND server_message_id = ? ORDER BY reaction_time_millis DESC",
    )?;
    let rows = stmt.query_map(params![mid, sid], |r| {
        Ok(Reaction {
            member_id: r.get(0)?,
            reaction_time_millis: r.get(1)?,
            reaction_type: r.get(2)?,
            custom_reaction: r.get(3)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn put_reaction(c: &Connection, mid: &str, sid: i64, chat_id: &str, r: &Reaction) -> Result<()> {
    c.execute(
        "INSERT OR REPLACE INTO reactions (mid, server_message_id, member_id, chat_id, reaction_time_millis, \
         reaction_type, custom_reaction) VALUES (?, ?, ?, ?, ?, ?, ?)",
        params![
            mid,
            sid,
            r.member_id,
            chat_id,
            r.reaction_time_millis,
            r.reaction_type,
            r.custom_reaction
        ],
    )?;
    Ok(())
}

fn chat_type(chat_id: &str) -> Option<i64> {
    let first = chat_id.chars().next()?.to_ascii_lowercase();
    CHAT_TYPE.iter().find(|(c, _)| *c == first).map(|(_, t)| *t)
}

fn metadata(message: &Value) -> String {
    match message.get("contentMetadata") {
        Some(m @ Value::Object(_)) => m.to_string(),
        _ => "{}".into(),
    }
}

fn parse(s: &str) -> Result<Value> {
    Ok(serde_json::from_str(s)?)
}

fn field<'v>(v: &'v Value, id: u32, name: &str) -> Option<&'v Value> {
    let obj = v.as_object()?;
    obj.get(&format!("_{id}"))
        .or_else(|| obj.get(&id.to_string()))
        .or_else(|| obj.get(name))
}

fn text(v: Option<&Value>) -> Option<String> {
    match v? {
        Value::String(s) => Some(s.clone()),
        Value::Number(n) => Some(n.to_string()),
        _ => None,
    }
}

fn int(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f as i64))
            .unwrap_or(0),
        Some(Value::String(s)) => s.trim().parse().unwrap_or(0),
        Some(Value::Bool(b)) => *b as i64,
        _ => 0,
    }
}
