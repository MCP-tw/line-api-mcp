use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use line_android::push::codec::SyncError;
use line_android::push::events::{foreground_ttl, FIRST_SYNC_WAIT_SECONDS};
use line_android::push::fcm::PushSignals;
use line_android::push::{Client, Error, EventsThread, Result, Signals};
use line_android::session::{self, SavedState};
use line_android::transport;
use line_store::{Store, Tokens, FOREGROUND_LEASE, WAKE_LEASE};

const ME: &str = "u1";
const WAIT: Duration = Duration::from_secs(5);

type Case = (fn() -> Error, bool, &'static str);
type Listen = Box<dyn Fn(Signals) -> Result<()> + Send + Sync>;
type Pushes = Box<dyn Fn(PushSignals) -> Result<()> + Send + Sync>;

struct Fake {
    store: Store,
    started: Arc<AtomicUsize>,
    listen: Listen,
    pushes: Option<Pushes>,
}

impl Client for Fake {
    fn listen(&self, signals: Signals) -> Result<()> {
        self.started.fetch_add(1, Ordering::SeqCst);
        (self.listen)(signals)
    }

    fn uses_fcm(&self) -> bool {
        self.pushes.is_some()
    }

    fn receive_pushes(&self, signals: PushSignals) -> Result<()> {
        self.pushes.as_ref().map_or(Ok(()), |f| f(signals))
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

fn running(signals: Signals) -> Result<()> {
    loop {
        (signals.check)()?;
        thread::sleep(Duration::from_millis(10));
    }
}

fn make(dir: &Path, listen: Listen) -> (EventsThread<Fake>, Arc<AtomicUsize>) {
    make_with(dir, listen, None)
}

fn make_with(
    dir: &Path,
    listen: Listen,
    pushes: Option<Pushes>,
) -> (EventsThread<Fake>, Arc<AtomicUsize>) {
    let store = open(dir);
    let started = Arc::new(AtomicUsize::new(0));
    let fake = Fake {
        store: store.clone(),
        started: started.clone(),
        listen,
        pushes,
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

fn until_background(signals: Signals) -> Result<()> {
    while (signals.foreground)() {
        (signals.check)()?;
        thread::sleep(Duration::from_millis(10));
    }
    Err(Error::Idle)
}

#[test]
fn foreground_lasts_three_to_ten_minutes() {
    let drawn: Vec<Duration> = (0..64).map(|_| foreground_ttl()).collect();
    assert!(drawn
        .iter()
        .all(|t| (Duration::from_secs(180)..=Duration::from_secs(600)).contains(t)));
    assert!(drawn.iter().any(|t| *t != drawn[0]));
}

#[test]
fn any_process_keeps_the_foreground_and_idle_reconnects() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(dir.path());
    save_token(&store, "tok");
    let (a, sa) = make(dir.path(), Box::new(until_background));
    let (b, sb) = make(dir.path(), Box::new(until_background));
    a.ensure().unwrap();
    b.ensure().unwrap();
    wait(|| sa.load(Ordering::SeqCst) == 1);
    let expire = || {
        store
            .extend_shared_lease(FOREGROUND_LEASE, Duration::ZERO)
            .unwrap()
    };
    expire();
    wait(|| !a.is_alive());
    let paused = "paused while idle, the next tool call reconnects";
    assert_eq!(a.status().unwrap().push, paused);
    assert_eq!(b.status().unwrap().push, paused);
    b.ensure().unwrap();
    wait(|| sb.load(Ordering::SeqCst) == 1);
    a.ensure().unwrap();
    assert_eq!(a.state(), "running in another process");
    expire();
    wait(|| !b.is_alive());
    a.ensure().unwrap();
    wait(|| sa.load(Ordering::SeqCst) == 2);
    a.stop(WAIT);
}

#[test]
fn a_push_reconnects_in_the_background() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(dir.path());
    save_token(&store, "tok");
    let push = Arc::new(AtomicBool::new(false));
    let arrived = push.clone();
    let pushes = move |signals: PushSignals| {
        (signals.connected)();
        loop {
            (signals.check)()?;
            if arrived.swap(false, Ordering::SeqCst) {
                (signals.pushed)();
            }
            thread::sleep(Duration::from_millis(10));
        }
    };
    let listen = |signals: Signals| {
        while (signals.foreground)() || (signals.awake)() {
            (signals.check)()?;
            thread::sleep(Duration::from_millis(10));
        }
        Err(Error::Idle)
    };
    let (a, started) = make_with(dir.path(), Box::new(listen), Some(Box::new(pushes)));
    a.ensure().unwrap();
    wait(|| started.load(Ordering::SeqCst) == 1);
    let expire = |lease| store.extend_shared_lease(lease, Duration::ZERO).unwrap();
    expire(FOREGROUND_LEASE);
    wait(|| !a.is_alive());
    wait(|| a.is_receiving());
    let paused = "paused while idle, a push or the next tool call reconnects";
    wait(|| a.status().unwrap().push == paused);

    push.store(true, Ordering::SeqCst);
    wait(|| started.load(Ordering::SeqCst) == 2);
    assert_eq!(a.state(), "running");
    assert!(!store.lease_held(FOREGROUND_LEASE).unwrap());
    expire(WAKE_LEASE);
    wait(|| !a.is_alive());
    a.stop(WAIT);
    assert!(!a.is_receiving());
}

#[test]
fn only_a_failure_after_a_push_is_retried() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let push = Arc::new(AtomicBool::new(false));
    let arrived = push.clone();
    let pushes = move |signals: PushSignals| loop {
        (signals.check)()?;
        if arrived.swap(false, Ordering::SeqCst) {
            (signals.pushed)();
        }
        thread::sleep(Duration::from_millis(5));
    };
    let listen = |_| Err(std::io::Error::other("offline").into());
    let (a, started) = make_with(dir.path(), Box::new(listen), Some(Box::new(pushes)));
    let clock = Arc::new(Mutex::new(0.0));
    let now = clock.clone();
    let a = a.with_clock(Arc::new(move || *now.lock().unwrap()));
    let after = |seconds: f64, attempts: usize| {
        *clock.lock().unwrap() += seconds;
        wait(|| started.load(Ordering::SeqCst) >= attempts && !a.is_alive());
        thread::sleep(Duration::from_millis(50));
        assert_eq!(started.load(Ordering::SeqCst), attempts);
    };
    a.ensure().unwrap();
    after(0.0, 1);
    after(3600.0, 1);
    push.store(true, Ordering::SeqCst);
    after(0.0, 2);
    after(9.0, 2);
    after(2.0, 3);
    after(11.0, 3);
    after(10.0, 4);
    push.store(true, Ordering::SeqCst);
    after(0.0, 5);
    after(11.0, 6);
    a.stop(WAIT);
}

#[test]
fn a_push_received_by_another_process_pokes_the_stream() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(dir.path());
    save_token(&store, "tok");
    let pokes = Arc::new(AtomicUsize::new(0));
    let count = pokes.clone();
    let listen = move |signals: Signals| loop {
        (signals.check)()?;
        count.fetch_add(usize::from((signals.poked)()), Ordering::SeqCst);
        thread::sleep(Duration::from_millis(5));
    };
    let (a, _) = make(dir.path(), Box::new(listen));
    a.ensure().unwrap();
    for expected in 1..=2 {
        store.extend_shared_lease(WAKE_LEASE, WAIT).unwrap();
        wait(|| pokes.load(Ordering::SeqCst) == expected);
        thread::sleep(Duration::from_millis(50));
        assert_eq!(pokes.load(Ordering::SeqCst), expected);
    }
    a.stop(WAIT);
}

#[test]
fn only_one_process_receives_pushes() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let receiving = Arc::new(AtomicUsize::new(0));
    let pushes = || -> Option<Pushes> {
        let receiving = receiving.clone();
        Some(Box::new(move |signals: PushSignals| {
            receiving.fetch_add(1, Ordering::SeqCst);
            loop {
                (signals.check)()?;
                thread::sleep(Duration::from_millis(10));
            }
        }))
    };
    let (a, _) = make_with(dir.path(), Box::new(running), pushes());
    let (b, _) = make_with(dir.path(), Box::new(running), pushes());
    a.ensure().unwrap();
    wait(|| receiving.load(Ordering::SeqCst) == 1);
    b.ensure().unwrap();
    thread::sleep(Duration::from_millis(300));
    assert_eq!(receiving.load(Ordering::SeqCst), 1);
    a.stop(WAIT);
    b.stop(WAIT);
}

