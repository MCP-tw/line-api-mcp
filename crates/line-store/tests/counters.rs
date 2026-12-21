mod common;

use common::{child_lines, child_store, db_path, spawn_child, temp_store, KEY, ME, PEER};
use line_store::{Store, REQ_SEQ_MAX};

#[test]
fn next_starts_and_wraps() {
    let (_dir, store) = temp_store();
    let c = store.counters(ME);
    assert_eq!(c.next("x", 2, 4, Some(1)).unwrap(), 2);
    assert_eq!(c.next("x", 2, 4, Some(1)).unwrap(), 3);
    assert_eq!(c.next("x", 2, 4, Some(1)).unwrap(), 4);
    assert_eq!(c.next("x", 2, 4, Some(1)).unwrap(), 1);
    assert_eq!(c.next("y", 5, 5, None).unwrap(), 5);
    assert_eq!(c.next("y", 5, 5, None).unwrap(), 5);
}

#[test]
fn chat_history_id_per_mid() {
    let (_dir, store) = temp_store();
    assert_eq!(store.counters(ME).chat_history_id().unwrap(), 1);
    assert_eq!(store.counters(ME).chat_history_id().unwrap(), 2);
    assert_eq!(store.counters(PEER).chat_history_id().unwrap(), 1);
}

#[test]
fn req_seq_jumps_by_1000_per_process() {
    let (dir, store) = temp_store();
    let c = store.counters(ME);
    assert_eq!(c.req_seq().unwrap(), 1001);
    assert_eq!(c.req_seq().unwrap(), 1002);
    assert_eq!(c.get("reqSeq").unwrap(), Some(1001));
    let next_process = Store::open_with_key(db_path(dir.path()), &KEY).unwrap();
    assert_eq!(next_process.counters(ME).req_seq().unwrap(), 2001);
    for _ in 0..998 {
        c.req_seq().unwrap();
    }
    assert_eq!(c.req_seq().unwrap(), 2001);
    assert_eq!(c.get("reqSeq").unwrap(), Some(2000));
}

#[test]
fn req_seq_wraps_to_one() {
    let (_dir, store) = temp_store();
    let c = store.counters(ME);
    c.next("reqSeq", REQ_SEQ_MAX - 999, i64::MAX, None).unwrap();
    assert_eq!(c.req_seq().unwrap(), 1);
    assert_eq!(c.get("reqSeq").unwrap(), Some(1));
    assert_eq!(c.req_seq().unwrap(), 2);
}

#[test]
fn processes_never_share_a_value() {
    let (dir, store) = temp_store();
    store.counters(ME).get("chatHistoryId").unwrap();
    let path = db_path(dir.path());
    let children: Vec<_> = (0..4)
        .map(|_| spawn_child("child_increments", &path, &[]))
        .collect();
    let mut values: Vec<i64> = children
        .into_iter()
        .flat_map(|c| child_lines(c, "VALUE "))
        .map(|v| v.parse().unwrap())
        .collect();
    values.sort();
    assert_eq!(values, (1..=200).collect::<Vec<_>>());
}

#[test]
fn child_increments() {
    let Some(store) = child_store() else { return };
    for _ in 0..50 {
        println!("VALUE {}", store.counters(ME).chat_history_id().unwrap());
    }
}
