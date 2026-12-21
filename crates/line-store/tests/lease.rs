mod common;

use std::time::{Duration, Instant};

use common::{child_lines, child_store, db_path, spawn_child, temp_store, KEY};
use line_store::{Store, PUSH_LEASE, REFRESH_LEASE};

const TTL: Duration = Duration::from_secs(30);

#[test]
fn one_holder_at_a_time() {
    let (dir, store) = temp_store();
    let other = Store::open_with_key(db_path(dir.path()), &KEY).unwrap();
    let held = store.try_lease(PUSH_LEASE, TTL).unwrap().unwrap();
    assert!(other.try_lease(PUSH_LEASE, TTL).unwrap().is_none());
    assert!(other.try_lease(REFRESH_LEASE, TTL).unwrap().is_some());
    assert!(held.renew().unwrap());
    assert!(other.lease_held(PUSH_LEASE).unwrap());
    drop(held);
    assert!(!other.lease_held(PUSH_LEASE).unwrap());
    assert!(other.try_lease(PUSH_LEASE, TTL).unwrap().is_some());
}

#[test]
fn expired_lease_is_taken_over() {
    let (_dir, store) = temp_store();
    let stale = store
        .try_lease(PUSH_LEASE, Duration::from_millis(50))
        .unwrap()
        .unwrap();
    std::thread::sleep(Duration::from_millis(80));
    let fresh = store.try_lease(PUSH_LEASE, TTL).unwrap().unwrap();
    assert!(!stale.renew().unwrap());
    drop(stale);
    assert!(store.lease_held(PUSH_LEASE).unwrap());
    assert_eq!(fresh.name(), PUSH_LEASE);
}

#[test]
fn waiting_gives_up() {
    let (_dir, store) = temp_store();
    let _held = store.try_lease(REFRESH_LEASE, TTL).unwrap().unwrap();
    let start = Instant::now();
    assert!(store
        .lease(REFRESH_LEASE, TTL, Duration::from_millis(300))
        .unwrap()
        .is_none());
    assert!(start.elapsed() >= Duration::from_millis(300));
}

#[test]
fn other_process_sees_the_lease() {
    let (dir, store) = temp_store();
    let path = db_path(dir.path());
    let held = store.try_lease(PUSH_LEASE, TTL).unwrap().unwrap();
    assert_eq!(
        child_lines(spawn_child("child_takes_lease", &path, &[]), "LEASE "),
        ["busy"]
    );
    drop(held);
    assert_eq!(
        child_lines(spawn_child("child_takes_lease", &path, &[]), "LEASE "),
        ["taken"]
    );
    assert!(store.try_lease(PUSH_LEASE, TTL).unwrap().is_some());
}

#[test]
fn child_takes_lease() {
    let Some(store) = child_store() else { return };
    let lease = store.try_lease(PUSH_LEASE, TTL).unwrap();
    println!("LEASE {}", if lease.is_some() { "taken" } else { "busy" });
}
