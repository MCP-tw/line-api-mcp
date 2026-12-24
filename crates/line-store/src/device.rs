use rusqlite::{params, Connection, OptionalExtension};

use crate::{machine_android_id, Result, Store};

const ANDROID_ID: &str = "android_id";
const MODEL: &str = "model";
const RETRY_NOTIFY: &str = "RETRY_NOTIFY_REGISTRATION_COMPLETE";
const CERTIFICATE: &str = "sqr_cert";
const PUSH_REGISTRATION: &str = "push_registration";

pub struct DeviceState<'a> {
    store: &'a Store,
}

impl<'a> DeviceState<'a> {
    pub(crate) fn new(store: &'a Store) -> Self {
        Self { store }
    }

    pub fn android_id(&self) -> Result<String> {
        self.store.write(|tx| {
            if let Some(v) = get(tx, ANDROID_ID)?.filter(|v| v.len() == 16) {
                return Ok(v);
            }
            let v = machine_android_id()?;
            set(tx, ANDROID_ID, Some(&v))?;
            Ok(v)
        })
    }

    pub fn model(&self) -> Result<Option<String>> {
        self.store.read(|c| get(c, MODEL))
    }

    pub fn register(&self, model: &str) -> Result<()> {
        let id = machine_android_id()?;
        self.store.write(|tx| {
            set(tx, MODEL, Some(model))?;
            set(tx, PUSH_REGISTRATION, None)?;
            set(tx, ANDROID_ID, Some(&id)).map(drop)
        })
    }

    pub fn retry_notify_registration_complete(&self) -> Result<bool> {
        self.store.read(|c| Ok(get(c, RETRY_NOTIFY)?.is_some()))
    }

    pub fn set_retry_notify_registration_complete(&self, on: bool) -> Result<()> {
        self.store
            .write(|tx| set(tx, RETRY_NOTIFY, on.then_some("1")).map(drop))
    }

    pub fn certificate(&self) -> Result<Option<String>> {
        self.store.read(|c| get(c, CERTIFICATE))
    }

    pub fn set_certificate(&self, cert: Option<&str>) -> Result<bool> {
        self.store.write(|tx| set(tx, CERTIFICATE, cert))
    }

    pub fn push_registration(&self) -> Result<Option<String>> {
        self.store.read(|c| get(c, PUSH_REGISTRATION))
    }

    pub fn set_push_registration(&self, value: Option<&str>) -> Result<bool> {
        self.store.write(|tx| set(tx, PUSH_REGISTRATION, value))
    }
}

fn get(c: &Connection, name: &str) -> Result<Option<String>> {
    Ok(
        c.query_row("SELECT value FROM device WHERE name = ?", [name], |r| {
            r.get(0)
        })
        .optional()?,
    )
}

fn set(c: &Connection, name: &str, value: Option<&str>) -> Result<bool> {
    let n = match value {
        Some(v) => c.execute(
            "INSERT OR REPLACE INTO device (name, value) VALUES (?, ?)",
            params![name, v],
        )?,
        None => c.execute("DELETE FROM device WHERE name = ?", [name])?,
    };
    Ok(n > 0)
}
