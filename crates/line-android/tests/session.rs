use std::collections::{BTreeMap, VecDeque};
use std::io;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use line_android::compact::{write_i32, PATH_PLAIN};
use line_android::config::AndroidConfig;
use line_android::session::{
    bulk_setting_chunks, reset_startup, Clock, E2ee, Params, RefreshRequired, Rpc, SavedState,
    Session, BULK_SETTING_KEYS,
};
use line_android::transport::{self, unwrap_result, NativeError};
use line_core::thrift::{compact, ThriftValue};
use line_store::{Store, Tokens, REFRESH_LEASE};
use md5::{Digest, Md5};
use serde_json::{json, Map, Value};
use tempfile::TempDir;

const ME: &str = "u00000000000000000000000000000000";

fn fixture() -> &'static Value {
    static DATA: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    DATA.get_or_init(|| {
        let path = format!("{}/../../fixtures/session.json", env!("CARGO_MANIFEST_DIR"));
        serde_json::from_str(
            &std::fs::read_to_string(path)
                .unwrap()
                .replace(" (o2.a false)", "")
                .replace(" like hg5.g", ""),
        )
        .unwrap()
    })
}

fn case(name: &str) -> &'static Value {
    fixture()["cases"]
        .as_array()
        .unwrap()
        .iter()
        .find(|c| c["name"] == name)
        .unwrap_or_else(|| panic!("no case {name}"))
}

fn now() -> f64 {
    fixture()["now"].as_f64().unwrap()
}

#[derive(Default)]
struct Replay {
    config: AndroidConfig,
    script: Mutex<VecDeque<Value>>,
    sent: Mutex<Vec<Value>>,
    on_refresh_required: Mutex<Option<RefreshRequired>>,
}

impl Replay {
    fn new(exchanges: &Value) -> Arc<Self> {
        let replay = Self::default();
        replay.push(
            exchanges
                .as_array()
                .unwrap()
                .iter()
                .map(|e| e["reply"].clone()),
        );
        Arc::new(replay)
    }

    fn push(&self, replies: impl IntoIterator<Item = Value>) {
        self.script.lock().unwrap().extend(replies);
    }

    fn record(&self, path: &str, method: &str, headers: &[(&str, &str)], body: &[u8]) -> Value {
        let headers: Vec<[&str; 2]> = headers.iter().map(|(k, v)| [*k, *v]).collect();
        self.sent.lock().unwrap().push(json!({
            "path": path, "method": method, "headers": headers, "body": hex::encode(body),
        }));
        let reply = self
            .script
            .lock()
            .unwrap()
            .pop_front()
            .expect("unexpected request");
        let refresh = reply["headers"]
            .as_array()
            .is_some_and(|h| h.iter().any(|p| p[0] == "x-line-access-refresh-required"));
        if refresh {
            let token = headers
                .iter()
                .find(|h| h[0] == "x-line-access")
                .map(|h| h[1]);
            if let Some(f) = self.on_refresh_required.lock().unwrap().as_ref() {
                f(token);
            }
        }
        reply
    }

    fn methods(&self) -> Vec<String> {
        self.sent
            .lock()
            .unwrap()
            .iter()
            .map(|r| r["method"].as_str().unwrap().to_string())
            .collect()
    }
}

fn status_error(method: &str, reply: &Value) -> Option<transport::Error> {
    if let Some(msg) = reply["io"].as_str() {
        return Some(io::Error::other(msg.to_string()).into());
    }
    let status = reply["status"].as_i64().unwrap_or(200);
    (status != 200).then(|| NativeError::http(method, "", status).into())
}

impl Rpc for Replay {
    fn config(&self) -> &AndroidConfig {
        &self.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        _timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        let reply = self.record(
            path,
            method,
            headers,
            &compact::write_request(method, params, 1),
        );
        if let Some(e) = status_error(method, &reply) {
            return Err(e);
        }
        let body = hex::decode(reply["body"].as_str().unwrap()).unwrap();
        if body.is_empty() {
            return Ok(None);
        }
        Ok(unwrap_result(
            method,
            compact::read_response(&body).unwrap(),
        )?)
    }

    fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        let reply = self.record(path, method, headers, body);
        match status_error(method, &reply) {
            Some(e) => Err(e),
            None => Ok(hex::decode(reply["body"].as_str().unwrap()).unwrap()),
        }
    }

    fn on_refresh_required(&self, f: RefreshRequired) {
        *self.on_refresh_required.lock().unwrap() = Some(f);
    }
}

struct TestClock {
    now: f64,
    sleeps: Mutex<Vec<f64>>,
}

impl Clock for TestClock {
    fn now(&self) -> f64 {
        self.now
    }

    fn sleep(&self, secs: f64) {
        self.sleeps.lock().unwrap().push(secs);
    }

    fn uniform(&self, low: f64, high: f64) -> f64 {
        low + (high - low) * 0.25
    }
}

static SERIAL: Mutex<()> = Mutex::new(());

struct Harness {
    _serial: MutexGuard<'static, ()>,
    _dir: TempDir,
    store: Store,
    replay: Arc<Replay>,
    clock: Arc<TestClock>,
}

impl Harness {
    fn new(exchanges: &Value) -> Self {
        let serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let dir = TempDir::new().unwrap();
        let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
        Self {
            _serial: serial,
            _dir: dir,
            store,
            replay: Replay::new(exchanges),
            clock: Arc::new(TestClock {
                now: now(),
                sleeps: Mutex::new(Vec::new()),
            }),
        }
    }

    fn session(&self, tokens: Tokens) -> Session {
        reset_startup(ME);
        Session::new(self.store.clone(), self.replay.clone(), tokens)
            .unwrap()
            .with_clock(self.clock.clone())
    }

    fn plain(&self) -> Session {
        self.session(tokens(None, None, None))
    }

    fn save_login(&self, v3: Map<String, Value>) {
        self.store
            .save_tokens(&Tokens {
                login_at: Some(1.0),
                ..tokens(Some("REFRESH"), Some(v3), Some(now() as i64 - 3600))
            })
            .unwrap();
    }

    fn check_exchanges(&self, c: &Value) {
        let android_id = self.store.device().android_id().unwrap();
        let swap = |hex_body: &str| {
            let ours = hex::encode(hex::encode(Md5::digest(android_id.as_bytes())));
            let theirs = hex::encode(hex::encode(Md5::digest(
                fixture()["android_id"].as_str().unwrap().as_bytes(),
            )));
            hex_body.replace(&theirs, &ours)
        };
        let sent = self.replay.sent.lock().unwrap();
        let want = c["exchanges"].as_array().unwrap();
        assert_eq!(
            sent.len(),
            want.len(),
            "{}: {:?}",
            c["name"],
            self.replay.methods()
        );
        for (got, want) in sent.iter().zip(want) {
            assert_eq!(got["path"], want["path"], "{}", c["name"]);
            assert_eq!(got["method"], want["method"], "{}", c["name"]);
            assert_eq!(
                got["headers"], want["headers"],
                "{} {}",
                c["name"], want["method"]
            );
            assert_eq!(
                got["body"].as_str().unwrap(),
                swap(want["body"].as_str().unwrap()),
                "{} {}",
                c["name"],
                want["method"]
            );
        }
        assert!(
            self.replay.script.lock().unwrap().is_empty(),
            "{}",
            c["name"]
        );
    }

    fn check_state(&self, want: &Value) {
        let config = self.store.config(ME).unwrap();
        let map: BTreeMap<String, String> =
            serde_json::from_value(want["configMap"].clone()).unwrap();
        assert_eq!(config.current(), &map);
        assert_eq!(
            config.e2ee_enable().unwrap(),
            want["e2eeEnable"].as_bool().unwrap()
        );
        assert_eq!(
            self.store
                .device()
                .retry_notify_registration_complete()
                .unwrap(),
            want["retryNotify"].as_bool().unwrap()
        );
        let profile = self.store.local(ME).profile().unwrap().map(Value::Object);
        assert_eq!(profile.unwrap_or(Value::Null), want["profile"]);
        let tokens = self.store.tokens().unwrap();
        match (&tokens, want["tokens"].as_object()) {
            (None, None) => {}
            (Some(t), Some(w)) => {
                assert_eq!(t.auth_token.as_deref(), w["auth_token"].as_str());
                assert_eq!(t.refresh_token.as_deref(), w["refresh_token"].as_str());
                assert_eq!(t.mid.as_deref(), w["mid"].as_str());
                assert_eq!(Value::Object(t.token_v3.clone()), w["token_v3"]);
                let rewritten = w["saved_at"].as_f64() == Some(now());
                assert_eq!(t.saved_at != Some(now() as i64 - 3600), rewritten);
            }
            other => panic!("tokens differ: {other:?}"),
        }
    }

