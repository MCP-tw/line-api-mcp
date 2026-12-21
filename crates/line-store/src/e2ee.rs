use rusqlite::{params, Row};

use crate::{Result, Store};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeyPair {
    pub key_id: i64,
    pub version: i64,
    pub public_key: Vec<u8>,
    pub private_key: Vec<u8>,
    pub created_time: i64,
}

pub struct E2eeKeys<'a> {
    store: &'a Store,
    mid: &'a str,
}

impl<'a> E2eeKeys<'a> {
    pub(crate) fn new(store: &'a Store, mid: &'a str) -> Self {
        Self { store, mid }
    }

    pub fn save(&self, keys: &[KeyPair]) -> Result<()> {
        self.store.write(|tx| {
            let mut stmt = tx.prepare_cached(
                "INSERT OR REPLACE INTO e2ee_key (mid, key_id, version, public_key, private_key, created_time) \
                 VALUES (?, ?, ?, ?, ?, ?)",
            )?;
            for k in keys {
                stmt.execute(params![
                    self.mid,
                    k.key_id,
                    k.version,
                    k.public_key,
                    k.private_key,
                    k.created_time
                ])?;
            }
            Ok(())
        })
    }

    pub fn all(&self) -> Result<Vec<KeyPair>> {
        self.store.read(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT key_id, version, public_key, private_key, created_time FROM e2ee_key WHERE mid = ? ORDER BY key_id",
            )?;
            let rows = stmt.query_map([self.mid], key_pair)?;
            Ok(rows.collect::<rusqlite::Result<_>>()?)
        })
    }

    pub fn get(&self, key_id: i64) -> Result<Option<KeyPair>> {
        Ok(self.all()?.into_iter().find(|k| k.key_id == key_id))
    }

    pub fn forget(&self) -> Result<bool> {
        self.store
            .write(|tx| Ok(tx.execute("DELETE FROM e2ee_key WHERE mid = ?", [self.mid])? > 0))
    }
}

fn key_pair(r: &Row) -> rusqlite::Result<KeyPair> {
    Ok(KeyPair {
        key_id: r.get(0)?,
        version: r.get(1)?,
        public_key: r.get(2)?,
        private_key: r.get(3)?,
        created_time: r.get(4)?,
    })
}
