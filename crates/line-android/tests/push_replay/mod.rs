use std::collections::VecDeque;
use std::io;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use line_android::config::AndroidConfig;
use line_android::e2ee::{GroupSharedKey, KeyServer, Negotiation, PublicKey};
use line_android::push::codec::{decode_packet, encode_frame, DecodedPacket, FrameReader};
use line_android::push::fullsync::CategoryResult;
use line_android::push::stream::TRIGGER_REASONS;
use line_android::push::{
    Account, ContactRetry, Duplex, Error, Event, FullSync, Link, Listener, Processor, Signals, Talk,
};
use line_android::session;
use line_android::transport::{self, unwrap_result};
use line_core::error::Result as LineResult;
use line_core::thrift::{compact, ThriftValue};
use line_store::Store;
use serde_json::{json, Map, Value};

const ME: &str = "u00000000000000000000000000000000";
const SECTIONS: [&str; 7] = [
    "contacts",
    "unregistered",
    "groups",
    "rooms",
    "readRanges",
    "fullSyncDone",
    "fullSyncProgress",
];

#[derive(Default)]
struct ConnLog {
    sent: Vec<String>,
    closed: bool,
}

struct FakeConn {
    replies: VecDeque<Option<Vec<u8>>>,
    status: u16,
    inbox: Vec<u8>,
    reader: FrameReader,
    silent: bool,
    clock: Arc<Mutex<f64>>,
    log: Arc<Mutex<ConnLog>>,
}

impl Duplex for FakeConn {
    fn status(&self) -> u16 {
        self.status
    }

    fn send(&mut self, data: &[u8]) -> io::Result<()> {
        self.log.lock().unwrap().sent.push(hex::encode(data));
        for (ptype, payload) in self.reader.feed(data) {
            if let Some(DecodedPacket::SignOnRequest { id, .. }) = decode_packet(ptype, &payload) {
                if let Some(Some(reply)) = self.replies.pop_front() {
                    let half = reply.len() / 2;
                    for (flag, part) in [(0, &reply[..half]), (0x8000, &reply[half..])] {
                        let mut body = (id | flag).to_be_bytes().to_vec();
                        body.extend_from_slice(part);
                        self.inbox.extend(encode_frame(3, &body).unwrap());
                    }
                }
            }
        }
        Ok(())
    }

    fn recv(&mut self, timeout: Duration) -> Option<Vec<u8>> {
        if self.silent {
            *self.clock.lock().unwrap() += 10.0;
            return None;
        }
        if !self.inbox.is_empty() {
            return Some(std::mem::take(&mut self.inbox));
        }
        if self.replies.is_empty() {
            return Some(Vec::new());
        }
        *self.clock.lock().unwrap() += timeout.as_secs_f64();
        None
    }

    fn close(&mut self) {
        self.log.lock().unwrap().closed = true;
    }
}

struct Fake {
    config: AndroidConfig,
    log: Mutex<VecDeque<Value>>,
    ordered: bool,
    token: Mutex<String>,
    conns: Mutex<VecDeque<Value>>,
    conn_logs: Mutex<Vec<Arc<Mutex<ConnLog>>>>,
    connects: Mutex<Vec<Value>>,
    clock: Arc<Mutex<f64>>,
}

impl Fake {
    fn take(&self, what: &str, matches: impl Fn(&Value) -> bool) -> Value {
        let mut log = self.log.lock().unwrap();
        let i = log
            .iter()
            .position(matches)
            .unwrap_or_else(|| panic!("unexpected {what}; expected {:?}", log.front()));
        assert!(
            !self.ordered || i == 0,
            "out of order {what}; expected {:?}",
            log.front()
        );
        log.remove(i).unwrap()
    }
}

impl KeyServer for Fake {
    fn negotiate_e2ee_public_key(&self, _: &str) -> LineResult<Negotiation> {
        unreachable!()
    }

    fn get_e2ee_public_key(&self, _: &str, _: i32, _: i32) -> LineResult<PublicKey> {
        unreachable!()
    }

    fn get_last_e2ee_public_keys(&self, _: &str) -> LineResult<Vec<(String, PublicKey)>> {
        unreachable!()
    }

    fn get_last_e2ee_group_shared_key(
        &self,
        _: i32,
        _: &str,
    ) -> LineResult<Option<GroupSharedKey>> {
        unreachable!()
    }