    fn sleeps(&self) -> Vec<f64> {
        self.clock.sleeps.lock().unwrap().clone()
    }
}

fn tokens(refresh: Option<&str>, v3: Option<Map<String, Value>>, saved_at: Option<i64>) -> Tokens {
    Tokens {
        mid: Some(ME.into()),
        auth_token: Some("TOKEN".into()),
        refresh_token: refresh.map(String::from),
        token_v3: v3.unwrap_or_default(),
        saved_at,
        ..Tokens::default()
    }
}

fn v3(extra: Value) -> Map<String, Value> {
    let mut m =
        json!({"accessToken": "TOKEN", "refreshToken": "REFRESH", "durationUntilRefreshInSec": 10})
            .as_object()
            .unwrap()
            .clone();
    m.extend(extra.as_object().unwrap().clone());
    m
}

fn err_text<T>(r: line_android::session::Result<T>) -> Value {
    r.err()
        .map_or(Value::Null, |e| json!(format!("NativeError: {e}")))
}

fn post_login(name: &str) {
    let c = case(name);
    let h = Harness::new(&c["exchanges"]);
    if c["setup"]["preload"] == true {
        let map = BTreeMap::from([("a".to_string(), "b".to_string())]);
        h.store
            .config(ME)
            .unwrap()
            .apply_configurations(3, &map)
            .unwrap();
    }
    let s = h.plain();
    let out = s.post_login_sync().unwrap();
    assert_eq!(out.to_json(), c["result"], "{name}");
    assert_eq!(
        s.profile_region_code()
            .map(Value::from)
            .unwrap_or(Value::Null),
        c["profileRegionCode"]
    );
    h.check_exchanges(c);
    h.check_state(&c["state"]);
}

#[test]
fn post_login_requests() {
    for name in [
        "post_login_success",
        "post_login_profile_fails",
        "post_login_bulk_fails",
        "post_login_bulk_error_key",
        "post_login_configurations_fail",
        "post_login_settings_fail",
        "post_login_notify_fails",
        "post_login_configuration_loaded",
    ] {
        post_login(name);
    }
}

#[test]
fn startup_resends_failed_notify() {
    let c = case("startup_retry");
    let h = Harness::new(&c["exchanges"]);
    let s = h.plain();
    s.post_login_sync().unwrap();
    let same = s.startup().unwrap();
    let next = h.plain().startup().unwrap();
    let after = h.plain().startup().unwrap();
    let as_json = |r: Option<bool>| match r {
        Some(ok) => {
            json!({"notifyRegistrationComplete": if ok { "ok" } else { "failed (retry kept)" }})
        }
        None => json!({}),
    };
    assert_eq!(
        json!([as_json(same), as_json(next), as_json(after)]),
        c["results"]
    );
    h.check_exchanges(c);
    h.check_state(&c["state"]);
}

#[test]
fn update_notification_token_request() {
    let name = hex::encode("updateNotificationToken");
    let exception = format!("82410117{name}1c150200");
    let h = Harness::new(&json!([
        {"reply": {"status": 200, "body": format!("82410117{name}00"), "headers": []}},
        {"reply": {"status": 200, "body": format!("{exception}00"), "headers": []}},
    ]));
    let s = h.plain();
    s.update_notification_token("fid:abc").unwrap();
    let err = s.update_notification_token("fid:abc").unwrap_err();
    assert_eq!(err.native().unwrap().code, Some(1));
    let request = json!({
        "path": "/S4",
        "method": "updateNotificationToken",
        "headers": [["x-line-access", "TOKEN"]],
        "body": format!("82210117{name}2807{}152a00", hex::encode("fid:abc")),
    });
    assert_eq!(*h.replay.sent.lock().unwrap(), [request.clone(), request]);
}

