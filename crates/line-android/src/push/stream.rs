use std::collections::BTreeMap;
use std::io;
use std::sync::Arc;
use std::time::{Duration, Instant};

use line_core::thrift::ThriftValue;
use line_store::FULL_SYNC_CATEGORIES;
use serde_json::Value;

use super::codec::{
    decode_sync_result, push_query, status_frame, sync_request, FrameReader, SessionEvent,
    SessionState, SyncError, PING_CYCLE_DEFAULT, PUSH_PATH, SERVICES, SERVICE_TALK, T_PING,
};
use super::fullsync::{FullSync, Outcome};
use super::raw::{field, int, now_ms};
use super::{random_between, store_universal_events, Error, Event, Processor, Result, Sleep, Talk};
use crate::config::AndroidConfig;
use crate::session;
use crate::transport::h2::DuplexStream;
use crate::transport::Transport;

pub const CONTENT_TYPE: &str = "application/octet-stream";
pub const RESPONSE_HEADER_TIMEOUT: Duration = Duration::from_millis(3000);
const PING_ACK_TIMEOUT_S: f64 = 15.0;
const CONNECT_RETRY_S: f64 = 1.5;
pub const BACKGROUND_SECONDS: f64 = 30.0;
const SESSION_ERROR_DELAY_S: f64 = 10.0;
const MUST_REFRESH_V3_TOKEN: i32 = 119;
const FULL_SYNC_REASON_INITIALIZATION: i32 = 1;
const FULL_SYNC_REASON_OTHER: i32 = 0;
pub const TRIGGER_REASONS: [&str; 6] = [
    "unknown",
    "revision_gap_client",
    "revision_gap_server",
    "operation_expired",
    "revision_hole",
    "force_triggered",
];

pub type Check = Arc<dyn Fn() -> Result<()> + Send + Sync>;

#[derive(Clone)]
pub struct Signals {
    pub check: Check,
    pub foreground: Arc<dyn Fn() -> bool + Send + Sync>,
    pub awake: Arc<dyn Fn() -> bool + Send + Sync>,
    pub poked: Arc<dyn Fn() -> bool + Send + Sync>,
    pub caught_up: Arc<dyn Fn() + Send + Sync>,
}

impl Default for Signals {
    fn default() -> Self {
        Self {
            check: Arc::new(|| Ok(())),
            foreground: Arc::new(|| true),
            awake: Arc::new(|| false),
            poked: Arc::new(|| false),
            caught_up: Arc::new(|| {}),
        }
    }
}
pub type Monotonic = Arc<dyn Fn() -> f64 + Send + Sync>;

pub trait Duplex: Send {
    fn status(&self) -> u16;
    fn send(&mut self, data: &[u8]) -> io::Result<()>;
    fn recv(&mut self, timeout: Duration) -> Option<Vec<u8>>;
    fn close(&mut self);
}

impl Duplex for DuplexStream {
    fn status(&self) -> u16 {
        self.status
    }

    fn send(&mut self, data: &[u8]) -> io::Result<()> {
        DuplexStream::send(self, data)
    }

    fn recv(&mut self, timeout: Duration) -> Option<Vec<u8>> {
        DuplexStream::recv(self, Some(timeout))
    }

    fn close(&mut self) {
        DuplexStream::close(self);
    }
}

pub trait Link: Talk {
    fn config(&self) -> &AndroidConfig;

    fn access_token(&self) -> String;

    fn forced_refresh(&self) -> session::Result<()>;