    fn get_e2ee_group_shared_key(&self, _: i32, _: &str, _: i32) -> LineResult<GroupSharedKey> {
        unreachable!()
    }

    fn register_e2ee_group_key(
        &self,
        _: i32,
        _: &str,
        _: &[String],
        _: &[i32],
        _: &[Vec<u8>],
    ) -> LineResult<GroupSharedKey> {
        unreachable!()
    }
}

impl Talk for Fake {
    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
    ) -> transport::Result<Option<ThriftValue>> {
        let request = hex::encode(compact::write_request(method, params, 1));
        let entry = self.take(&format!("{method} {request}"), |e| {
            e["kind"] == "call"
                && e["method"] == method
                && e["path"] == path
                && e["request"] == request.as_str()
        });
        let reply = hex::decode(entry["reply"].as_str().unwrap()).unwrap();
        if reply.is_empty() {
            return Ok(None);
        }
        Ok(unwrap_result(
            method,
            compact::read_response(&reply).unwrap(),
        )?)
    }

    fn handle_e2ee_error(&self, _: i64, _: &str) -> Option<bool> {
        unreachable!()
    }
}

impl Link for Fake {
    fn config(&self) -> &AndroidConfig {
        &self.config
    }

    fn access_token(&self) -> String {
        self.token.lock().unwrap().clone()
    }

    fn forced_refresh(&self) -> session::Result<()> {
        self.take("refresh", |e| e["kind"] == "refresh");
        *self.token.lock().unwrap() = "TOKEN2".into();
        Ok(())
    }