#[test]
fn configurations_revision_per_process() {
    let c = case("configurations_revision");
    let h = Harness::new(&c["exchanges"]);
    let s = h.plain();
    let results: Vec<Value> = [2, 3]
        .into_iter()
        .map(|reason| {
            let r = s.get_configurations(reason).unwrap();
            json!({"revision": r.revision, "configMap": r.config_map})
        })
        .collect();
    h.plain().get_configurations(2).unwrap();
    assert_eq!(Value::from(results), c["results"]);
    h.check_exchanges(c);
    h.check_state(&c["state"]);
}

#[test]
fn bulk_setting_order() {
    let c = case("bulk_chunks");
    assert_eq!(json!(bulk_setting_chunks(&BULK_SETTING_KEYS)), c["default"]);
    let keys: Vec<String> = (0..33).map(|i| format!("k{i}")).collect();
    let keys: Vec<&str> = keys.iter().map(String::as_str).collect();
    assert_eq!(json!(bulk_setting_chunks(&keys)), c["k33"]);
}

fn refresh(name: &str, extra: Value, saved_at: i64, calls: usize) {
    let c = case(name);
    let h = Harness::new(&c["exchanges"]);
    h.save_login(v3(extra.clone()));
    let s = h.session(tokens(Some("REFRESH"), Some(v3(extra)), Some(saved_at)));
    let errors: Vec<Value> = (0..calls).map(|_| err_text(s.get_profile(1))).collect();
    assert_eq!(Value::from(errors), c["errors"], "{name}");
    let sleeps = h.sleeps();
    let want: Vec<f64> = serde_json::from_value(c["sleeps"].clone()).unwrap();
    assert_eq!(sleeps.len(), want.len(), "{name}");
    assert!(
        sleeps.iter().zip(&want).all(|(a, b)| (a - b).abs() < 1e-9),
        "{name}: {sleeps:?}"
    );
    assert_eq!(
        s.access_token(),
        c["accessToken"].as_str().unwrap(),
        "{name}"
    );
    assert_eq!(
        s.refresh_token().as_deref(),
        c["refreshToken"].as_str(),
        "{name}"
    );
    h.check_exchanges(c);
    h.check_state(&c["state"]);
    if let Some(restart) = c.get("restart") {
        let t = h.store.tokens().unwrap().unwrap();
        let again = h.session(Tokens {
            login_at: None,
            ..t
        });
        assert_eq!(
            again.refresh_token().as_deref(),
            restart["refreshToken"].as_str()
        );
    }
}

#[test]
fn refresh_rounds() {
    let n = now() as i64;
    let policy = json!({"refreshApiRetryPolicy": {
        "initialDelayInMillis": 5000, "maxDelayInMillis": 8000, "multiplier": 2.0, "jitterRate": 0.0}});
    refresh("refresh_round", json!({}), n - 3600, 2);
    refresh("refresh_not_due", json!({}), n, 1);
    refresh(
        "refresh_issue_time_ignored",
        json!({"tokenIssueTimeEpochSec": 1}),
        n,
        1,
    );
    refresh("refresh_http_retry", json!({}), n - 3600, 1);
    refresh("refresh_http_persistent", json!({}), n - 3600, 2);
    refresh("refresh_io_report", json!({}), n - 3600, 1);
    refresh("refresh_server_policy", policy, n - 3600, 1);
    refresh("refresh_response_policy", json!({}), n - 3600, 1);
    refresh("refresh_invalid_report", json!({}), n - 3600, 1);
    refresh("refresh_invalid_refresh", json!({}), n - 3600, 1);
    refresh("refresh_required_header", json!({}), n, 1);
    refresh("must_refresh_119", json!({}), n, 1);
    refresh("must_refresh_119_failing", json!({}), n, 2);
}

#[test]
fn renew_without_refresh_token() {
    let c = case("no_refresh_token");
    let h = Harness::new(&c["exchanges"]);
    assert_eq!(err_text(h.plain().renew_token(Duration::ZERO)), c["error"]);
    h.check_exchanges(c);
}