    fn connect(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Box<dyn Duplex>>;
}

pub fn open_duplex(
    transport: &Transport,
    url: &str,
    headers: &[(&str, &str)],
) -> io::Result<Box<dyn Duplex>> {
    Ok(Box::new(transport.client.open_duplex(
        url,
        headers,
        RESPONSE_HEADER_TIMEOUT,
    )?))
}

pub fn push_url(config: &AndroidConfig) -> String {
    let query: Vec<String> = push_query()
        .into_iter()
        .map(|(k, v)| format!("{k}={v}"))
        .collect();
    format!(
        "{}{PUSH_PATH}?{}",
        config.host.trim_end_matches('/'),
        query.join("&")
    )
}

pub fn push_headers(config: &AndroidConfig, access_token: &str) -> Vec<(&'static str, String)> {
    vec![
        ("x-line-access", access_token.to_string()),
        ("user-agent", config.user_agent()),
        ("x-line-application", config.app_name()),
        ("x-lal", config.lal(None)),
        ("x-lpv", "1".into()),
        ("content-type", CONTENT_TYPE.into()),
        ("accept-encoding", "gzip".into()),
    ]
}

fn partial_categories(key: i64) -> &'static [&'static str] {
    match key {
        0 => &FULL_SYNC_CATEGORIES,
        1 => &["profile", "extended_profile"],
        2 => &["settings", "general_storage_settings"],
        4 => &["contact"],
        5 => &["group"],
        7 => &["message", "announcement", "chat_room_bgm", "read_count"],
        8 => &["multi_profile"],
        9 => &["message_request_box"],
        10 => &["scheduled_message"],
        _ => &[],
    }
}

fn stream_error(message: impl Into<String>, io: bool, status: Option<u16>) -> Error {
    Error::Stream {
        message: message.into(),
        io,
        status,
    }
}

pub struct Listener<T: Link> {
    pub(super) ops: Processor<T>,
    signals: Signals,
    background_since: Option<f64>,
    clock: Monotonic,
    sleep: Sleep,
    ping_cycle: u16,
    recv_slice: Duration,
}

impl<T: Link> Listener<T> {
    pub fn new(ops: Processor<T>) -> Self {
        let start = Instant::now();
        Self {
            sleep: ops.sleep.clone(),
            ops,
            signals: Signals::default(),
            background_since: None,
            clock: Arc::new(move || start.elapsed().as_secs_f64()),
            ping_cycle: PING_CYCLE_DEFAULT,
            recv_slice: Duration::from_secs(1),
        }
    }

    pub fn with_signals(mut self, signals: Signals) -> Self {
        self.signals = signals;
        self
    }

    pub fn with_clock(mut self, clock: Monotonic) -> Self {
        self.clock = clock;
        self
    }

    pub fn with_sleep(mut self, sleep: impl Fn(Duration) + Send + Sync + 'static) -> Self {
        self.sleep = Arc::new(sleep);
        self.ops.sleep = self.sleep.clone();
        self
    }

    pub fn with_ping_cycle(mut self, seconds: u16) -> Self {
        self.ping_cycle = seconds;
        self
    }

    pub fn processor(&self) -> &Processor<T> {
        &self.ops
    }

    fn link(&self) -> Arc<T> {
        self.ops.account.talk.clone()
    }

    pub fn sync_payload(&mut self) -> Result<Vec<u8>> {
        let account = self.ops.account.clone();
        let messages = account.messages();
        let mut st = messages.sync_state()?;
        if messages
            .full_sync()?
            .is_some_and(|p| !p.categories.is_empty() && st.local_revision < p.next_local_revision)
        {
            self.run_full_sync()?;
            st = messages.sync_state()?;
        }
        let reason = if st.initial_full_sync_prepared {
            Some(FULL_SYNC_REASON_INITIALIZATION)
        } else if st.other_full_sync_requested {
            Some(FULL_SYNC_REASON_OTHER)
        } else {
            None
        };
        let partial: BTreeMap<i32, i64> = st
            .last_partial_full_syncs
            .iter()
            .map(|(&k, &v)| (k as i32, v))
            .collect();
        let payload = sync_request(
            st.local_revision,
            st.global_revision,
            st.individual_revision,
            reason,
            &partial,
        );
        if !partial.is_empty() {
            messages.update_sync_state(|s| s.last_partial_full_syncs.clear())?;
        }
        Ok(payload)
    }

    pub fn run_full_sync(&self) -> Result<Outcome> {
        let out = FullSync::new(&self.ops).run()?;
        if out.failed() {
            return Err(Error::FullSyncFailed(out.results));
        }
        Ok(out)
    }

