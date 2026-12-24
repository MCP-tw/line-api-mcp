mod config;
mod counters;
mod device;
mod e2ee;
mod error;
mod key;
mod lease;
mod local;
mod messages;
mod schema;
mod stickers;
mod tokens;
mod watch;

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rusqlite::{Connection, OpenFlags, Transaction, TransactionBehavior};

pub use config::{AccountConfig, MediaFlow, ObsTable, E2EE_KEY, FLOW_KEYS, REVISION_KEY};
pub use counters::{Counters, I32_MAX, REQ_SEQ_MAX};
pub use device::DeviceState;
pub use e2ee::{E2eeKeys, KeyPair};
pub use error::{Error, Result};
pub use key::{derive_android_id, derive_key, machine_android_id, machine_id, machine_key};
pub use lease::{Lease, FCM_LEASE, FOREGROUND_LEASE, PUSH_LEASE, REFRESH_LEASE, WAKE_LEASE};
pub use local::{LocalStore, ReadRanges};
pub use messages::{
    chat_id_of, message_reactions, paid_reaction_json, preview, Chat, FullSync, HistoryRow,
    Messages, Reaction, StickerUsage, SyncProgress, SyncState, CHAT_TYPE, FULL_SYNC_CATEGORIES,
};
pub use stickers::{Package, StickerImage, Stickers, MAX_DESCRIPTION};
pub use tokens::Tokens;
pub use watch::{Pending, Subscription, Watch, WatchSession};

pub const DB_ENV: &str = "LINE_CLIENT_DB";
const BUSY_TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Clone)]
pub struct Store(Arc<Inner>);

struct Inner {
    conn: Mutex<Connection>,
    req_seq: Mutex<HashMap<String, i64>>,
}

impl Store {
    pub fn default_path() -> PathBuf {
        match std::env::var_os(DB_ENV) {
            Some(p) if !p.is_empty() => PathBuf::from(p),
            _ => std::env::home_dir()
                .unwrap_or_default()
                .join(".line-client")
                .join("line.db"),
        }
    }

    pub fn open_default() -> Result<Self> {
        Self::open(Self::default_path())
    }

    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        Self::open_with_key(path, &machine_key()?)
    }

    pub fn open_with_key(path: impl AsRef<Path>, key: &[u8; 32]) -> Result<Self> {
        let path = path.as_ref();
        if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
            create_private_dir(dir)?;
        }
        let mut conn = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_WRITE
                | OpenFlags::SQLITE_OPEN_CREATE
                | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )?;
        conn.execute_batch(&format!("PRAGMA key = \"x'{}'\";", hex::encode(key)))?;
        conn.busy_timeout(BUSY_TIMEOUT)?;
        conn.query_row("SELECT count(*) FROM sqlite_master", [], |_| Ok(()))
            .map_err(|e| match e.sqlite_error_code() {
                Some(rusqlite::ErrorCode::NotADatabase) => Error::WrongKey,
                _ => e.into(),
            })?;
        conn.pragma_update(None, "journal_mode", "WAL")?;
        conn.pragma_update(None, "synchronous", "NORMAL")?;
        set_mode(path, 0o600)?;
        schema::migrate(&mut conn)?;
        Ok(Self(Arc::new(Inner {
            conn: Mutex::new(conn),
            req_seq: Mutex::new(HashMap::new()),
        })))
    }

    fn conn(&self) -> MutexGuard<'_, Connection> {
        self.0.conn.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub(crate) fn read<T>(&self, f: impl FnOnce(&Connection) -> Result<T>) -> Result<T> {
        f(&self.conn())
    }

    pub(crate) fn write<T>(&self, f: impl FnOnce(&Transaction) -> Result<T>) -> Result<T> {
        let mut conn = self.conn();
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let out = f(&tx)?;
        tx.commit()?;
        Ok(out)
    }

    pub fn device(&self) -> DeviceState<'_> {
        DeviceState::new(self)
    }

    pub fn config(&self, mid: &str) -> Result<AccountConfig> {
        AccountConfig::load(self.clone(), mid)
    }

    pub fn counters<'a>(&'a self, mid: &'a str) -> Counters<'a> {
        Counters::new(self, mid)
    }

    pub fn local<'a>(&'a self, mid: &'a str) -> LocalStore<'a> {
        LocalStore::new(self, mid)
    }

    pub fn e2ee_keys<'a>(&'a self, mid: &'a str) -> E2eeKeys<'a> {
        E2eeKeys::new(self, mid)
    }

    pub fn messages<'a>(&'a self, mid: &'a str) -> Messages<'a> {
        Messages::new(self, mid)
    }

    pub fn stickers(&self) -> Stickers<'_> {
        Stickers::new(self)
    }

    pub fn watch(&self, claude_pid: i64) -> Watch<'_> {
        Watch::new(self, claude_pid)
    }

    pub fn wipe_account(&self, mid: &str) -> Result<Vec<&'static str>> {
        let mut removed = Vec::new();
        if self.clear_tokens()? {
            removed.push("token");
        }
        if self.device().set_certificate(None)? {
            removed.push("login_certificate");
        }
        if self.device().set_push_registration(None)? {
            removed.push("push_registration");
        }
        if self.e2ee_keys(mid).forget()? {
            removed.push("e2ee_keys");
        }
        if self.local(mid).forget()? {
            removed.push("local_state");
        }
        if config::forget(self, mid)? {
            removed.push("configurations");
        }
        if self.messages(mid).forget()? {
            removed.push("local_db");
        }
        Ok(removed)
    }
}

pub(crate) fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as i64)
}

pub(crate) fn now_secs() -> i64 {
    now_ms() / 1000
}

fn create_private_dir(dir: &Path) -> Result<()> {
    std::fs::create_dir_all(dir)?;
    Ok(set_mode(dir, 0o700)?)
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode))
}

#[cfg(not(unix))]
fn set_mode(_: &Path, _: u32) -> std::io::Result<()> {
    Ok(())
}
