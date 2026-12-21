mod common;

use std::any::Any;
use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use common::{fixture, isolate, temp_store};
use line_mcp::backend::{self, Account, Call, Reply};
use line_mcp::watch::{
    self, channel_requested, delivery_mode, monitor_command, monitor_hint, poll_hint, AutoReply,
    ChannelSender, Clock, Mode, Options, Subscribe, WatchError, Watcher,
};
use line_store::{Package, Store};
use serde_json::{json, Map, Value};
use tempfile::TempDir;

const ME: &str = "u00000000000000000000000000000000";
const A: &str = "uaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const B: &str = "ubbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const G: &str = "c11111111111111111111111111111111";
const OA: &str = "uffffffffffffffffffffffffffffffff";

#[derive(Default)]
struct TestClock {
    mono: Mutex<f64>,
    poll: Mutex<f64>,
    slept: Mutex<Vec<f64>>,
    late: Mutex<Option<Box<dyn Fn() + Send>>>,
}

impl Clock for TestClock {
    fn monotonic(&self) -> f64 {
        *self.mono.lock().unwrap()
    }

    fn poll_now(&self) -> f64 {
        *self.poll.lock().unwrap()
    }

    fn poll_sleep(&self, seconds: f64) {
        self.slept.lock().unwrap().push(seconds);
        *self.poll.lock().unwrap() += seconds;
        if let Some(late) = self.late.lock().unwrap().as_ref() {
            late();
        }
    }
}

impl TestClock {
    fn advance(&self, seconds: f64) {
        *self.mono.lock().unwrap() += seconds;
    }
}

struct WatchAccount {
    store: Store,
    names: HashMap<String, String>,
    formatted: HashMap<String, Value>,
    log: Mutex<Vec<Value>>,
    status: Mutex<Value>,
    owned: Mutex<HashMap<String, Package>>,
}

impl Account for WatchAccount {
    fn as_any(&self) -> &dyn Any {
        self
    }

    fn mid(&self) -> String {
        ME.into()
    }

    fn store(&self) -> Store {
        self.store.clone()
    }

    fn call(&self, call: &Call) -> backend::Result<Reply> {
        let (entry, value) = match call {
            Call::ListPackageStickers { package_id } => (
                json!(["list_package_stickers", package_id]),
                json!({"package_id": package_id, "stickers": []}),
            ),
            Call::SendMessage {
                chat_id,
                text,
                reply_to_message_id,
            } => (
                json!(["send_message", chat_id, text, reply_to_message_id]),
                json!({"sent": true, "message_id": "900"}),
            ),
            Call::SendSticker {
                chat_id,
                package_id,
                sticker_id,
                reply_to_message_id,
            } => (
                json!([
                    "send_sticker",
                    chat_id,
                    package_id,
                    sticker_id,
                    reply_to_message_id
                ]),
                json!({"sent": true, "package_id": package_id, "sticker_id": sticker_id}),
            ),
            Call::GetMessages {
                chat_id,
                mark_as_read,
                refresh,
                ..
            } => (
                json!(["get_messages", chat_id, mark_as_read, refresh]),
                json!({"read_receipt_sent": true}),
            ),
            other => panic!("unexpected call {other:?}"),
        };
        self.log.lock().unwrap().push(entry);
        Ok(Reply { value, data: None })
    }

    fn names(&self, ids: &[String]) -> backend::Result<HashMap<String, String>> {
        Ok(ids
            .iter()
            .map(|m| (m.clone(), self.names.get(m).cloned().unwrap_or_default()))
            .collect())
    }

    fn official_chats(&self, ids: &[String]) -> backend::Result<HashSet<String>> {
        Ok(ids.iter().filter(|c| *c == OA).cloned().collect())
    }

    fn format_message(&self, message: &Value, _names: &HashMap<String, String>) -> Value {
        self.formatted[message["id"].as_str().unwrap()].clone()
    }

    fn owned_package(&self, package_id: &str) -> backend::Result<Package> {
        self.owned
            .lock()
            .unwrap()
            .get(package_id)
            .cloned()
            .ok_or_else(|| backend::Error::new(format!("package {package_id} is not owned")))
    }

    fn session_replaced(&self) -> bool {
        false
    }

    fn ensure_events(&self) -> backend::Result<()> {
        Ok(())
    }

    fn stop_events(&self) {}

    fn events_status(&self) -> Option<Value> {
        Some(self.status.lock().unwrap().clone())
    }

    fn check_ready(&self) -> backend::Result<()> {
        Ok(())
    }

    fn before_action(&self) {}
}

