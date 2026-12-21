use std::collections::HashMap;
use std::sync::{Arc, Condvar, LazyLock, Mutex};
use std::time::Duration;

pub static INFLIGHT_SENDS: LazyLock<SendRegistry> = LazyLock::new(SendRegistry::default);

pub const LH8_E2EE_CODES: [i64; 15] =
    [81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 98, 99, 100, 122];
pub const RESPOND_WAIT: Duration = Duration::from_secs(20);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Resend { force: bool, code: i64 },
    Failed { code: i64 },
}

#[derive(Default)]
struct EntryState {
    taken: bool,
    decided: bool,
    decision: Option<Decision>,
}

pub struct SendEntry {
    pub seq: i64,
    pub to: String,
    state: Mutex<EntryState>,
    signal: Condvar,
}

impl SendEntry {
    fn new(seq: i64, to: &str) -> Self {
        Self {
            seq,
            to: to.to_string(),
            state: Mutex::default(),
            signal: Condvar::new(),
        }
    }

    pub fn claim(&self) -> bool {
        let mut st = self.state.lock().unwrap();
        if st.taken {
            return false;
        }
        st.taken = true;
        true
    }

    pub fn decide(&self, decision: Option<Decision>) {
        let mut st = self.state.lock().unwrap();
        if decision.is_some() {
            st.decision = decision;
        }
        st.decided = true;
        self.signal.notify_all();
    }

    fn wait(&self, timeout: Duration) -> Option<Decision> {
        let st = self.state.lock().unwrap();
        let (st, _) = self
            .signal
            .wait_timeout_while(st, timeout, |s| !s.decided)
            .unwrap();
        st.decision
    }
}

type Key = (String, i64);

#[derive(Default)]
pub struct SendRegistry {
    entries: Mutex<HashMap<Key, Arc<SendEntry>>>,
}

impl SendRegistry {
    pub fn register(&self, mid: &str, seq: i64, to: &str) -> Arc<SendEntry> {
        let entry = Arc::new(SendEntry::new(seq, to));
        let old = self
            .entries
            .lock()
            .unwrap()
            .insert((mid.to_string(), seq), entry.clone());
        if let Some(old) = old {
            old.decide(None);
        }
        entry
    }

    pub fn get(&self, mid: &str, seq: i64) -> Option<Arc<SendEntry>> {
        self.entries
            .lock()
            .unwrap()
            .get(&(mid.to_string(), seq))
            .cloned()
    }

    pub fn drop_entry(&self, mid: &str, seq: i64, entry: &Arc<SendEntry>) {
        let mut entries = self.entries.lock().unwrap();
        let key = (mid.to_string(), seq);
        if entries.get(&key).is_some_and(|e| Arc::ptr_eq(e, entry)) {
            entries.remove(&key);
        }
    }

    pub fn respond(
        &self,
        mid: &str,
        seq: i64,
        entry: &Arc<SendEntry>,
        wait: Duration,
    ) -> Option<Decision> {
        let taken = entry.state.lock().unwrap().taken;
        let decision = if taken { entry.wait(wait) } else { None };
        self.drop_entry(mid, seq, entry);
        decision
    }
}
