use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use line_store::{Lease, Store, FCM_LEASE, FOREGROUND_LEASE, PUSH_LEASE, WAKE_LEASE};
use serde::Serialize;

use super::fcm::PushSignals;
use super::raw::json_int;
use super::stream::{Monotonic, Signals, BACKGROUND_SECONDS};
use super::uen::random_between;
use super::{Error, Result};
use crate::session::{self, SavedState, FORCE_LOGOUT_CODES};
use crate::transport::{self, NativeError};

pub const RESTART_SECONDS: f64 = 10.0;
pub const FIRST_SYNC_WAIT_SECONDS: f64 = 600.0;
const LEASE_TTL: Duration = Duration::from_secs(30);
const LEASE_RENEW: Duration = Duration::from_secs(10);
const FOREGROUND_MS: (i64, i64) = (180_000, 600_000);
const CHECK_INTERVAL_S: f64 = 1.0;
const MAX_RETRY_S: f64 = 86_400.0;
const UPLOAD_RETRY_MAX: Duration = Duration::from_secs(5 * 60 * 60);
const FCM_RETRY: (Duration, Duration) = (Duration::from_secs(10), Duration::from_secs(300));
const RUNNING: &str = "running";
const ELSEWHERE: &str = "running in another process";
const IDLE: &str = "paused while idle, the next tool call reconnects";
const IDLE_WITH_FCM: &str = "paused while idle, a push or the next tool call reconnects";

pub fn foreground_ttl() -> Duration {
    Duration::from_millis(random_between(FOREGROUND_MS.0, FOREGROUND_MS.1) as u64)
}

pub trait Client: Send + Sync + 'static {
    fn listen(&self, signals: Signals) -> Result<()>;

    fn uses_fcm(&self) -> bool;

    fn receive_pushes(&self, signals: PushSignals) -> Result<()>;

    fn adopt_saved_token(&self) -> session::Result<bool>;

    fn saved_state(&self) -> session::Result<SavedState>;
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct SyncStatus {
    pub push: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fcm_error: Option<String>,
    pub full_sync: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remaining: Option<Vec<String>>,
}

struct State {
    thread: Option<JoinHandle<()>>,
    receiver: Option<JoinHandle<()>>,
    state: &'static str,
    error: Option<String>,
    fcm_error: Option<String>,
    retry_after: f64,
    woken: bool,
    fatal: bool,
    ended_at: Option<f64>,
    checked_at: Option<f64>,
    foreign: u32,
    waiting_since: Option<f64>,
}

struct Shared<C> {
    client: C,
    store: Store,
    mid: String,
    clock: Monotonic,
    stop: AtomicBool,
    lost: AtomicBool,
    fcm_lost: AtomicBool,
    wake_seen: AtomicI64,
    caught_up: AtomicBool,
    state: Mutex<State>,
}

pub struct EventsThread<C: Client> {
    shared: Arc<Shared<C>>,
}

impl<C: Client> EventsThread<C> {
    pub fn new(client: C, store: Store, mid: &str) -> Self {
        let start = Instant::now();
        Self {
            shared: Arc::new(Shared {
                client,
                store,
                mid: mid.to_string(),
                clock: Arc::new(move || start.elapsed().as_secs_f64()),
                stop: AtomicBool::new(false),
                lost: AtomicBool::new(false),
                fcm_lost: AtomicBool::new(false),
                wake_seen: AtomicI64::new(0),
                caught_up: AtomicBool::new(true),
                state: Mutex::new(State {
                    thread: None,
                    receiver: None,
                    state: "not started",
                    error: None,
                    fcm_error: None,
                    retry_after: RESTART_SECONDS,
                    woken: false,
                    fatal: false,
                    ended_at: None,
                    checked_at: None,
                    foreign: 0,
                    waiting_since: None,
                }),
            }),
        }
    }

    pub fn with_clock(mut self, clock: Monotonic) -> Self {
        Arc::get_mut(&mut self.shared).expect("not started").clock = clock;
        self
    }

    pub fn ensure(&self) -> Result<()> {
        let shared = &self.shared;
        shared
            .store
            .extend_shared_lease(FOREGROUND_LEASE, foreground_ttl())?;
        shared.start(false)?;
        shared.start_receiver()
    }

    pub fn stop(&self, timeout: Duration) {
        self.shared.stop.store(true, Ordering::SeqCst);
        let end = Instant::now() + timeout;
        while (self.is_alive() || self.is_receiving()) && !self.is_current() && Instant::now() < end
        {
            thread::sleep(Duration::from_millis(10));
        }
    }