struct Scenario {
    clock: Arc<TestClock>,
    pid: u32,
    names: HashMap<String, String>,
    formatted: HashMap<String, Value>,
    dir: Option<TempDir>,
    account: Option<Arc<WatchAccount>>,
    watcher: Option<Arc<Watcher>>,
    opens: Arc<AtomicUsize>,
    out: Arc<Mutex<Vec<Value>>>,
    quiet: f64,
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64
}

fn attempt(r: watch::Result<Value>) -> Value {
    match r {
        Ok(v) => json!({"result": v}),
        Err(e @ WatchError::Refused(_)) => json!({"error": e.to_string()}),
        Err(e) => panic!("{e}"),
    }
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .into_iter()
        .flatten()
        .filter_map(|x| x.as_str().map(str::to_string))
        .collect()
}

fn opt(v: &Value) -> Option<String> {
    v.as_str().map(str::to_string)
}

fn collector(out: &Arc<Mutex<Vec<Value>>>) -> ChannelSender {
    let out = out.clone();
    Arc::new(move |params| {
        out.lock().unwrap().push(params);
        Ok(())
    })
}

fn add_message(store: &Store, op: &Value) {
    let chat = op["chat"].as_str().unwrap();
    let m = json!({
        "id": op["id"], "from": op["from"], "to": chat, "contentType": op["type"].as_i64().unwrap_or(0),
        "text": op["text"], "createdTime": now_ms() - op["age"].as_i64().unwrap_or(0),
        "contentMetadata": op.get("meta").cloned().unwrap_or(json!({})),
    });
    store
        .messages(ME)
        .add_message(chat, &m, false, true)
        .unwrap();
}

impl Scenario {
    fn watcher(&self) -> &Arc<Watcher> {
        self.watcher.as_ref().unwrap()
    }

    fn account(&self) -> &Arc<WatchAccount> {
        self.account.as_ref().unwrap()
    }

    fn store(&self) -> Store {
        self.account().store.clone()
    }

    fn open(&self, channel: bool, probe_now: bool) -> Arc<Watcher> {
        let account = self.account().clone();
        let opens = self.opens.clone();
        let opener: watch::Opener = Arc::new(move || {
            opens.fetch_add(1, Ordering::SeqCst);
            Ok(account.clone() as Arc<dyn Account>)
        });
        let options = Options {
            clock: self.clock.clone(),
            tick: None,
            quiet_seconds: self.quiet,
            probe_delay: if probe_now {
                0.0
            } else {
                Options::default().probe_delay
            },
            channel_possible: Some(channel),
        };
        let w = Watcher::new(
            opener,
            Arc::default(),
            self.store(),
            self.pid,
            "line",
            options,
        );
        w.set_channel(Some(collector(&self.out)));
        w
    }

    fn make(&mut self, channel: bool, quiet: f64) {
        let (dir, store) = temp_store();
        self.account = Some(Arc::new(WatchAccount {
            store,
            names: self.names.clone(),
            formatted: self.formatted.clone(),
            log: Mutex::default(),
            status: Mutex::new(json!({"push": "running"})),
            owned: Mutex::default(),
        }));
        self.dir = Some(dir);
        self.opens.store(0, Ordering::SeqCst);
        self.out.lock().unwrap().clear();
        self.quiet = quiet;
        self.watcher = Some(self.open(channel, false));
    }

    fn subscribe(&self, args: &Value) -> Value {
        let chat_ids = match &args["chat_id"] {
            Value::String(c) => vec![c.clone()],
            v => strings(v),
        };
        let request = Subscribe {
            chat_ids,
            from_mids: strings(&args["from_mids"]),
            only_mentions: args["only_mentions"].as_bool().unwrap_or(false),
            auto_reply: args["auto_reply"].as_bool().unwrap_or(false),
            instructions: args["instructions"].as_str().unwrap_or_default().into(),
            keywords: strings(&args["keywords"]),
            include_official: args["include_official"].as_bool().unwrap_or(false),
        };
        attempt(self.watcher().subscribe(&request, mode(&args["mode"])))
    }

    fn state(&self) -> Value {
        match self.store().watch(self.pid as i64).session().unwrap() {
            None => json!({"exists": false, "channel": null, "subs": [], "replies": {}}),
            Some(s) => {
                let replies: Map<String, Value> = s
                    .subs
                    .iter()
                    .map(|x| (x.chat_id.clone(), x.replies.len().into()))
                    .collect();
                json!({"exists": true, "channel": s.channel,
                       "subs": s.subs.iter().map(|x| x.chat_id.clone()).collect::<Vec<_>>(), "replies": replies})
            }
        }
    }

    fn channel(&self) -> Value {
        let out = self.out.lock().unwrap();
        out.iter()
            .map(|o| {
                let mut o = o.clone();
                let content = o["content"].as_str().unwrap();
                let masked = match content.find("\"code\": \"") {
                    Some(i) => format!("{}<code>{}", &content[..i + 9], &content[i + 17..]),
                    None => content.to_string(),
                };
                o["content"] = masked.into();
                o
            })
            .collect()
    }

