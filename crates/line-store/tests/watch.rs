mod common;

use common::temp_store;
use line_store::{Pending, Subscription, WatchSession};
use serde_json::json;

const PID: i64 = 4242;

#[test]
fn session_round_trip() {
    let (_dir, store) = temp_store();
    let w = store.watch(PID);
    assert!(w.session().unwrap().is_none());
    let s = WatchSession {
        owner: 7,
        claude_start: "Mon Dec 21".into(),
        channel: false,
        cursor: 3,
        subs: vec![
            Subscription {
                chat_id: "Cz".into(),
                name: "G".into(),
                since: 1,
                replies: vec![1.5],
                ..Default::default()
            },
            Subscription {
                chat_id: "Ua".into(),
                name: "A".into(),
                auto_reply: true,
                ..Default::default()
            },
        ],
        pending: vec![Pending {
            chat_id: "Cz".into(),
            name: "G".into(),
            messages: vec![json!({"text": "hi"})],
        }],
    };
    w.save(&s).unwrap();
    assert_eq!(w.session().unwrap(), Some(s));
    assert_eq!(store.watch_pids().unwrap(), [PID]);
    w.forget().unwrap();
    assert!(w.session().unwrap().is_none());
    assert!(store.watch_pids().unwrap().is_empty());
}

#[test]
fn readers_have_their_own_offsets() {
    let (_dir, store) = temp_store();
    let w = store.watch(PID);
    let a = w.push_event(r#"{"event":"a"}"#).unwrap();
    assert_eq!(w.take_events("session:1").unwrap(), [r#"{"event":"a"}"#]);
    assert!(w.take_events("session:1").unwrap().is_empty());
    w.push_event(r#"{"event":"b"}"#).unwrap();
    assert_eq!(w.take_events("session:1").unwrap(), [r#"{"event":"b"}"#]);
    assert_eq!(w.take_events("session:2").unwrap().len(), 2);
    let monitor = w.events_after("monitor").unwrap();
    assert_eq!(monitor.len(), 2);
    w.set_offset("monitor", a).unwrap();
    assert_eq!(w.events_after("monitor").unwrap().len(), 1);
    assert!(store
        .watch(PID + 1)
        .events_after("monitor")
        .unwrap()
        .is_empty());
    w.forget().unwrap();
    assert!(w.events_after("session:9").unwrap().is_empty());
}