    pub fn wait_caught_up(&self, timeout: Duration) {
        let end = Instant::now() + timeout;
        while !self.shared.caught_up.load(Ordering::SeqCst)
            && self.is_alive()
            && Instant::now() < end
        {
            thread::sleep(Duration::from_millis(10));
        }
        self.shared.caught_up.store(true, Ordering::SeqCst);
    }

    pub fn is_alive(&self) -> bool {
        self.shared
            .lock()
            .thread
            .as_ref()
            .is_some_and(|t| !t.is_finished())
    }

    pub fn is_receiving(&self) -> bool {
        self.shared
            .lock()
            .receiver
            .as_ref()
            .is_some_and(|t| !t.is_finished())
    }

    fn is_current(&self) -> bool {
        self.shared
            .lock()
            .thread
            .as_ref()
            .is_some_and(|t| t.thread().id() == thread::current().id())
    }

    pub fn state(&self) -> &'static str {
        self.shared.lock().state
    }

    pub fn fatal(&self) -> bool {
        self.shared.lock().fatal
    }

    pub fn first_sync_running(&self) -> Result<bool> {
        let shared = &self.shared;
        if !matches!(self.state(), RUNNING | ELSEWHERE)
            || shared
                .store
                .messages(&shared.mid)
                .sync_state()?
                .local_revision
                > 0
        {
            shared.lock().waiting_since = None;
            return Ok(false);
        }
        let now = (shared.clock)();
        let since = *shared.lock().waiting_since.get_or_insert(now);
        Ok(now - since < FIRST_SYNC_WAIT_SECONDS)
    }

    pub fn status(&self) -> Result<SyncStatus> {
        let shared = &self.shared;
        let messages = shared.store.messages(&shared.mid);
        let (pending, rev) = (messages.full_sync()?, messages.sync_state()?.local_revision);
        let (push, error, fcm_error) = {
            let st = shared.lock();
            (st.state, st.error.clone(), st.fcm_error.clone())
        };
        let idle = push == IDLE || push == ELSEWHERE && !shared.store.lease_held(PUSH_LEASE)?;
        let push = match idle {
            true if shared.store.lease_held(FCM_LEASE)? => IDLE_WITH_FCM,
            true => IDLE,
            false => push,
        };
        let mut out = SyncStatus {
            push: push.to_string(),
            error,
            fcm_error,
            full_sync: "not started",
            remaining: None,
        };
        match pending.filter(|p| !p.categories.is_empty() && rev < p.next_local_revision) {
            Some(p) => {
                let done = shared.store.local(&shared.mid).section("fullSyncDone")?;
                out.full_sync = "in progress";
                out.remaining = Some(
                    p.categories
                        .into_iter()
                        .filter(|c| json_int(done.get(c)) < p.requested_at)
                        .collect(),
                );
            }
            None if rev > 0 => out.full_sync = "done",
            None => {}
        }
        Ok(out)
    }
}

impl<C: Client> Shared<C> {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn foreground(&self) -> bool {
        self.store.lease_held(FOREGROUND_LEASE).unwrap_or(true)
    }

    fn awake(&self) -> bool {
        self.store.lease_held(WAKE_LEASE).unwrap_or(false)
    }

    fn start(self: &Arc<Self>, now: bool) -> Result<()> {
        let mut st = self.lock();
        let running = st.thread.as_ref().is_some_and(|t| !t.is_finished());
        if self.stop.load(Ordering::SeqCst) || st.fatal || running {
            return Ok(());
        }
        let recent = |t| (self.clock)() - t < RESTART_SECONDS;
        if !now && st.ended_at.is_some_and(recent) {
            return Ok(());
        }
        let Some(lease) = self.store.try_lease(PUSH_LEASE, LEASE_TTL)? else {
            st.state = ELSEWHERE;
            return Ok(());
        };
        st.state = RUNNING;
        st.woken &= now;
        st.error = None;
        self.lost.store(false, Ordering::SeqCst);
        self.caught_up.store(false, Ordering::SeqCst);
        let run = Arc::clone(self);
        st.thread = Some(
            thread::Builder::new()
                .name("line-android-push".into())
                .spawn(move || run.run(lease))?,
        );
        Ok(())
    }

