#![allow(dead_code)]

use std::path::{Path, PathBuf};
use std::process::Command;

use line_store::Store;
use tempfile::TempDir;

pub const KEY: [u8; 32] = [7; 32];
pub const ME: &str = "uaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
pub const PEER: &str = "ubbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
pub const OTHER: &str = "ucccccccccccccccccccccccccccccccc";
pub const GROUP: &str = "cdddddddddddddddddddddddddddddddd";
pub const CHILD_ENV: &str = "LINE_STORE_CHILD_DB";

pub fn temp_store() -> (TempDir, Store) {
    let dir = TempDir::new().unwrap();
    let store = Store::open_with_key(db_path(dir.path()), &KEY).unwrap();
    (dir, store)
}

pub fn db_path(dir: &Path) -> PathBuf {
    dir.join("state").join("line.db")
}

pub fn child_store() -> Option<Store> {
    let path = std::env::var_os(CHILD_ENV)?;
    Some(Store::open_with_key(path, &KEY).unwrap())
}

pub fn spawn_child(test: &str, db: &Path, extra: &[(&str, &str)]) -> std::process::Child {
    let mut cmd = Command::new(std::env::current_exe().unwrap());
    cmd.args([test, "--exact", "--nocapture", "--test-threads=1"])
        .env(CHILD_ENV, db);
    for (k, v) in extra {
        cmd.env(k, v);
    }
    cmd.stdout(std::process::Stdio::piped()).spawn().unwrap()
}

pub fn child_lines(child: std::process::Child, prefix: &str) -> Vec<String> {
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .filter_map(|l| l.split_once(prefix).map(|(_, v)| v.to_string()))
        .collect()
}