    pub fn handle_sync(&mut self, data: &[u8]) -> Result<Vec<Event>> {
        let raw = ThriftValue::from(&super::codec::XkValue::Struct(decode_sync_result(data)?));
        let account = self.ops.account.clone();
        let messages = account.messages();
        let local = messages.sync_state()?.local_revision;
        if let Some(ops_response) = field(&raw, 1).filter(|v| matches!(v, ThriftValue::Struct(_))) {
            let res = crate::structs::convert_struct(ops_response, "OperationResponse");
            let ops = res
                .get("operations")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let events = self.ops.apply(&ops)?;
            store_universal_events(&messages, ops_response, now_ms(), &mut random_between)?;
            if res.get("hasMoreOps") != Some(&Value::Bool(true)) {
                (self.signals.caught_up)();
            }
            return Ok(events);
        }
        if let Some(full) = field(&raw, 2).filter(|v| matches!(v, ThriftValue::Struct(_))) {
            let reasons: Vec<i64> = super::raw::items(field(full, 1))
                .iter()
                .filter_map(int)
                .map(|r| {
                    if (0..TRIGGER_REASONS.len() as i64).contains(&r) {
                        r
                    } else {
                        0
                    }
                })
                .collect();
            let next = field(full, 2).and_then(int).unwrap_or(0);
            let all: Vec<String> = FULL_SYNC_CATEGORIES.iter().map(|c| c.to_string()).collect();
            messages.save_full_sync(next, &reasons, &all, None)?;
            self.run_full_sync()?;
            return Ok(Vec::new());
        }
        if let Some(part) = field(&raw, 3).filter(|v| matches!(v, ThriftValue::Struct(_))) {
            let wanted: Vec<&str> = match field(part, 1) {
                Some(ThriftValue::Map(_, _, entries)) => entries
                    .iter()
                    .filter_map(|(k, _)| int(k))
                    .flat_map(partial_categories)
                    .copied()
                    .collect(),
                _ => Vec::new(),
            };
            let names: Vec<String> = FULL_SYNC_CATEGORIES
                .iter()
                .filter(|c| wanted.contains(c))
                .map(|c| c.to_string())
                .collect();
            if names.is_empty() {
                return Ok(Vec::new());
            }
            messages.save_full_sync(local, &[], &names, None)?;
            self.run_full_sync()?;
            return Ok(Vec::new());
        }
        Err(SyncError {
            kind: "unknown result".into(),
            code: None,
            message: "SyncResponse has none of its three answers".into(),
        }
        .into())
    }

    pub fn run_session(&mut self, on_event: &mut dyn FnMut(Event)) -> Result<f64> {
        let link = self.link();
        let headers = push_headers(link.config(), &link.access_token());
        let headers: Vec<(&str, &str)> = headers.iter().map(|(k, v)| (*k, v.as_str())).collect();
        let mut conn = link.connect(&push_url(link.config()), &headers)?;
        let result = self.session(conn.as_mut(), on_event);
        conn.close();
        result
    }

    fn follow_foreground(&mut self, conn: &mut dyn Duplex) -> Result<()> {
        let now = (self.clock)();
        match (self.background_since, (self.signals.foreground)()) {
            (None, false) => {
                self.background_since = Some(now);
                conn.send(&status_frame(false, self.ping_cycle))?;
            }
            (Some(_), true) => {
                self.background_since = None;
                conn.send(&status_frame(true, self.ping_cycle))?;
            }
            (Some(since), false)
                if now - since >= BACKGROUND_SECONDS && !(self.signals.awake)() =>
            {
                return Err(Error::Idle);
            }
            _ => {}
        }
        Ok(())
    }