#[test]
fn force_logout() {
    for (name, path) in [
        ("force_logout_code_1", "/S4"),
        ("force_logout_code_5", "/S4"),
        ("force_logout_other_path", "/US4"),
    ] {
        let c = case(name);
        let h = Harness::new(&c["exchanges"]);
        h.save_login(v3(json!({})));
        let s = h.session(tokens(
            Some("REFRESH"),
            Some(v3(json!({}))),
            Some(now() as i64),
        ));
        let res = if path == "/S4" {
            s.get_settings(2).map(drop)
        } else {
            s.bulk_get_settings().map(drop)
        };
        assert_eq!(err_text(res), c["error"], "{name}");
        h.check_exchanges(c);
        h.check_state(&c["state"]);
    }
}

fn ok_refresh() -> Vec<Value> {
    let body = |name: &str, fields: Vec<(i16, ThriftValue)>| {
        let mut w = compact::CompactWriter::new();
        w.write_message_begin(name, line_core::thrift::MessageType::Reply, 0);
        w.write_struct_begin();
        w.write_field_begin(line_core::thrift::CompactType::Struct, 0);
        w.write_value(&ThriftValue::Struct(fields));
        w.write_field_stop();
        json!({"status": 200, "body": hex::encode(w.into_bytes())})
    };
    vec![
        body("reportRefreshedAccessToken", vec![]),
        body(
            "refresh",
            vec![
                (1, ThriftValue::String("TOKEN2".into())),
                (2, ThriftValue::I64(3600)),
                (4, ThriftValue::I64(1)),
            ],
        ),
        body("reportRefreshedAccessToken", vec![]),
    ]
}