    fn connect(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Box<dyn Duplex>> {
        self.connects
            .lock()
            .unwrap()
            .push(json!({"url": url, "headers": headers}));
        let spec = self
            .conns
            .lock()
            .unwrap()
            .pop_front()
            .expect("no connection left");
        let log = Arc::new(Mutex::new(ConnLog::default()));
        self.conn_logs.lock().unwrap().push(log.clone());
        let replies = spec["replies"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|r| r.as_str().map(|h| hex::decode(h).unwrap()))
            .collect();
        Ok(Box::new(FakeConn {
            replies,
            status: spec.get("status").and_then(Value::as_u64).unwrap_or(200) as u16,
            inbox: hex::decode(
                spec.get("before")
                    .and_then(Value::as_str)
                    .unwrap_or_default(),
            )
            .unwrap(),
            reader: FrameReader::new(),
            silent: spec.get("silent").and_then(Value::as_bool).unwrap_or(false),
            clock: self.clock.clone(),
            log,
        }))
    }
}

fn error_json(e: &Error) -> Value {
    let name = match e {
        Error::Stream { .. } | Error::GaveUp { .. } => "PushError",
        Error::FullSyncFailed(_) => "FullSyncFailed",
        Error::Sync(_) => "SyncError",
        other => panic!("unexpected error {other}"),
    };
    let mut out = json!({"error": name, "message": e.to_string()});
    if let Error::Sync(s) = e {
        out["code"] = json!(s.code);
    }
    out
}

fn result<T>(r: Result<T, Error>, ok: impl FnOnce(T) -> Value) -> Value {
    r.map_or_else(|e| error_json(&e), ok)
}

fn canon(v: &Value) -> Value {
    match v {
        Value::Number(n) => json!(n.as_f64().unwrap()),
        Value::Object(m) => Value::Object(m.iter().map(|(k, v)| (k.clone(), canon(v))).collect()),
        Value::Array(xs) => xs.iter().map(canon).collect(),
        other => other.clone(),
    }
}

struct Run {
    _dir: tempfile::TempDir,
    store: Store,
    fake: Arc<Fake>,
    listener: Listener<Fake>,
    sleeps: Arc<Mutex<Vec<f64>>>,
}

fn setup(ordered: bool, signals: Signals) -> Run {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    let fake = Arc::new(Fake {
        config: AndroidConfig::default(),
        log: Mutex::default(),
        ordered,
        token: Mutex::new("TOKEN".into()),
        conns: Mutex::default(),
        conn_logs: Mutex::default(),
        connects: Mutex::default(),
        clock: Arc::new(Mutex::new(1000.0)),
    });
    let account = Account::new(store.clone(), ME, fake.clone());
    let retry = ContactRetry::new(account.clone())
        .with_sleep(|_| {})
        .with_spawn(|_| {});
    let processor = Processor::new(account, None)
        .with_background(|job| job())
        .with_contact_retry(retry);
    let sleeps = Arc::new(Mutex::new(Vec::new()));
    let recorded = sleeps.clone();
    let clock = fake.clock.clone();
    let listener = Listener::new(processor)
        .with_sleep(move |d| recorded.lock().unwrap().push(d.as_secs_f64()))
        .with_clock(Arc::new(move || *clock.lock().unwrap()))
        .with_signals(signals);
    Run {
        _dir: dir,
        store,
        fake,
        listener,
        sleeps,
    }
}

fn run_step(run: &mut Run, step: &Value, events: &mut Vec<Event>) -> Value {
    let messages = run.store.messages(ME);
    let s = |k: &str| step[k].as_str().unwrap();
    let mut on_event = |e: Event| events.push(e);
    match s("op") {
        "session" => result(
            run.listener.run_session(&mut on_event),
            |d| json!({"delay": d}),
        ),
        "run" => result(
            run.listener.run(
                &mut on_event,
                step["max_reconnects"].as_u64().unwrap() as u32,
            ),
            |()| Value::Null,
        ),
        "sync_payload" => result(
            run.listener.sync_payload(),
            |p| json!({"payload": hex::encode(p)}),
        ),
        "handle_sync" => {
            let data = hex::decode(s("data")).unwrap();
            result(run.listener.handle_sync(&data), |evs| {
                events.extend(evs);
                Value::Null
            })
        }
        "full_sync" => result(FullSync::new(run.listener.processor()).run(), |o| {
            o.to_json()
        }),
        "category" => result(
            FullSync::new(run.listener.processor()).category(s("name")),
            |r| json!({"result": (r != CategoryResult::Success).then(|| r.as_str())}),
        ),
        "save_full_sync" => {
            let reasons: Vec<i64> = serde_json::from_value(step["reasons"].clone()).unwrap();
            let categories: Vec<String> =
                serde_json::from_value(step["categories"].clone()).unwrap();
            messages
                .save_full_sync(step["next"].as_i64().unwrap(), &reasons, &categories, None)
                .unwrap();
            Value::Null
        }
        "update_sync_state" => {
            let args = &step["args"];
            messages
                .update_sync_state(|st| {
                    for (k, v) in args.as_object().unwrap() {
                        match k.as_str() {
                            "local_revision" => st.local_revision = v.as_i64().unwrap(),
                            "initial_full_sync_prepared" => {
                                st.initial_full_sync_prepared = v.as_bool().unwrap()
                            }
                            "other_full_sync_requested" => {
                                st.other_full_sync_requested = v.as_bool().unwrap()
                            }
                            "last_partial_full_syncs" => {
                                st.last_partial_full_syncs = v
                                    .as_object()
                                    .unwrap()
                                    .iter()
                                    .map(|(k, v)| (k.parse().unwrap(), v.as_i64().unwrap()))
                                    .collect()
                            }
                            other => panic!("{other}"),
                        }
                    }
                })
                .unwrap();
            Value::Null
        }
        "ensure_chat" => {
            messages.ensure_chat(s("chat")).unwrap();
            Value::Null
        }
        "local_put" => {
            let value = Some(&step["value"]).filter(|v| !v.is_null());
            run.store
                .local(ME)
                .put(s("section"), s("key"), value)
                .unwrap();
            Value::Null
        }
        "config" => {
            run.store
                .config(ME)
                .unwrap()
                .set_value(s("key"), s("value"))
                .unwrap();
            Value::Null
        }
        other => panic!("{other}"),
    }
}

fn state(run: &Run) -> Value {
    let messages = run.store.messages(ME);
    let local = run.store.local(ME);
    let mut chats = messages.chats().unwrap();
    chats.sort_by(|a, b| a.chat_id.cmp(&b.chat_id));
    let sync = messages.sync_state().unwrap();
    let full_sync = messages.full_sync().unwrap().map(|f| {
        json!({
            "next_local_revision": f.next_local_revision,
            "trigger_reasons": f.trigger_reasons.iter().map(|&r| TRIGGER_REASONS[r as usize]).collect::<Vec<_>>(),
            "categories": f.categories,
            "progress": f.progress,
        })
    });
    let sections: Map<String, Value> = SECTIONS
        .iter()
        .map(|s| {
            let mut section = local.section(s).unwrap();
            for v in section.values_mut() {
                if *s == "fullSyncDone" {
                    *v = json!(true);
                } else if *s == "readRanges" {
                    v["syncedAt"] = json!(v["syncedAt"].as_i64().unwrap_or(0) != 0);
                }
            }
            (s.to_string(), Value::Object(section))
        })
        .collect();
    json!({
        "chats": chats.iter().map(|c| json!({
            "chat_id": c.chat_id, "type": c.chat_type, "last_message": c.last_message,
            "last_message_id": c.last_message_id, "last_created_time": c.last_created_time,
            "message_count": c.message_count, "read_message_count": c.read_message_count, "read_up": c.read_up,
            "is_archived": c.is_archived,
        })).collect::<Vec<_>>(),
        "messages": chats.iter().map(|c| (c.chat_id.clone(), json!(messages.messages(&c.chat_id, 1000, None).unwrap())))
            .collect::<Map<String, Value>>(),
        "sync": {
            "local_revision": sync.local_revision, "global_revision": sync.global_revision,
            "individual_revision": sync.individual_revision,
            "initial_full_sync_prepared": sync.initial_full_sync_prepared,
            "other_full_sync_requested": sync.other_full_sync_requested,
            "last_partial_full_syncs": sync.last_partial_full_syncs.iter().map(|(k, v)| (k.to_string(), json!(v)))
                .collect::<Map<String, Value>>(),
        },
        "full_sync": full_sync,
        "local": sections,
        "profile": local.profile().unwrap(),
        "e2ee_enable": run.store.config(ME).unwrap().e2ee_enable().unwrap(),
    })
}

pub fn replay(fixture: &str) {
    let fx: Value = serde_json::from_str(fixture).unwrap();
    for sc in fx["scenarios"].as_array().unwrap() {
        let name = sc["name"].as_str().unwrap();
        let mut run = setup(sc["ordered"].as_bool().unwrap(), Signals::default());
        for (i, step) in sc["steps"].as_array().unwrap().iter().enumerate() {
            let at = format!("{name} step {i} {}", step["op"]);
            *run.fake.log.lock().unwrap() =
                step["log"].as_array().unwrap().iter().cloned().collect();
            *run.fake.conns.lock().unwrap() =
                step["conns"].as_array().unwrap().iter().cloned().collect();
            run.fake.conn_logs.lock().unwrap().clear();
            run.fake.connects.lock().unwrap().clear();
            let mut events = Vec::new();
            let got = run_step(&mut run, step, &mut events);
            assert_eq!(canon(&got), canon(&step["result"]), "{at}");
            assert!(
                run.fake.log.lock().unwrap().is_empty(),
                "{at}: calls left {:?}",
                run.fake.log.lock().unwrap()
            );
            let events: Vec<Value> = events.iter().map(Event::to_json).collect();
            assert_eq!(json!(events), step["events"], "{at} events");
            let conns: Vec<Value> = run
                .fake
                .conn_logs
                .lock()
                .unwrap()
                .iter()
                .map(|l| {
                    let l = l.lock().unwrap();
                    json!({"sent": l.sent, "closed": l.closed})
                })
                .collect();
            let expected: Vec<Value> = step["conns"]
                .as_array()
                .unwrap()
                .iter()
                .map(|c| json!({"sent": c["sent"], "closed": c["closed"]}))
                .collect();
            assert_eq!(conns, expected, "{at} frames");
            assert_eq!(
                json!(*run.fake.connects.lock().unwrap()),
                step["connects"],
                "{at} connects"
            );
            assert_eq!(
                canon(&json!(*run.fake.clock.lock().unwrap())),
                canon(&step["clock"]),
                "{at} clock"
            );
        }
        assert_eq!(
            canon(&json!(*run.sleeps.lock().unwrap())),
            canon(&sc["sleeps"]),
            "{name} sleeps"
        );
        let got = canon(&state(&run));
        let expected = canon(&sc["state"]);
        for key in expected.as_object().unwrap().keys() {
            assert_eq!(got[key], expected[key], "{name} state {key}");
        }
    }
}

pub fn check_ends_stream() {
    let calls = Arc::new(Mutex::new(0));
    let counted = calls.clone();
    let check = Arc::new(move || {
        let mut n = counted.lock().unwrap();
        *n += 1;
        if *n > 5 {
            return Err(Error::Stopped);
        }
        Ok(())
    });
    let mut run = setup(
        true,
        Signals {
            check,
            ..Signals::default()
        },
    );
    run.fake
        .conns
        .lock()
        .unwrap()
        .push_back(json!({"replies": [null, null]}));
    assert!(matches!(
        run.listener.run(&mut |_| {}, 3),
        Err(Error::Stopped)
    ));
    assert!(run.fake.conn_logs.lock().unwrap()[0].lock().unwrap().closed);
}

pub fn http_and_sync_errors_reconnect() {
    let mut run = setup(true, Signals::default());
    run.fake.conns.lock().unwrap().extend([
        json!({"status": 503}),
        json!({"replies": ["92410102d68000020614026e6f"]}),
        json!({"status": 401}),
    ]);
    let result = run.listener.run(&mut |_| {}, 2);
    assert_eq!(
        error_json(&result.unwrap_err())["message"],
        "push stream: gave up after 2 reconnects (push stream answered HTTP 401)"
    );
    assert_eq!(*run.sleeps.lock().unwrap(), [1.5, 10.0]);
}

const PING: &str = "000301020001";

fn follow_foreground(
    foreground: impl Fn(f64) -> bool + Send + Sync + 'static,
) -> (Vec<String>, f64) {
    let (mut sent, ended) = follow(foreground, |_| false, |_| false);
    sent.retain(|f| f != PING);
    (sent, ended)
}

fn follow(
    foreground: impl Fn(f64) -> bool + Send + Sync + 'static,
    awake: impl Fn(f64) -> bool + Send + Sync + 'static,
    poked: impl Fn(f64) -> bool + Send + Sync + 'static,
) -> (Vec<String>, f64) {
    type At = Box<dyn Fn(f64) -> bool + Send + Sync>;
    let clock = Arc::new(Mutex::new(None::<Arc<Mutex<f64>>>));
    let at = |f: At| -> Arc<dyn Fn() -> bool + Send + Sync> {
        let shared = clock.clone();
        Arc::new(move || {
            let clock = shared.lock().unwrap();
            f(clock.as_ref().map_or(1000.0, |c| *c.lock().unwrap()) - 1000.0)
        })
    };
    let mut run = setup(
        true,
        Signals {
            foreground: at(Box::new(foreground)),
            awake: at(Box::new(awake)),
            poked: at(Box::new(poked)),
            ..Signals::default()
        },
    );
    *clock.lock().unwrap() = Some(run.fake.clock.clone());
    run.fake
        .conns
        .lock()
        .unwrap()
        .push_back(json!({"replies": [null, null]}));
    assert!(matches!(run.listener.run(&mut |_| {}, 3), Err(Error::Idle)));
    let logs = run.fake.conn_logs.lock().unwrap();
    let log = logs[0].lock().unwrap();
    assert!(log.closed);
    let ended = *run.fake.clock.lock().unwrap() - 1000.0;
    let sent = log.sent.iter().filter(|f| f.starts_with("00030"));
    (sent.cloned().collect(), ended)
}

pub fn background_disconnects_after_30_seconds() {
    let (foreground, background) = ("00030000001e", "00030001001e");
    let (sent, ended) = follow_foreground(|t| t < 5.0);
    assert_eq!(sent, [foreground, background]);
    assert_eq!(ended, 35.0);
    let (sent, ended) = follow_foreground(|t| t < 5.0 || (20.0..25.0).contains(&t));
    assert_eq!(sent, [foreground, background, foreground, background]);
    assert_eq!(ended, 55.0);
    let (sent, ended) = follow_foreground(|_| false);
    assert_eq!(sent, [background]);
    assert_eq!(ended, 30.0);
}

pub fn a_push_extends_the_background_connection() {
    let background = "00030001001e";
    let (sent, ended) = follow(|_| false, |t| t < 50.0, |_| false);
    assert_eq!(sent, [background, PING]);
    assert_eq!(ended, 50.0);
    let once = AtomicBool::new(true);
    let poked = move |t| t >= 20.0 && once.swap(false, Ordering::SeqCst);
    let (sent, ended) = follow(|_| false, |_| false, poked);
    assert_eq!(sent, [background, PING]);
    assert_eq!(ended, 30.0);
}