#[test]
fn a_push_error_leaves_the_stream_running() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let pushes = |_| Err(std::io::Error::other("blocked").into());
    let (a, _) = make_with(dir.path(), Box::new(running), Some(Box::new(pushes)));
    a.ensure().unwrap();
    wait(|| a.status().unwrap().fcm_error.is_some());
    assert_eq!(a.state(), "running");
    assert!(!a.fatal());
    a.stop(WAIT);
}

#[test]
fn use_during_disconnect_keeps_listening() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let store = open(dir.path());
    let listen = move |signals: Signals| {
        if store.lease_held("first").unwrap() {
            return running(signals);
        }
        store.extend_shared_lease("first", WAIT * 10).unwrap();
        Err(Error::Idle)
    };
    let (a, started) = make(dir.path(), Box::new(listen));
    a.ensure().unwrap();
    wait(|| started.load(Ordering::SeqCst) == 2);
    assert_eq!(a.state(), "running");
    a.stop(WAIT);
}

#[test]
fn waits_for_missed_messages() {
    let dir = tempfile::tempdir().unwrap();
    save_token(&open(dir.path()), "tok");
    let listen = |signals: Signals| {
        thread::sleep(Duration::from_millis(200));
        (signals.caught_up)();
        running(signals)
    };
    let (a, _) = make(dir.path(), Box::new(listen));
    a.ensure().unwrap();
    let start = Instant::now();
    a.wait_caught_up(WAIT);
    assert!((Duration::from_millis(150)..WAIT).contains(&start.elapsed()));
    a.stop(WAIT);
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
            false,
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
            false,
            "SyncError: sync TalkException: code=10 no",
        ),
        (
            || {
                transport::Error::Native(transport::NativeError::http("refresh", "HTTP 503", 503))
                    .into()
            },
            false,
            "NativeError: LINE API error refresh: None HTTP 503",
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