fn zigzag64(n: i64) -> Vec<u8> {
    let mut v = ((n << 1) ^ (n >> 63)) as u64;
    let mut out = Vec::new();
    while v >= 0x80 {
        out.push((v as u8 & 0x7f) | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
    out
}

#[test]
fn compact_send_refreshes_on_119() {
    let h = Harness::new(&json!([]));
    let error = [vec![0u8], write_i32(119)].concat();
    let ok = [
        vec![1u8],
        write_i32(0),
        zigzag64(6005),
        zigzag64(1_700_000_000_002),
    ]
    .concat();
    h.replay
        .push([json!({"status": 200, "body": hex::encode(&error)})]);
    h.replay.push(ok_refresh());
    h.replay
        .push([json!({"status": 200, "body": hex::encode(&ok)})]);
    let s = h.session(tokens(
        Some("REFRESH"),
        Some(v3(json!({}))),
        Some(now() as i64),
    ));
    let sent = s.send_compact(PATH_PLAIN, b"BODY", 1).unwrap();
    assert_eq!(sent, ("6005".to_string(), 1_700_000_000_002));
    assert_eq!(
        h.replay.methods(),
        [
            "sendMessage",
            "reportRefreshedAccessToken",
            "refresh",
            "reportRefreshedAccessToken",
            "sendMessage"
        ]
    );
    let sent = h.replay.sent.lock().unwrap();
    assert_eq!(sent[0]["body"], sent[4]["body"]);
    assert_eq!(
        sent[0]["headers"],
        json!([["x-line-access", "TOKEN"], ["x-lai", "1"]])
    );
    assert_eq!(
        sent[4]["headers"],
        json!([["x-line-access", "TOKEN2"], ["x-lai", "1"]])
    );
}

#[test]
fn shared_login_between_processes() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("line.db");
    let open = || Store::open_with_key(&path, &[7; 32]).unwrap();
    let base = Harness::new(&json!([]));
    let first = open();
    first
        .save_tokens(&Tokens {
            login_at: Some(1.0),
            ..tokens(
                Some("REFRESH"),
                Some(v3(json!({}))),
                Some(now() as i64 - 3600),
            )
        })
        .unwrap();
    let session = |store: Store, replay: Arc<Replay>| {
        Session::new(store.clone(), replay, store.tokens().unwrap().unwrap())
            .unwrap()
            .with_clock(base.clock.clone())
    };
    let ra = Arc::new(Replay::default());
    ra.push([json!({"status": 200, "body": ""})]);
    ra.push(ok_refresh());
    let a = session(first, ra.clone());
    let rb = Arc::new(Replay::default());
    let b = session(open(), rb.clone());
    let re = Arc::new(Replay::default());
    re.push([json!({"status": 200, "body": ""})]);
    let e = session(open(), re.clone());

    a.get_profile(1).unwrap();
    assert_eq!(a.access_token(), "TOKEN2");
    assert_eq!(b.saved_state().unwrap(), SavedState::Refreshed);
    b.renew_token(Duration::ZERO).unwrap();
    assert!(rb.methods().is_empty());
    assert_eq!(b.access_token(), "TOKEN2");
    e.get_profile(1).unwrap();
    assert_eq!(
        re.sent.lock().unwrap()[0]["headers"],
        json!([["x-line-access", "TOKEN2"]])
    );

    let held = open()
        .try_lease(REFRESH_LEASE, Duration::from_secs(60))
        .unwrap()
        .unwrap();
    let busy = b.renew_token(Duration::ZERO).unwrap_err();
    assert_eq!(
        busy.to_string(),
        "refresh: code=None another process is refreshing the token"
    );
    drop(held);

    let other = open();
    let mut relogin = other.tokens().unwrap().unwrap();
    relogin.auth_token = Some("NEWLOGIN".into());
    relogin.login_at = Some(2.0);
    other.save_tokens(&relogin).unwrap();
    assert!(!a.adopt_saved_token().unwrap());
    assert_eq!(a.saved_state().unwrap(), SavedState::Other);
    let err = a.renew_token(Duration::ZERO).unwrap_err();
    assert!(err.to_string().contains("another process"));
    a.maybe_force_logout(&NativeError::new("x", Some(8), ""));
    assert_eq!(
        other.tokens().unwrap().unwrap().auth_token.as_deref(),
        Some("NEWLOGIN")
    );
    other.clear_tokens().unwrap();
    assert_eq!(a.saved_state().unwrap(), SavedState::Other);

    other
        .save_tokens(&tokens(None, Some(v3(json!({}))), None))
        .unwrap();
    let c = session(open(), Arc::new(Replay::default()));
    c.maybe_force_logout(&NativeError::new("x", Some(8), ""));
    assert!(other.tokens().unwrap().is_none());
}

#[test]
fn expired_lease_of_dead_holder_is_taken_over() {
    let h = Harness::new(&json!([]));
    h.save_login(v3(json!({})));
    let dead = h
        .store
        .try_lease(REFRESH_LEASE, Duration::from_millis(50))
        .unwrap()
        .unwrap();
    std::mem::forget(dead);
    h.replay.push(ok_refresh());
    let s = h.session(h.store.tokens().unwrap().unwrap());
    let started = std::time::Instant::now();
    s.renew_token(Duration::from_secs(5)).unwrap();
    assert!(started.elapsed() < Duration::from_secs(2));
    assert_eq!(s.access_token(), "TOKEN2");
    assert!(!h.store.lease_held(REFRESH_LEASE).unwrap());
}

#[test]
fn seq_counters() {
    let h = Harness::new(&json!([]));
    let s = h.plain();
    assert_eq!(s.next_local_message_id().unwrap(), 1);
    assert_eq!(s.next_local_message_id().unwrap(), 2);
    assert_eq!(s.req_seq().unwrap(), 1001);
    assert_eq!(s.req_seq().unwrap(), 1002);
}

struct Keys(bool);

impl E2ee for Keys {
    fn own_key_usable(&self) -> bool {
        self.0
    }
}

#[test]
fn e2ee_switch() {
    let h = Harness::new(&json!([]));
    let s = h.plain();
    s.config().set_enable_e2ee(true).unwrap();
    s.config().set_e2ee_enable(true).unwrap();
    assert!(!s.e2ee_send_enabled().unwrap());
    s.set_e2ee(Some(Arc::new(Keys(false))));
    assert!(!s.e2ee_send_enabled().unwrap());
    s.set_e2ee(Some(Arc::new(Keys(true))));
    assert!(s.e2ee_send_enabled().unwrap());
    s.config().set_enable_e2ee(false).unwrap();
    assert!(!s.e2ee_send_enabled().unwrap());
}
