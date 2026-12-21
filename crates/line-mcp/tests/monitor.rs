mod common;

use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use common::temp_store;
use line_mcp::watch::monitor;
use line_store::{Subscription, WatchSession};

#[derive(Clone, Default)]
struct Shared(Arc<Mutex<Vec<u8>>>);

impl std::io::Write for Shared {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl Shared {
    fn text(&self) -> String {
        String::from_utf8(self.0.lock().unwrap().clone()).unwrap()
    }
}

const TICK: Duration = Duration::from_millis(20);

#[test]
fn prints_events_until_unsubscribed() {
    let (_dir, store) = temp_store();
    let pid = std::process::id();
    let mut out = Vec::new();
    assert_eq!(monitor::run(&store, pid, TICK, &mut out), 1);
    assert_eq!(
        String::from_utf8(out).unwrap(),
        "LINE watch: no subscriptions for this Claude Code session\n"
    );

    let watch = store.watch(pid as i64);
    let session = WatchSession {
        subs: vec![Subscription {
            chat_id: "u".to_string() + &"a".repeat(32),
            ..Subscription::default()
        }],
        ..WatchSession::default()
    };
    watch.save(&session).unwrap();
    watch.push_event(r#"{"event": "one"}"#).unwrap();
    let shared = Shared::default();
    let runner = {
        let (store, mut sink) = (store.clone(), shared.clone());
        thread::spawn(move || monitor::run(&store, pid, TICK, &mut sink))
    };
    thread::sleep(TICK * 5);
    let mut second = Vec::new();
    assert_eq!(monitor::run(&store, pid, TICK, &mut second), 0);
    assert_eq!(
        String::from_utf8(second).unwrap(),
        "LINE watch: already running, this one is not needed\n"
    );
    watch.push_event(r#"{"event": "two"}"#).unwrap();
    thread::sleep(TICK * 5);
    watch.forget().unwrap();
    assert_eq!(runner.join().unwrap(), 0);
    assert_eq!(
        shared.text(),
        "{\"event\": \"one\"}\n{\"event\": \"two\"}\nLINE watch: ended, no subscriptions left\n"
    );
}

#[test]
fn stops_when_channel_takes_over() {
    let (_dir, store) = temp_store();
    let pid = std::process::id();
    store
        .watch(pid as i64)
        .save(&WatchSession {
            channel: true,
            ..WatchSession::default()
        })
        .unwrap();
    let mut out = Vec::new();
    assert_eq!(monitor::run(&store, pid, TICK, &mut out), 0);
    assert_eq!(
        String::from_utf8(out).unwrap(),
        "LINE watch: ended, events now arrive through the channel\n"
    );
}
