mod common;

use common::{db_path, temp_store, KEY, ME};
use line_store::{derive_key, machine_id, Error, Store};
use serde_json::{json, Map};

#[test]
fn file_is_encrypted() {
    let (dir, store) = temp_store();
    store
        .local(ME)
        .put(
            "contacts",
            "u1",
            Some(&json!({"displayName": "secret-name"})),
        )
        .unwrap();
    drop(store);
    let raw = std::fs::read(db_path(dir.path())).unwrap();
    assert!(!raw.starts_with(b"SQLite format 3"));
    assert!(!raw.windows(11).any(|w| w == b"secret-name"));
}

#[test]
fn unreadable_without_the_key() {
    let (dir, store) = temp_store();
    store.device().android_id().unwrap();
    drop(store);
    let path = db_path(dir.path());
    let plain = rusqlite::Connection::open(&path).unwrap();
    assert!(plain
        .query_row("SELECT count(*) FROM sqlite_master", [], |r| r
            .get::<_, i64>(0))
        .is_err());
    assert!(matches!(
        Store::open_with_key(&path, &[8; 32]),
        Err(Error::WrongKey)
    ));
    assert!(Store::open_with_key(&path, &KEY).is_ok());
}

#[test]
fn reopen_keeps_data_and_schema() {
    let (dir, store) = temp_store();
    let id = store.device().android_id().unwrap();
    drop(store);
    let store = Store::open_with_key(db_path(dir.path()), &KEY).unwrap();
    assert_eq!(store.device().android_id().unwrap(), id);
}

#[cfg(unix)]
#[test]
fn private_permissions() {
    use std::os::unix::fs::PermissionsExt;
    let (dir, _store) = temp_store();
    let path = db_path(dir.path());
    assert_eq!(
        std::fs::metadata(&path).unwrap().permissions().mode() & 0o777,
        0o600
    );
    assert_eq!(
        std::fs::metadata(path.parent().unwrap())
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o700
    );
}

#[test]
fn wal_and_version() {
    let (dir, store) = temp_store();
    drop(store);
    let c = rusqlite::Connection::open(db_path(dir.path())).unwrap();
    c.execute_batch(&format!("PRAGMA key = \"x'{}'\";", hex::encode(KEY)))
        .unwrap();
    let mode: String = c
        .query_row("PRAGMA journal_mode", [], |r| r.get(0))
        .unwrap();
    let version: i64 = c
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .unwrap();
    assert_eq!((mode.as_str(), version), ("wal", 1));
}

#[test]
fn machine_key() {
    let id = machine_id().unwrap();
    assert!(!id.is_empty());
    assert_eq!(derive_key(&id), derive_key(&format!(" {id}\n")));
    assert_ne!(derive_key(&id), derive_key("another machine"));
}

#[test]
fn wipe_account_removes_only_that_account() {
    let (_dir, store) = temp_store();
    let other = "u0000000000000000000000000000000";
    store
        .save_token_v3(
            &Map::from_iter([("accessToken".into(), json!("A"))]),
            Some(ME),
        )
        .unwrap();
    store.device().set_certificate(Some("cert")).unwrap();
    for mid in [ME, other] {
        store
            .local(mid)
            .put("contacts", "u1", Some(&json!({})))
            .unwrap();
        store.counters(mid).chat_history_id().unwrap();
        store
            .messages(mid)
            .add_message(
                "u1",
                &json!({"id": "1", "from": "u1", "to": mid}),
                true,
                true,
            )
            .unwrap();
    }
    store.config(ME).unwrap().set_e2ee_enable(true).unwrap();
    let removed = store.wipe_account(ME).unwrap();
    assert_eq!(
        removed,
        [
            "token",
            "login_certificate",
            "local_state",
            "configurations",
            "local_db"
        ]
    );
    assert_eq!(store.counters(ME).chat_history_id().unwrap(), 2);
    assert!(store.tokens().unwrap().is_none());
    assert!(store.local(ME).section("contacts").unwrap().is_empty());
    assert_eq!(store.local(other).section("contacts").unwrap().len(), 1);
    assert_eq!(store.messages(other).chat_ids().unwrap(), ["u1"]);
    assert!(store.wipe_account(ME).unwrap().is_empty());
}
