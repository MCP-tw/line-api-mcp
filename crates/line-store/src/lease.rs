use std::thread::sleep;
use std::time::{Duration, Instant};

use rusqlite::{params, OptionalExtension};

use crate::{now_ms, Result, Store};

pub const PUSH_LEASE: &str = "android_push";
pub const FOREGROUND_LEASE: &str = "android_foreground";
pub const WAKE_LEASE: &str = "android_wake";
pub const FCM_LEASE: &str = "android_fcm";
pub const REFRESH_LEASE: &str = "android_refresh";
const POLL: Duration = Duration::from_millis(200);

pub struct Lease {
    store: Store,
    name: String,
    owner: String,
    ttl: Duration,
}

impl Store {
    pub fn try_lease(&self, name: &str, ttl: Duration) -> Result<Option<Lease>> {
        let mut raw = [0u8; 16];
        getrandom::fill(&mut raw).expect("OS random source");
        let lease = Lease {
            store: self.clone(),
            name: name.to_string(),
            owner: hex::encode(raw),
            ttl,
        };
        Ok(lease.claim()?.then_some(lease))
    }

    pub fn lease(&self, name: &str, ttl: Duration, wait: Duration) -> Result<Option<Lease>> {
        let end = Instant::now() + wait;
        loop {
            if let Some(lease) = self.try_lease(name, ttl)? {
                return Ok(Some(lease));
            }
            if Instant::now() >= end {
                return Ok(None);
            }
            sleep(POLL.min(end.saturating_duration_since(Instant::now())));
        }
    }

    pub fn extend_shared_lease(&self, name: &str, ttl: Duration) -> Result<()> {
        self.write(|tx| {
            tx.execute(
                "INSERT INTO lease (name, owner, expires_at) VALUES (?1, '', ?2) \
                 ON CONFLICT (name) DO UPDATE SET expires_at = ?2",
                params![name, now_ms() + ttl.as_millis() as i64],
            )?;
            Ok(())
        })
    }

    pub fn lease_expires_at(&self, name: &str) -> Result<Option<i64>> {
        self.read(|c| {
            Ok(
                c.query_row("SELECT expires_at FROM lease WHERE name = ?", [name], |r| {
                    r.get(0)
                })
                .optional()?,
            )
        })
    }

    pub fn lease_held(&self, name: &str) -> Result<bool> {
        self.read(|c| {
            Ok(c.query_row(
                "SELECT EXISTS (SELECT 1 FROM lease WHERE name = ? AND expires_at > ?)",
                params![name, now_ms()],
                |r| r.get(0),
            )?)
        })
    }
}

impl Lease {
    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn renew(&self) -> Result<bool> {
        self.claim()
    }

    fn claim(&self) -> Result<bool> {
        let now = now_ms();
        let expires = now + self.ttl.as_millis() as i64;
        self.store.write(|tx| {
            Ok(tx.execute(
                "INSERT INTO lease (name, owner, expires_at) VALUES (?1, ?2, ?3) \
                 ON CONFLICT (name) DO UPDATE SET owner = ?2, expires_at = ?3 \
                 WHERE lease.owner = ?2 OR lease.expires_at <= ?4",
                params![self.name, self.owner, expires, now],
            )? > 0)
        })
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        let _ = self.store.write(|tx| {
            tx.execute(
                "DELETE FROM lease WHERE name = ? AND owner = ?",
                params![self.name, self.owner],
            )?;
            Ok(())
        });
    }
}
