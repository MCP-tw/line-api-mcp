use std::time::Duration;

use line_core::thrift::{CompactType, ThriftValue};
use serde_json::Value;

use super::ops::Sleep;
use super::raw::{json_int, json_truthy};
use super::{Account, Error, Event, Processor, Result, Talk};
use crate::transport;

pub const LIFETIME_KEY_BACKUP_PATH: &str = "/LKBS4";
const STORE: &str = "lifetimeE2eeKeyStore";
const NO_RETRY: [(i64, &str); 3] = [
    (4, "has_no_backup_error"),
    (9, "has_master_key_conflict"),
    (10, "has_key_backup_header_mismatch"),
];
const FLAGS: [&str; 3] = [
    "has_master_key_conflict",
    "has_key_backup_header_mismatch",
    "has_no_backup_error",
];

pub fn lifetime_key_backup_request<T: Talk>(
    account: &Account<T>,
    my_keys: &[i32],
) -> Result<Vec<(i16, ThriftValue)>> {
    let store = account.local().section(STORE)?;
    if json_truthy(store.get("backup_blob_header_byte_array"))
        || json_truthy(store.get("initial_backup_key_byte_array"))
    {
        return Err(Error::Unsupported(
            "lifetime key backup data present, but no flow of this client writes it".into(),
        ));
    }
    let timestamp = if json_truthy(store.get("master_key_byte_array")) {
        json_int(store.get("master_key_timestamp"))
    } else {
        -1
    };
    let metadata = my_keys
        .iter()
        .map(|&k| {
            ThriftValue::Struct(vec![(
                1,
                ThriftValue::Struct(vec![(1, ThriftValue::I64(k.into()))]),
            )])
        })
        .collect();
    Ok(vec![(
        2,
        ThriftValue::Struct(vec![
            (1, ThriftValue::I64(timestamp)),
            (3, ThriftValue::List(CompactType::Struct, metadata)),
        ]),
    )])
}

pub fn validate_lifetime_key_backup<T: Talk>(
    account: &Account<T>,
    my_keys: &[i32],
    sleep: impl Fn(Duration),
) -> Result<&'static str> {
    let request = lifetime_key_backup_request(account, my_keys)?;
    let mut failure = None;
    for i in 0..4 {
        match account.call_at(
            LIFETIME_KEY_BACKUP_PATH,
            "validateLifetimeKeyBackup",
            &request,
        ) {
            Ok(_) => {
                failure = None;
                break;
            }
            Err(Error::Talk(transport::Error::Native(e))) => {
                let final_code = e.declared && NO_RETRY.iter().any(|(c, _)| e.code == Some(*c));
                failure = Some(e);
                if final_code || i == 3 {
                    break;
                }
                sleep(Duration::from_secs(1 << i));
            }
            Err(other) => return Err(other),
        }
    }
    let local = account.local();
    if let Some(e) = failure {
        let flag = NO_RETRY
            .iter()
            .find(|(c, _)| e.declared && e.code == Some(*c))
            .map(|(_, f)| *f);
        if let Some(flag) = flag {
            local.put(STORE, flag, Some(&Value::Bool(true)))?;
        }
        return Ok("validate lifetime key backup failed");
    }
    for flag in FLAGS {
        local.put(STORE, flag, Some(&Value::Bool(false)))?;
    }
    local.put(
        STORE,
        "last_master_key_conflict_ignored_timestamp",
        Some(&Value::from(-1)),
    )?;
    if !json_truthy(local.get(STORE, "master_key_byte_array")?.as_ref()) {
        local.put(STORE, "has_master_key_conflict", Some(&Value::Bool(true)))?;
        return Ok("master key is null but reached here unexpectedly.");
    }
    Err(Error::Unsupported(
        "a stored master key: not reachable for this client".into(),
    ))
}

impl<T: Talk> Processor<T> {
    pub(super) fn force_key_backup_header_validation(&mut self) -> Result<Option<Event>> {
        let account = self.account.clone();
        let e2ee = self.e2ee.clone();
        let sleep: Sleep = self.sleep.clone();
        (self.background)(Box::new(move || {
            let keys: Vec<i32> = e2ee
                .as_ref()
                .map(|e| e.lock().unwrap())
                .filter(|e| !e.own_key_dropped())
                .map(|e| e.my_key_ids().collect())
                .unwrap_or_default();
            let _ = validate_lifetime_key_backup(&account, &keys, |d| sleep(d));
        }));
        Ok(None)
    }
}
