use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use line_android::push::codec::SyncError;
use line_android::push::events::FIRST_SYNC_WAIT_SECONDS;
use line_android::push::{Check, Client, Error, EventsThread, Result};
use line_android::session::{self, SavedState};
use line_android::transport;
use line_store::{Store, Tokens};

const ME: &str = "u1";
const WAIT: Duration = Duration::from_secs(5);

type Case = (fn() -> Error, bool, &'static str);
type Listen = Box<dyn Fn(Check) -> Result<()> + Send + Sync>;

struct Fake {
    store: Store,
    started: Arc<AtomicUsize>,
    listen: Listen,
}

impl Client for Fake {
    fn listen(&self, check: Check) -> Result<()> {
        self.started.fetch_add(1, Ordering::SeqCst);
        (self.listen)(check)
    }

    fn adopt_saved_token(&self) -> session::Result<bool> {
        Ok(false)
    }

    fn saved_state(&self) -> session::Result<SavedState> {
        let same = self.store.tokens()?.and_then(|t| t.auth_token).as_deref() == Some("tok");
        Ok(if same {
            SavedState::Same
        } else {
            SavedState::Other
        })
    }
}

fn open(dir: &Path) -> Store {
    Store::open_with_key(dir.join("line.db"), &[7; 32]).unwrap()
}

fn save_token(store: &Store, token: &str) {
    let tokens = Tokens {
        mid: Some(ME.into()),
        auth_token: Some(token.into()),
        ..Tokens::default()
    };
    store.save_tokens(&tokens).unwrap();
}

fn running(check: Check) -> Result<()> {
    loop {
        check()?;
        thread::sleep(Duration::from_millis(10));
    }
}

fn make(dir: &Path, listen: Listen) -> (EventsThread<Fake>, Arc<AtomicUsize>) {
    let store = open(dir);
    let started = Arc::new(AtomicUsize::new(0));
    let fake = Fake {
        store: store.clone(),
        started: started.clone(),
        listen,
    };
    (EventsThread::new(fake, store, ME), started)
}

fn wait(cond: impl Fn() -> bool) {
    let end = Instant::now() + WAIT;
    while !cond() {
        assert!(Instant::now() < end, "timeout");
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn one_stream_and_takeover() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let (a, sa) = make(dir.path(), Box::new(running));
    let (b, sb) = make(dir.path(), Box::new(running));
    a.ensure().unwrap();
    a.ensure().unwrap();
    wait(|| sa.load(Ordering::SeqCst) == 1);
    b.ensure().unwrap();
    assert_eq!(b.state(), "running in another process");
    assert_eq!(
        (sa.load(Ordering::SeqCst), sb.load(Ordering::SeqCst)),
        (1, 0)
    );
    a.stop(WAIT);
    assert_eq!(a.state(), "stopped");
    b.ensure().unwrap();
    wait(|| sb.load(Ordering::SeqCst) == 1);
    b.stop(WAIT);
    a.ensure().unwrap();
    assert_eq!(sa.load(Ordering::SeqCst), 1);
}

#[test]
fn stops_when_login_changes() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(dir.path());
    save_token(&store, "tok");
    let (a, sa) = make(dir.path(), Box::new(running));
    a.ensure().unwrap();
    wait(|| sa.load(Ordering::SeqCst) == 1);
    save_token(&store, "other");
    wait(|| a.state() == "stopped");
    assert!(a.fatal());
}

fn stream(message: &str, status: Option<u16>) -> Error {
    Error::Stream {
        message: message.into(),
        io: status.is_none(),
        status,
    }
}

#[test]
fn errors_are_fatal_or_retried() {
    let cases: Vec<Case> = vec![
        (
            || Error::GaveUp {
                reconnects: 3,
                cause: Some(Box::new(stream("push stream answered HTTP 403", Some(403)))),
            },
            true,
            "PushError: push stream: gave up after 3 reconnects (push stream answered HTTP 403)",
        ),
        (
            || Error::GaveUp {
                reconnects: 3,
                cause: Some(Box::new(std::io::Error::other("down").into())),
            },
            false,
            "PushError: push stream: gave up after 3 reconnects (down)",
        ),
        (
            || Error::GaveUp {
                reconnects: 2,
                cause: None,
            },
            false,
            "PushError: push stream: gave up after 2 reconnects (None)",
        ),
        (
            || Error::FullSyncFailed(Vec::new()),
            false,
            "FullSyncFailed: full sync failed: {}",
        ),
        (
            || Error::ForcedLogout,
            true,
            "ForcedLogout: REGISTER_E2EE_PUBLICKEY on a secondary device: the app wipes its data",
        ),
        (
            || {
                SyncError {
                    kind: "TalkException".into(),
                    code: Some(10),
                    message: "no".into(),
                }
                .into()
            },
            true,
            "SyncError: sync TalkException: code=10 no",
        ),
        (
            || {
                transport::Error::Native(transport::NativeError::new("sync", Some(8), "gone"))
                    .into()
            },
            true,
            "NativeError: LINE session expired (sync: 8 gone)",
        ),
    ];
    for (error, fatal, text) in cases {
        let dir = tempfile::tempdir().unwrap();
        let (a, started) = make(dir.path(), Box::new(move |_| Err(error())));
        a.ensure().unwrap();
        wait(|| a.state() == "failed");
        wait(|| !a.is_alive());
        assert_eq!(a.fatal(), fatal, "{text}");
        assert_eq!(a.status().unwrap().error.as_deref(), Some(text));
        a.ensure().unwrap();
        assert_eq!(started.load(Ordering::SeqCst), 1, "{text}");
    }
}

#[test]
fn status_lists_remaining_categories() {
    let dir = tempfile::tempdir().unwrap();
    let (a, _) = make(dir.path(), Box::new(running));
    let store = open(dir.path());
    let messages = store.messages(ME);
    assert_eq!(a.status().unwrap().full_sync, "not started");
    messages
        .save_full_sync(9, &[], &["contact".into(), "message".into()], None)
        .unwrap();
    let requested = messages.full_sync().unwrap().unwrap().requested_at;
    let local = store.local(ME);
    local
        .put("fullSyncDone", "contact", Some(&(requested + 50).into()))
        .unwrap();
    local
        .put("fullSyncDone", "message", Some(&(requested - 50).into()))
        .unwrap();
    let status = a.status().unwrap();
    assert_eq!(
        (status.full_sync, status.remaining),
        ("in progress", Some(vec!["message".to_string()]))
    );
    messages
        .update_sync_state(|s| s.local_revision = 9)
        .unwrap();
    assert_eq!(
        serde_json::to_value(a.status().unwrap()).unwrap(),
        serde_json::json!({"push": "not started", "full_sync": "done"})
    );
}

#[test]
fn tools_wait_for_the_first_sync() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let now = Arc::new(Mutex::new(100.0));
    let clock = now.clone();
    let (a, started) = make(dir.path(), Box::new(running));
    let a = a.with_clock(Arc::new(move || *clock.lock().unwrap()));
    assert!(!a.first_sync_running().unwrap());
    a.ensure().unwrap();
    wait(|| started.load(Ordering::SeqCst) == 1);
    assert!(a.first_sync_running().unwrap());
    *now.lock().unwrap() += FIRST_SYNC_WAIT_SECONDS + 1.0;
    assert!(!a.first_sync_running().unwrap());
    open(dir.path())
        .messages(ME)
        .update_sync_state(|s| s.local_revision = 5)
        .unwrap();
    assert!(!a.first_sync_running().unwrap());
    a.stop(WAIT);
}