    fn start_receiver(self: &Arc<Self>) -> Result<()> {
        let mut st = self.lock();
        let running = st.receiver.as_ref().is_some_and(|t| !t.is_finished());
        if !self.client.uses_fcm() || self.stop.load(Ordering::SeqCst) || st.fatal || running {
            return Ok(());
        }
        let receiver = Arc::clone(self);
        st.receiver = Some(
            thread::Builder::new()
                .name("line-android-fcm".into())
                .spawn(move || receiver.receive())?,
        );
        Ok(())
    }

    fn poked(&self) -> bool {
        let wake = self.store.lease_expires_at(WAKE_LEASE).ok().flatten();
        wake.is_some_and(|at| self.wake_seen.fetch_max(at, Ordering::SeqCst) < at)
    }

    fn pushed(self: &Arc<Self>) {
        let mut st = self.lock();
        st.woken = true;
        st.retry_after = RESTART_SECONDS;
        drop(st);
        self.wake();
    }

    fn wake(self: &Arc<Self>) {
        let ttl = Duration::from_secs_f64(BACKGROUND_SECONDS);
        let _ = self.store.extend_shared_lease(WAKE_LEASE, ttl);
        let _ = self.start(true);
    }

    fn retry(self: &Arc<Self>) {
        let mut st = self.lock();
        let waited = |t| (self.clock)() - t >= st.retry_after;
        if !st.woken || st.state != "failed" || !st.ended_at.is_some_and(waited) {
            return;
        }
        st.retry_after = (st.retry_after * 2.0).min(MAX_RETRY_S);
        drop(st);
        self.wake();
    }

    fn ended(&self) -> bool {
        matches!(self.current(), Err(Error::Stopped))
    }

    fn receive(self: Arc<Self>) {
        let mut backoff = FCM_RETRY.0;
        while !self.ended() {
            let wait = match self.store.try_lease(FCM_LEASE, LEASE_TTL) {
                Ok(Some(lease)) => match self.receive_pushes(&lease) {
                    (_, Ok(()) | Err(Error::Stopped)) => Duration::ZERO,
                    (connected, Err(e)) => {
                        let mut st = self.lock();
                        st.fatal |= logged_out(&e);
                        st.fcm_error = Some(format!("{}: {}", type_name(&e), translate(&e)));
                        if connected {
                            backoff = FCM_RETRY.0;
                        }
                        let longest = match native(&e) {
                            Some(_) => UPLOAD_RETRY_MAX,
                            None => FCM_RETRY.1,
                        };
                        let wait = backoff.min(longest);
                        backoff = (wait * 2).min(longest);
                        wait
                    }
                },
                _ => LEASE_TTL,
            };
            let end = Instant::now() + wait;
            while Instant::now() < end && !self.ended() {
                thread::sleep(Duration::from_millis(200));
            }
        }
    }

    fn receive_pushes(self: &Arc<Self>, lease: &Lease) -> (bool, Result<()>) {
        self.fcm_lost.store(false, Ordering::SeqCst);
        let online = Arc::new(AtomicBool::new(false));
        let (check, connected, pushed) = (Arc::clone(self), Arc::clone(self), Arc::clone(self));
        let seen = Arc::clone(&online);
        let signals = PushSignals {
            check: Arc::new(move || {
                if check.fcm_lost.load(Ordering::SeqCst) {
                    return Err(Error::Stopped);
                }
                check.current()?;
                check.retry();
                Ok(())
            }),
            connected: Arc::new(move || {
                seen.store(true, Ordering::SeqCst);
                connected.lock().fcm_error = None;
            }),
            pushed: Arc::new(move || pushed.pushed()),
        };
        let result = holding(lease, &self.fcm_lost, || {
            self.client.receive_pushes(signals)
        });
        (online.load(Ordering::SeqCst), result)
    }

    fn listen(self: &Arc<Self>, lease: &Lease) -> Result<()> {
        let (check, foreground, caught_up) = (Arc::clone(self), Arc::clone(self), Arc::clone(self));
        let (awake, poked) = (Arc::clone(self), Arc::clone(self));
        let signals = Signals {
            check: Arc::new(move || check.check()),
            foreground: Arc::new(move || foreground.foreground()),
            awake: Arc::new(move || awake.awake()),
            poked: Arc::new(move || poked.poked()),
            caught_up: Arc::new(move || caught_up.caught_up.store(true, Ordering::SeqCst)),
        };
        holding(lease, &self.lost, || self.client.listen(signals))
    }

