use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use line_store::{Lease, Store, FOREGROUND_LEASE, PUSH_LEASE};
use serde::Serialize;

use super::raw::json_int;
use super::stream::{Monotonic, Signals};
use super::uen::random_between;
use super::{Error, Result};
use crate::session::{self, SavedState};
use crate::transport::{self, NativeError};

pub const RESTART_SECONDS: f64 = 10.0;
pub const FIRST_SYNC_WAIT_SECONDS: f64 = 600.0;
const LEASE_TTL: Duration = Duration::from_secs(30);
const LEASE_RENEW: Duration = Duration::from_secs(10);
const FOREGROUND_MS: (i64, i64) = (180_000, 600_000);
const CHECK_INTERVAL_S: f64 = 1.0;
const RUNNING: &str = "running";
const ELSEWHERE: &str = "running in another process";
const IDLE: &str = "paused while idle, the next tool call reconnects";

pub fn foreground_ttl() -> Duration {
    Duration::from_millis(random_between(FOREGROUND_MS.0, FOREGROUND_MS.1) as u64)
}

pub trait Client: Send + Sync + 'static {
    fn listen(&self, signals: Signals) -> Result<()>;

    fn adopt_saved_token(&self) -> session::Result<bool>;

    fn saved_state(&self) -> session::Result<SavedState>;
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct SyncStatus {
    pub push: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    pub full_sync: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remaining: Option<Vec<String>>,
}

struct State {
    thread: Option<JoinHandle<()>>,
    state: &'static str,
    error: Option<String>,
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
                caught_up: AtomicBool::new(true),
                state: Mutex::new(State {
                    thread: None,
                    state: "not started",
                    error: None,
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
        let mut st = shared.lock();
        if shared.stop.load(Ordering::SeqCst)
            || st.fatal
            || st.thread.as_ref().is_some_and(|t| !t.is_finished())
        {
            return Ok(());
        }
        if st
            .ended_at
            .is_some_and(|t| (shared.clock)() - t < RESTART_SECONDS)
        {
            return Ok(());
        }
        let Some(lease) = shared.store.try_lease(PUSH_LEASE, LEASE_TTL)? else {
            st.state = ELSEWHERE;
            return Ok(());
        };
        st.state = RUNNING;
        st.error = None;
        shared.lost.store(false, Ordering::SeqCst);
        shared.caught_up.store(false, Ordering::SeqCst);
        let run = Arc::clone(shared);
        st.thread = Some(
            thread::Builder::new()
                .name("line-android-push".into())
                .spawn(move || run.run(lease))?,
        );
        Ok(())
    }

    pub fn stop(&self, timeout: Duration) {
        self.shared.stop.store(true, Ordering::SeqCst);
        let end = Instant::now() + timeout;
        while self.is_alive() && !self.is_current() && Instant::now() < end {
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
        let (push, error) = {
            let st = shared.lock();
            (st.state, st.error.clone())
        };
        let push = if push == ELSEWHERE && !shared.store.lease_held(PUSH_LEASE)? {
            IDLE
        } else {
            push
        };
        let mut out = SyncStatus {
            push: push.to_string(),
            error,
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

    fn listen(self: &Arc<Self>, lease: &Lease) -> Result<()> {
        let (done, wait) = mpsc::channel::<()>();
        let (check, foreground, caught_up) = (Arc::clone(self), Arc::clone(self), Arc::clone(self));
        let signals = Signals {
            check: Arc::new(move || check.check()),
            foreground: Arc::new(move || foreground.foreground()),
            caught_up: Arc::new(move || caught_up.caught_up.store(true, Ordering::SeqCst)),
        };
        thread::scope(|s| {
            s.spawn(move || {
                while let Err(RecvTimeoutError::Timeout) = wait.recv_timeout(LEASE_RENEW) {
                    if !lease.renew().unwrap_or(false) {
                        self.lost.store(true, Ordering::SeqCst);
                        break;
                    }
                }
            });
            let result = self.client.listen(signals);
            drop(done);
            result
        })
    }

    fn run(self: Arc<Self>, mut lease: Lease) {
        loop {
            let result = self.listen(&lease);
            let mut st = self.lock();
            drop(lease);
            match result {
                Err(Error::Idle) => {
                    if self.foreground() {
                        if let Ok(Some(next)) = self.store.try_lease(PUSH_LEASE, LEASE_TTL) {
                            lease = next;
                            self.caught_up.store(false, Ordering::SeqCst);
                            continue;
                        }
                    }
                    st.state = IDLE;
                    st.thread = None;
                    return;
                }
                Ok(()) | Err(Error::Stopped) => st.state = "stopped",
                Err(e) => {
                    st.state = "failed";
                    st.error = Some(format!("{}: {}", type_name(&e), translate(&e)));
                    st.fatal = !retryable(&e);
                }
            }
            st.ended_at = Some((self.clock)());
            return;
        }
    }

    fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::SeqCst) || self.lost.load(Ordering::SeqCst) {
            return Err(Error::Stopped);
        }
        let now = (self.clock)();
        {
            let mut st = self.lock();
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

fn retryable(e: &Error) -> bool {
    let cause = match e {
        Error::GaveUp { cause: Some(c), .. } => c.as_ref(),
        other => other,
    };
    matches!(transport_error(cause), Some(transport::Error::Io(_)))
        || matches!(
            cause,
            Error::Stream {
                io: true,
                status: None,
                ..
            } | Error::GaveUp { .. }
                | Error::FullSyncFailed(_)
        )
}
