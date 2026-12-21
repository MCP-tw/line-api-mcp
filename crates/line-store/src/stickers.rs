use std::collections::HashMap;

use rusqlite::{params, OptionalExtension, Row};

use crate::{now_secs, Error, Result, Store};

pub const MAX_DESCRIPTION: usize = 200;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Package {
    pub package_id: String,
    pub name: Option<String>,
    pub version: Option<i64>,
    pub hash: String,
    pub resource_type: Option<i64>,
    pub granted_by_default: bool,
    pub valid_until: Option<i64>,
    pub availability: Option<i64>,
    pub fetched_at: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StickerImage {
    pub data: Vec<u8>,
    pub ext: String,
}

pub struct Stickers<'a> {
    store: &'a Store,
}

const PACKAGE_COLS: &str =
    "package_id, name, version, hash, resource_type, granted_by_default, valid_until, availability, fetched_at";

impl<'a> Stickers<'a> {
    pub(crate) fn new(store: &'a Store) -> Self {
        Self { store }
    }

    pub fn descriptions(&self) -> Result<HashMap<(String, String), String>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT package_id, sticker_id, description FROM sticker WHERE description IS NOT NULL",
            )?;
            let rows = stmt.query_map([], |r| Ok(((r.get(0)?, r.get(1)?), r.get(2)?)))?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn description(&self, package_id: &str, sticker_id: &str) -> Result<Option<String>> {
        self.store.read(|c| {
            Ok(c.query_row(
                "SELECT description FROM sticker WHERE package_id = ? AND sticker_id = ?",
                params![package_id, sticker_id],
                |r| r.get(0),
            )
            .optional()?
            .flatten())
        })
    }

    pub fn describe(
        &self,
        package_id: &str,
        sticker_id: &str,
        description: &str,
    ) -> Result<String> {
        let text: String = description.split_whitespace().collect::<Vec<_>>().join(" ");
        if text.is_empty() {
            return Err(Error::Invalid("the description is empty".into()));
        }
        let text: String = text.chars().take(MAX_DESCRIPTION).collect();
        self.store.write(|tx| {
            tx.execute(
                "INSERT INTO sticker (package_id, sticker_id, description, described_at) VALUES (?1, ?2, ?3, ?4) \
                 ON CONFLICT (package_id, sticker_id) DO UPDATE SET description = ?3, described_at = ?4",
                params![package_id, sticker_id, text, now_secs()],
            )?;
            Ok(())
        })?;
        Ok(text)
    }

    pub fn image(&self, package_id: &str, sticker_id: &str) -> Result<Option<StickerImage>> {
        self.store.read(|c| {
            Ok(c.query_row(
                "SELECT image, image_ext FROM sticker WHERE package_id = ? AND sticker_id = ? AND image IS NOT NULL",
                params![package_id, sticker_id],
                |r| {
                    Ok(StickerImage {
                        data: r.get(0)?,
                        ext: r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                    })
                },
            )
            .optional()?)
        })
    }

    pub fn save_image(
        &self,
        package_id: &str,
        sticker_id: &str,
        data: &[u8],
        ext: &str,
    ) -> Result<()> {
        self.store.write(|tx| {
            tx.execute(
                "INSERT INTO sticker (package_id, sticker_id, image, image_ext) VALUES (?1, ?2, ?3, ?4) \
                 ON CONFLICT (package_id, sticker_id) DO UPDATE SET image = ?3, image_ext = ?4",
                params![package_id, sticker_id, data, ext],
            )?;
            Ok(())
        })
    }

    pub fn save_owned(&self, owner: &str, packages: &[Package]) -> Result<()> {
        let now = now_secs();
        self.store.write(|tx| {
            tx.execute("DELETE FROM package WHERE owner = ?", [owner])?;
            let mut stmt = tx.prepare_cached(&format!(
                "INSERT OR REPLACE INTO package (owner, {PACKAGE_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ))?;
            for p in packages {
                stmt.execute(params![
                    owner,
                    p.package_id,
                    p.name,
                    p.version,
                    p.hash,
                    p.resource_type,
                    p.granted_by_default,
                    p.valid_until,
                    p.availability,
                    now
                ])?;
            }
            tx.execute(
                "DELETE FROM package_sticker WHERE package_id NOT IN (SELECT package_id FROM package)",
                [],
            )?;
            Ok(())
        })
    }

    pub fn owned(&self, owner: &str) -> Result<Vec<Package>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(&format!(
                "SELECT {PACKAGE_COLS} FROM package WHERE owner = ? ORDER BY rowid"
            ))?;
            let rows = stmt.query_map([owner], package)?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn package(&self, owner: &str, package_id: &str) -> Result<Option<Package>> {
        self.store.read(|c| {
            Ok(c.query_row(
                &format!("SELECT {PACKAGE_COLS} FROM package WHERE owner = ? AND package_id = ?"),
                params![owner, package_id],
                package,
            )
            .optional()?)
        })
    }

    pub fn save_package_stickers(
        &self,
        package_id: &str,
        sticker_ids: &[String],
        name: Option<&str>,
    ) -> Result<()> {
        self.store.write(|tx| {
            tx.execute("DELETE FROM package_sticker WHERE package_id = ?", [package_id])?;
            let mut stmt = tx.prepare_cached(
                "INSERT OR IGNORE INTO package_sticker (package_id, sticker_id, ord) VALUES (?, ?, ?)",
            )?;
            for (i, sid) in sticker_ids.iter().enumerate() {
                stmt.execute(params![package_id, sid, i as i64])?;
            }
            if let Some(name) = name.filter(|n| !n.is_empty()) {
                tx.execute(
                    "UPDATE package SET name = ? WHERE package_id = ? AND (name IS NULL OR name = '')",
                    params![name, package_id],
                )?;
            }
            Ok(())
        })
    }

    pub fn package_stickers(&self, package_id: &str) -> Result<Vec<String>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT sticker_id FROM package_sticker WHERE package_id = ? ORDER BY ord",
            )?;
            let rows = stmt.query_map([package_id], |r| r.get(0))?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }
}

fn package(r: &Row) -> rusqlite::Result<Package> {
    Ok(Package {
        package_id: r.get(0)?,
        name: r.get(1)?,
        version: r.get(2)?,
        hash: r.get::<_, Option<String>>(3)?.unwrap_or_default(),
        resource_type: r.get(4)?,
        granted_by_default: r.get::<_, Option<bool>>(5)?.unwrap_or(false),
        valid_until: r.get(6)?,
        availability: r.get(7)?,
        fetched_at: r.get(8)?,
    })
}