    fn run(self: Arc<Self>, mut lease: Lease) {
        loop {
            let result = self.listen(&lease);
            let mut st = self.lock();
            drop(lease);
            match result {
                Err(Error::Idle) => {
                    if self.foreground() || self.awake() {
                        if let Ok(Some(next)) = self.store.try_lease(PUSH_LEASE, LEASE_TTL) {
                            lease = next;
                            self.caught_up.store(false, Ordering::SeqCst);
                            continue;
                        }
                    }
                    st.state = IDLE;
                    st.woken = false;
                    st.thread = None;
                    return;
                }
                Ok(()) | Err(Error::Stopped) => st.state = "stopped",
                Err(e) => {
                    st.state = "failed";
                    st.error = Some(format!("{}: {}", type_name(&e), translate(&e)));
                    st.fatal |= logged_out(&e);
                }
            }
            st.ended_at = Some((self.clock)());
            return;
        }
    }

    fn check(&self) -> Result<()> {
        if self.lost.load(Ordering::SeqCst) {
            return Err(Error::Stopped);
        }
        self.current()
    }

    fn current(&self) -> Result<()> {
        if self.stop.load(Ordering::SeqCst) {
            return Err(Error::Stopped);
        }
        let now = (self.clock)();
        {
            let mut st = self.lock();
            if st.fatal {
                return Err(Error::Stopped);
            }
            if st.checked_at.is_some_and(|t| now - t < CHECK_INTERVAL_S) {
                return Ok(());
            }
            st.checked_at = Some(now);
        }
        self.client.adopt_saved_token()?;
        let other = self.client.saved_state()? == SavedState::Other;
        let mut st = self.lock();
        st.foreign = if other { st.foreign + 1 } else { 0 };
        if st.foreign >= 2 {
            st.fatal = true;
            return Err(Error::Stopped);
        }
        Ok(())
    }
}

fn holding(lease: &Lease, lost: &AtomicBool, work: impl FnOnce() -> Result<()>) -> Result<()> {
    let (done, wait) = mpsc::channel::<()>();
    thread::scope(|s| {
        s.spawn(move || {
            while let Err(RecvTimeoutError::Timeout) = wait.recv_timeout(LEASE_RENEW) {
                if !lease.renew().unwrap_or(false) {
                    lost.store(true, Ordering::SeqCst);
                    break;
                }
            }
        });
        let result = work();
        drop(done);
        result
    })
}

fn transport_error(e: &Error) -> Option<&transport::Error> {
    match e {
        Error::Talk(t) | Error::Session(session::Error::Call(t)) => Some(t),
        _ => None,
    }
}

fn native(e: &Error) -> Option<&NativeError> {
    match e {
        Error::Session(session::Error::RefreshBusy(n)) => Some(n),
        _ => match transport_error(e) {
            Some(transport::Error::Native(n)) => Some(n),
            _ => None,
        },
    }
}

fn type_name(e: &Error) -> &'static str {
    match e {
        Error::Stream { .. } | Error::GaveUp { .. } => "PushError",
        Error::FullSyncFailed(_) => "FullSyncFailed",
        Error::Sync(_) => "SyncError",
        Error::ForcedLogout => "ForcedLogout",
        Error::Session(session::Error::RefreshBusy(_)) => "RefreshBusy",
        Error::Store(_) | Error::Session(session::Error::Store(_)) => "DatabaseError",
        Error::Invalid(_) => "ValueError",
        Error::Unsupported(_) => "NotImplementedError",
        Error::E2ee(_) => "E2EEError",
        Error::Stopped => "Stopped",
        Error::Idle => "Idle",
        _ => match transport_error(e) {
            Some(transport::Error::Native(_)) => "NativeError",
            Some(transport::Error::Io(_)) => "OSError",
            Some(transport::Error::Thrift(_)) => "TProtocolException",
            None => "LineError",
        },
    }
}

fn translate(e: &Error) -> String {
    let Some(n) = native(e) else {
        return e.to_string();
    };
    let code = n.code.map_or_else(|| "None".into(), |c| c.to_string());
    let expired = matches!(n.code, Some(1 | 8 | 119)) || matches!(n.status, Some(401 | 403));
    if expired {
        format!("LINE session expired ({}: {code} {})", n.method, n.message)
            .trim()
            .to_string()
    } else {
        format!("LINE API error {}: {code} {}", n.method, n.message)
            .trim()
            .to_string()
    }
}

fn logged_out(e: &Error) -> bool {
    let cause = match e {
        Error::GaveUp { cause: Some(c), .. } => c.as_ref(),
        other => other,
    };
    matches!(cause, Error::ForcedLogout)
        || native(cause)
            .and_then(|n| n.code)
            .is_some_and(|c| FORCE_LOGOUT_CODES.contains(&c))
}