    fn run(&mut self, name: &str, op: &Value) {
        let kind = op["op"].as_str().unwrap();
        let got = match kind {
            "make" => {
                self.make(
                    op["channel"].as_bool().unwrap_or(false),
                    op["quiet"].as_f64().unwrap_or(0.0),
                );
                None
            }
            "msg" => {
                add_message(&self.store(), op);
                None
            }
            "tick" => {
                for _ in 0..op["times"].as_u64().unwrap_or(1) {
                    self.watcher().tick().unwrap();
                    self.clock.advance(op["advance"].as_f64().unwrap_or(0.0));
                }
                None
            }
            "advance" => {
                self.clock.advance(op["seconds"].as_f64().unwrap());
                None
            }
            "subscribe" => Some(self.subscribe(&op["args"])),
            "unsubscribe" => Some(attempt(
                self.watcher()
                    .unsubscribe(op["chat_id"].as_str().unwrap_or_default()),
            )),
            "list" => Some(attempt(self.watcher().list(mode(&op["mode"])))),
            "auto_reply" => {
                let a = &op["args"];
                let before = self.account().log.lock().unwrap().len();
                let reply = AutoReply {
                    chat_id: a["chat_id"].as_str().unwrap().into(),
                    text: a["text"].as_str().unwrap_or_default().into(),
                    reply_to_message_id: opt(&a["reply_to_message_id"]),
                    sticker_package_id: opt(&a["sticker_package_id"]),
                    sticker_id: opt(&a["sticker_id"]),
                };
                let result = attempt(self.watcher().auto_reply(&reply));
                let log = self.account().log.lock().unwrap()[before..].to_vec();
                assert_eq!(
                    Value::Array(log),
                    op["log"],
                    "{name}: auto_reply log {}",
                    op["args"]
                );
                Some(result)
            }
            "wait" => {
                self.clock.slept.lock().unwrap().clear();
                if op["late"].as_bool().unwrap_or(false) {
                    let late = &op["late_msg"];
                    let id = late["id"].as_str().unwrap().to_string();
                    let (store, watcher) = (self.store(), self.watcher().clone());
                    *self.clock.late.lock().unwrap() = Some(Box::new(move || {
                        add_message(
                            &store,
                            &json!({"id": id, "chat": A, "from": A, "text": "late"}),
                        );
                        watcher.tick().unwrap();
                    }));
                }
                let result = attempt(
                    self.watcher()
                        .wait_events(op["key"].as_str().unwrap(), op["wait"].as_i64().unwrap()),
                );
                *self.clock.late.lock().unwrap() = None;
                let slept = self.clock.slept.lock().unwrap().clone();
                assert_eq!(json!(slept), op["slept"], "{name}: slept");
                Some(result)
            }
            "confirm" => {
                let code = match op["code"].as_str() {
                    Some(c) => c.to_string(),
                    None => {
                        let out = self.out.lock().unwrap();
                        let last: Value =
                            serde_json::from_str(out.last().unwrap()["content"].as_str().unwrap())
                                .unwrap();
                        last["code"].as_str().unwrap().to_string()
                    }
                };
                Some(attempt(
                    self.watcher().confirm_channel(&code, op["client"].as_str()),
                ))
            }
            "events" => {
                let events = self
                    .store()
                    .watch(self.pid as i64)
                    .events_after("test")
                    .unwrap();
                Some(
                    events
                        .iter()
                        .map(|(_, e)| serde_json::from_str::<Value>(e).unwrap())
                        .collect(),
                )
            }
            "channel" => Some(self.channel()),
            "reconnect" => {
                let w = self.open(
                    op["channel"].as_bool().unwrap_or(false),
                    op["probe_now"].as_bool().unwrap_or(false),
                );
                self.opens.store(0, Ordering::SeqCst);
                let subs = json!(w.subscriptions());
                self.watcher = Some(w);
                Some(subs)
            }
            "env" => {
                for (k, v) in op["vars"].as_object().unwrap() {
                    match v.as_str() {
                        Some(v) => std::env::set_var(k, v),
                        None => std::env::remove_var(k),
                    }
                }
                None
            }
            "status" => {
                *self.account().status.lock().unwrap() = op["value"].clone();
                None
            }
            "break_channel" => {
                self.watcher().set_channel(Some(Arc::new(|_| Err(()))));
                None
            }
            "state" => Some(self.state()),
            "delivery" => Some(json!(self.watcher().delivery())),
            "calls" => Some(json!(self.opens.swap(0, Ordering::SeqCst))),
            "owned" => {
                let packages = op["packages"].as_object().unwrap().iter().map(|(id, p)| {
                    let package = Package {
                        package_id: id.clone(),
                        name: opt(&p["name"]),
                        resource_type: p["resource_type"].as_i64(),
                        ..Package::default()
                    };
                    (id.clone(), package)
                });
                *self.account().owned.lock().unwrap() = packages.collect();
                None
            }
            "stickers" => {
                let store = self.store();
                let stickers = store.stickers();
                for (pkg, ids) in op["packages"].as_object().into_iter().flatten() {
                    stickers
                        .save_package_stickers(pkg, &strings(ids), None)
                        .unwrap();
                }
                for d in op["describe"].as_array().into_iter().flatten() {
                    stickers
                        .describe(
                            d[0].as_str().unwrap(),
                            d[1].as_str().unwrap(),
                            d[2].as_str().unwrap(),
                        )
                        .unwrap();
                }
                None
            }
            other => panic!("unknown op {other}"),
        };
        if let Some(got) = got {
            let command = monitor_command(self.pid);
            let got: Value = serde_json::from_str(
                &got.to_string()
                    .replace(&json_inner(&command), "'<exe>' --watch <pid>"),
            )
            .unwrap();
            assert!(
                got == op["expect"],
                "{name}: {}\n got: {got}\nwant: {}",
                op["op"],
                op["expect"]
            );
        }
    }
}