    fn session(&mut self, conn: &mut dyn Duplex, on_event: &mut dyn FnMut(Event)) -> Result<f64> {
        let status = conn.status();
        if status != 200 {
            return Err(stream_error(
                format!("push stream answered HTTP {status}"),
                false,
                Some(status),
            ));
        }
        if !(self.signals.foreground)() {
            self.background_since.get_or_insert((self.clock)());
        }
        (self.signals.poked)();
        let mut state = SessionState::new(SERVICES);
        conn.send(&status_frame(
            self.background_since.is_none(),
            self.ping_cycle,
        ))?;
        let mut last_activity = (self.clock)();
        let mut ping_sent_at: Option<f64> = None;
        let payload = self.sync_payload()?;
        let (mut rid, frame) = state
            .request(SERVICE_TALK, &payload)
            .map_err(io::Error::other)?;
        conn.send(&frame)?;
        let mut reader = FrameReader::new();
        loop {
            (self.signals.check)()?;
            self.follow_foreground(conn)?;
            let data = conn.recv(self.recv_slice);
            let now = (self.clock)();
            match data {
                Some(data) if data.is_empty() => return Ok(0.0),
                Some(data) => {
                    for (ptype, payload) in reader.feed(&data) {
                        let (out, events) = state.handle(ptype, &payload);
                        for frame in out {
                            conn.send(&frame)?;
                        }
                        if ptype == T_PING {
                            last_activity = now;
                        }
                        for event in events {
                            match event {
                                SessionEvent::PingAck(_) => ping_sent_at = None,
                                SessionEvent::RetryAfter(seconds) => return Ok(seconds as f64),
                                SessionEvent::SignOn(id, data) if id == rid => {
                                    for e in self.handle_sync(&data)? {
                                        on_event(e);
                                    }
                                    let payload = self.sync_payload()?;
                                    let (id, frame) = state
                                        .request(SERVICE_TALK, &payload)
                                        .map_err(io::Error::other)?;
                                    rid = id;
                                    conn.send(&frame)?;
                                }
                                _ => {}
                            }
                        }
                    }
                }
                None => {}
            }
            if ping_sent_at.is_some_and(|at| now - at > PING_ACK_TIMEOUT_S) {
                return Err(stream_error("no ping ACK within 15 s", true, None));
            }
            let quiet = now - last_activity > f64::from(self.ping_cycle) + 15.0;
            if ping_sent_at.is_none() && (quiet || (self.signals.poked)()) {
                let (_, frame) = state.client_ping().map_err(io::Error::other)?;
                conn.send(&frame)?;
                ping_sent_at = Some(now);
                last_activity = now;
            }
        }
    }

    pub fn run(&mut self, on_event: &mut dyn FnMut(Event), max_reconnects: u32) -> Result<()> {
        let mut failures = 0;
        let mut cause: Option<Error> = None;
        loop {
            (self.signals.check)()?;
            let delay = match self.run_session(on_event) {
                Ok(delay) => {
                    failures = 0;
                    delay
                }
                Err(Error::Sync(e))
                    if e.kind == "TalkException" && e.code == Some(MUST_REFRESH_V3_TOKEN) =>
                {
                    self.link().forced_refresh()?;
                    failures += 1;
                    0.0
                }
                Err(e @ (Error::Stopped | Error::Idle | Error::ForcedLogout)) => return Err(e),
                Err(e @ (Error::Stream { .. } | Error::Talk(crate::transport::Error::Io(_)))) => {
                    cause = Some(e);
                    failures += 1;
                    CONNECT_RETRY_S
                }
                Err(e) => {
                    cause = Some(e);
                    failures += 1;
                    SESSION_ERROR_DELAY_S
                }
            };
            if failures > max_reconnects {
                return Err(Error::GaveUp {
                    reconnects: max_reconnects,
                    cause: cause.map(Box::new),
                });
            }
            if delay > 0.0 {
                (self.sleep)(Duration::from_secs_f64(delay));
            }
        }
    }

    pub fn listen(&mut self, on_event: &mut dyn FnMut(Event)) -> Result<()> {
        let result = self.run(on_event, 3);
        if matches!(result, Err(Error::ForcedLogout)) {
            let account = &self.ops.account;
            account.store.wipe_account(&account.mid)?;
        }
        result
    }
}