fn json_inner(s: &str) -> String {
    let quoted = serde_json::to_string(s).unwrap();
    quoted[1..quoted.len() - 1].to_string()
}

fn mode(v: &Value) -> Mode {
    if v == "poll" {
        Mode::Poll
    } else {
        Mode::Monitor
    }
}

fn names() -> HashMap<String, String> {
    [
        (A, "Amy"),
        (B, "Bob"),
        (G, "Group"),
        (ME, "me"),
        (OA, "Shop"),
    ]
    .into_iter()
    .map(|(k, v)| (k.into(), v.into()))
    .collect()
}

fn formatted(ops: &Value) -> HashMap<String, Value> {
    let mut out = HashMap::new();
    for op in ops.as_array().unwrap() {
        if let Some(f) = op.get("formatted") {
            out.insert(op["id"].as_str().unwrap().to_string(), f.clone());
        }
        if let Some(late) = op.get("late_msg") {
            out.insert(
                late["id"].as_str().unwrap().to_string(),
                late["formatted"].clone(),
            );
        }
    }
    out
}

#[test]
fn scenarios() {
    let _env = isolate();
    let clock = Arc::new(TestClock {
        poll: Mutex::new(100.0),
        ..TestClock::default()
    });
    for (name, ops) in fixture("mcp_watch.json")["scenarios"].as_object().unwrap() {
        *clock.mono.lock().unwrap() = 1000.0;
        let mut scenario = Scenario {
            clock: clock.clone(),
            pid: std::process::id(),
            names: names(),
            formatted: formatted(ops),
            dir: None,
            account: None,
            watcher: None,
            opens: Arc::default(),
            out: Arc::default(),
            quiet: 0.0,
        };
        for op in ops.as_array().unwrap() {
            scenario.run(name, op);
        }
        std::env::remove_var("LINE_AUTO_REPLY_PER_HOUR");
    }
}

#[test]
fn delivery() {
    let _env = isolate();
    let misc = fixture("mcp_watch.json");
    for case in misc["channel_requested"].as_array().unwrap() {
        let args: Vec<String> = case[0]
            .as_str()
            .unwrap()
            .split_whitespace()
            .map(str::to_string)
            .collect();
        assert_eq!(channel_requested(&args, "line"), case[1], "{}", case[0]);
    }
    for case in misc["delivery_mode"].as_array().unwrap() {
        match case[0].as_str() {
            Some(v) => std::env::set_var("LINE_WATCH_DELIVERY", v),
            None => std::env::remove_var("LINE_WATCH_DELIVERY"),
        }
        let got = match delivery_mode(case[1].as_str()) {
            Ok(Mode::Monitor) => json!("monitor"),
            Ok(Mode::Poll) => json!("poll"),
            Err(e) => json!({"error": e.to_string()}),
        };
        assert_eq!(got, case[2], "{case}");
    }
    std::env::remove_var("LINE_WATCH_DELIVERY");
    assert_eq!(poll_hint(), misc["poll_hint"]);
    let exe = std::env::current_exe()
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let mut hint = monitor_hint(monitor_command(4242));
    hint["command"] = hint["command"]
        .as_str()
        .unwrap()
        .replace(&exe, "<exe>")
        .replace("\"<exe>\"", "'<exe>'")
        .into();
    assert_eq!(hint, misc["monitor_hint"]);
}
