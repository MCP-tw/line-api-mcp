use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD, Engine};
use line_android::e2ee::crypto::public_of;
use line_android::e2ee::{E2ee, GroupSharedKey, KeyServer, Negotiation, PublicKey};
use line_android::push::codec::{self, XkValue};
use line_android::push::{
    failed_copy_created_ms, store_universal_events, validate_lifetime_key_backup, Account,
    ContactRetry, Decision, Job, Processor, Talk, INFLIGHT_SENDS,
};
use line_android::structs::convert_struct;
use line_android::transport::{self, unwrap_result};
use line_core::error::{LineError, Result as LineResult};
use line_core::thrift::{compact, ThriftValue};
use line_store::{KeyPair, MediaFlow, Store};
use serde::de::DeserializeOwned;
use serde_json::{json, Map, Value};

const FAR: i64 = 4102444800000;
const SECTIONS: [&str; 8] = [
    "contacts",
    "unregistered",
    "groups",
    "rooms",
    "messageRequestBox",
    "readRanges",
    "lifetimeE2eeKeyStore",
    "subscription",
];
const FLOW_CHATS: [&str; 3] = [
    "uaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "c11111111111111111111111111111111",
    "r22222222222222222222222222222222",
];

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/android_push_ops.json")).unwrap()
}

#[derive(Default)]
struct Fake {
    log: Mutex<VecDeque<Value>>,
}

impl Fake {
    fn next(&self, kind: &str, method: &str) -> Value {
        let entry = self
            .log
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| panic!("unexpected {kind} {method}"));
        assert_eq!(entry["kind"], kind, "{entry}");
        if kind != "e2ee_error" {
            assert_eq!(entry["method"], method, "{entry}");
        }
        entry
    }

    fn key<T: DeserializeOwned>(&self, method: &str) -> LineResult<T> {
        let answer = self.next("key", method)["answer"].clone();
        match answer.get("err") {
            Some(code) => Err(LineError::with_code(format!("code={code}"), code.clone())),
            None => Ok(serde_json::from_value(answer["ok"].clone()).unwrap()),
        }
    }
}

impl KeyServer for Fake {
    fn negotiate_e2ee_public_key(&self, _: &str) -> LineResult<Negotiation> {
        self.key("negotiateE2EEPublicKey")
    }

    fn get_e2ee_public_key(&self, _: &str, _: i32, _: i32) -> LineResult<PublicKey> {
        self.key("getE2EEPublicKey")
    }

    fn get_last_e2ee_public_keys(&self, _: &str) -> LineResult<Vec<(String, PublicKey)>> {
        let keys: Map<String, Value> = self.key("getLastE2EEPublicKeys")?;
        Ok(keys
            .into_iter()
            .map(|(m, v)| (m, serde_json::from_value(v).unwrap()))
            .collect())
    }

    fn get_last_e2ee_group_shared_key(
        &self,
        _: i32,
        _: &str,
    ) -> LineResult<Option<GroupSharedKey>> {
        self.key("getLastE2EEGroupSharedKey")
    }

    fn get_e2ee_group_shared_key(&self, _: i32, _: &str, _: i32) -> LineResult<GroupSharedKey> {
        self.key("getE2EEGroupSharedKey")
    }

    fn register_e2ee_group_key(
        &self,
        _: i32,
        _: &str,
        _: &[String],
        _: &[i32],
        _: &[Vec<u8>],
    ) -> LineResult<GroupSharedKey> {
        self.key("registerE2EEGroupKey")
    }
}

impl Talk for Fake {
    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
    ) -> transport::Result<Option<ThriftValue>> {
        let entry = self.next("call", method);
        assert_eq!(entry["path"], path, "{method}");
        assert_eq!(
            hex::encode(compact::write_request(method, params, 1)),
            entry["request"],
            "{method}"
        );
        let reply = hex::decode(entry["reply"].as_str().unwrap()).unwrap();
        if reply.is_empty() {
            return Ok(None);
        }
        Ok(unwrap_result(
            method,
            compact::read_response(&reply).expect(method),
        )?)
    }

    fn handle_e2ee_error(&self, code: i64, to: &str) -> Option<bool> {
        let entry = self.next("e2ee_error", "");
        assert_eq!(entry["code"], code);
        assert_eq!(entry["to"], to);
        entry["result"].as_bool()
    }
}

fn decode_op(hex_op: &Value) -> Value {
    let (_, _, fields) =
        codec::decode_message(&hex::decode(hex_op.as_str().unwrap()).unwrap()).unwrap();
    convert_struct(&ThriftValue::from(&fields[&0]), "Operation")
}

fn norm_msg(mut msg: Value, failed_ms: i64) -> Value {
    if msg["createdTime"] == failed_ms {
        msg["createdTime"] = json!("<failed>");
    }
    msg
}

fn event_json(ev: &line_android::push::Event, failed_ms: i64) -> Value {
    let mut ev = ev.to_json();
    if ev.get("message").is_some_and(Value::is_object) {
        ev["message"] = norm_msg(ev["message"].take(), failed_ms);
    }
    ev
}

fn decision_json(d: Option<Decision>) -> Value {
    match d {
        None => Value::Null,
        Some(Decision::Resend { force, code }) => json!({"resend": force, "code": code}),
        Some(Decision::Failed { code }) => json!({"failed": code}),
    }
}

struct Run {
    _dir: tempfile::TempDir,
    store: Store,
    fake: Arc<Fake>,
    account: Account<Fake>,
    processor: Processor<Fake>,
    e2ee: Option<Arc<Mutex<E2ee>>>,
    sleeps: Arc<Mutex<Vec<f64>>>,
    spawned: Arc<Mutex<Vec<Job>>>,
}

fn setup(fx: &Value, sc: &Value) -> Run {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    let mid = sc["mid"].as_str().unwrap();
    let fake = Arc::new(Fake::default());
    let account = Account::new(store.clone(), mid, fake.clone());
    let e2ee = sc["e2ee"].as_bool().unwrap().then(|| {
        let a = &fx["accounts"][mid];
        let private = STANDARD.decode(a["private"].as_str().unwrap()).unwrap();
        store
            .e2ee_keys(mid)
            .save(&[KeyPair {
                key_id: a["keyId"].as_i64().unwrap(),
                version: 1,
                public_key: public_of(&private).unwrap().to_vec(),
                private_key: private,
                created_time: 0,
            }])
            .unwrap();
        Arc::new(Mutex::new(E2ee::load(store.clone(), mid).unwrap()))
    });
    let sleeps = Arc::new(Mutex::new(Vec::new()));
    let spawned: Arc<Mutex<Vec<Job>>> = Arc::default();
    let retry = {
        let spawned = spawned.clone();
        ContactRetry::new(account.clone())
            .with_sleep(|_| {})
            .with_spawn(move |job| spawned.lock().unwrap().push(job))
    };
    let processor = {
        let sleeps = sleeps.clone();
        Processor::new(account.clone(), e2ee.clone())
            .with_sleep(move |d: Duration| sleeps.lock().unwrap().push(d.as_secs_f64()))
            .with_background(|job| job())
            .with_contact_retry(retry)
    };
    Run {
        _dir: dir,
        store,
        fake,
        account,
        processor,
        e2ee,
        sleeps,
        spawned,
    }
}

fn run_step(run: &mut Run, step: &Value, failed_ms: i64) -> Value {
    let mid = run.account.mid.clone();
    let messages = run.store.messages(&mid);
    let s = |k: &str| step[k].as_str().unwrap();
    let ok = |r: line_android::push::Result<Value>| r.unwrap_or_else(|_| json!({"error": true}));
    match s("op") {
        "apply" => {
            let ops: Vec<Value> = step["ops"]
                .as_array()
                .unwrap()
                .iter()
                .map(decode_op)
                .collect();
            ok(run.processor.apply(&ops).map(|evs| json!({"events": evs.iter().map(|e| event_json(e, failed_ms)).collect::<Vec<_>>()})))
        }
        "handle" => ok(run
            .processor
            .handle(&decode_op(&step["operation"]))
            .map(|ev| json!({"event": ev.map(|e| event_json(&e, failed_ms))}))),
        "add_message" => {
            let update_last = step
                .get("update_last")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            messages
                .add_message(
                    s("chat"),
                    &step["message"],
                    step["count_unread"].as_bool().unwrap(),
                    update_last,
                )
                .unwrap();
            Value::Null
        }
        "clear_unread" => {
            messages
                .clear_unread(s("chat"), step["read_up"].as_str())
                .unwrap();
            Value::Null
        }
        "unsend" => {
            messages.unsend_message(s("id"), s("kind")).unwrap();
            Value::Null
        }
        "ensure_chat" => {
            messages.ensure_chat(s("chat")).unwrap();
            Value::Null
        }
        "local_put" => {
            let value = Some(&step["value"]).filter(|v| !v.is_null());
            run.store
                .local(&mid)
                .put(s("section"), s("key"), value)
                .unwrap();
            Value::Null
        }
        "config" => {
            run.store
                .config(&mid)
                .unwrap()
                .set_value(s("key"), s("value"))
                .unwrap();
            Value::Null
        }
        "save_flow" => {
            let flow = MediaFlow {
                image: 1,
                video: 1,
                audio: 1,
                file: 1,
                expires_at: FAR,
            };
            run.store
                .config(&mid)
                .unwrap()
                .save_media_flow(s("chat"), &flow)
                .unwrap();
            Value::Null
        }
        "register" => {
            INFLIGHT_SENDS.register(&mid, step["seq"].as_i64().unwrap(), s("to"));
            Value::Null
        }
        "claim" => {
            let entry = INFLIGHT_SENDS
                .get(&mid, step["seq"].as_i64().unwrap())
                .unwrap();
            json!({"claimed": entry.claim()})
        }
        "decide" => {
            let entry = INFLIGHT_SENDS
                .get(&mid, step["seq"].as_i64().unwrap())
                .unwrap();
            entry.decide(
                step["decision"]
                    .as_i64()
                    .map(|code| Decision::Failed { code }),
            );
            Value::Null
        }
        "respond" => {
            let seq = step["seq"].as_i64().unwrap();
            let entry = INFLIGHT_SENDS.get(&mid, seq).unwrap();
            json!({"decision": decision_json(INFLIGHT_SENDS.respond(&mid, seq, &entry, Duration::ZERO))})
        }
        "retry_worker" => {
            let sleeps = Arc::new(Mutex::new(Vec::new()));
            let recorded = sleeps.clone();
            ContactRetry::new(run.account.clone())
                .with_sleep(move |d| recorded.lock().unwrap().push(d.as_secs_f64()))
                .with_spawn(|job| job())
                .enqueue(s("mid"));
            json!({"sleeps": *sleeps.lock().unwrap()})
        }
        "run_spawned" => {
            let job = run.spawned.lock().unwrap().pop().unwrap();
            job();
            Value::Null
        }
        "uen" => {
            let reply = hex::decode(s("response")).unwrap();
            let fields = compact::read_response(&reply).unwrap();
            let response = fields.into_iter().find(|(id, _)| *id == 0).unwrap().1;
            store_universal_events(
                &messages,
                &response,
                step["now"].as_i64().unwrap(),
                &mut |a, _| a + 1,
            )
            .unwrap();
            Value::Null
        }
        "key_backup" => {
            let keys: Vec<i32> = serde_json::from_value(step["keys"].clone()).unwrap();
            let sleeps = Mutex::new(Vec::new());
            ok(validate_lifetime_key_backup(&run.account, &keys, |d| {
                sleeps.lock().unwrap().push(d.as_secs_f64())
            })
            .map(|r| json!({"result": r, "sleeps": *sleeps.lock().unwrap()})))
        }
        other => panic!("{other}"),
    }
}

fn state(run: &Run, sc: &Value, failed_ms: i64) -> Value {
    let mid = run.account.mid.as_str();
    let messages = run.store.messages(mid);
    let local = run.store.local(mid);
    let config = run.store.config(mid).unwrap();
    let mut chats = messages.chats().unwrap();
    chats.sort_by(|a, b| a.chat_id.cmp(&b.chat_id));
    let sync = messages.sync_state().unwrap();
    let negotiation = sc["state"]["negotiation"].as_object().map(|expected| {
        let e2ee = run.e2ee.as_ref().unwrap().lock().unwrap();
        expected
            .keys()
            .map(|chat| (chat.clone(), json!(e2ee.chat_state(chat).flatten())))
            .collect::<Map<String, Value>>()
    });
    json!({
        "chats": chats.iter().map(|c| json!({
            "chat_id": c.chat_id, "type": c.chat_type, "last_from_mid": c.last_from_mid,
            "last_message": c.last_message, "last_message_id": c.last_message_id,
            "last_created_time": c.last_created_time, "message_count": c.message_count,
            "read_message_count": c.read_message_count, "read_up": c.read_up, "is_archived": c.is_archived,
        })).collect::<Vec<_>>(),
        "messages": chats.iter().map(|c| (c.chat_id.clone(), json!(messages.messages(&c.chat_id, 1000, None).unwrap()
            .into_iter().map(|m| norm_msg(m, failed_ms)).collect::<Vec<_>>()))).collect::<Map<String, Value>>(),
        "sync": {"local_revision": sync.local_revision, "global_revision": sync.global_revision,
                 "individual_revision": sync.individual_revision},
        "uen": messages.uen_jobs().unwrap(),
        "local": SECTIONS.iter().map(|s| (s.to_string(), Value::Object(local.section(s).unwrap())))
            .collect::<Map<String, Value>>(),
        "profile": local.profile().unwrap(),
        "e2ee_enable": config.e2ee_enable().unwrap(),
        "flows": FLOW_CHATS.iter().map(|c| (c.to_string(), json!(config.media_flow(c, None).unwrap().is_some())))
            .collect::<Map<String, Value>>(),
        "negotiation": negotiation,
        "sleeps": *run.sleeps.lock().unwrap(),
        "spawned": run.spawned.lock().unwrap().len(),
    })
}

fn canon(v: &Value) -> Value {
    match v {
        Value::Object(map) => Value::Object(
            map.iter()
                .map(|(k, v)| {
                    let v = match (k.as_str(), v) {
                        ("sleeps", Value::Array(xs)) => {
                            xs.iter().map(|x| json!(x.as_f64().unwrap())).collect()
                        }
                        _ => canon(v),
                    };
                    (k.clone(), v)
                })
                .collect(),
        ),
        Value::Array(xs) => xs.iter().map(canon).collect(),
        other => other.clone(),
    }
}

fn normalize_read_ranges(state: &mut Value) {
    if let Some(Value::Object(rows)) = state.pointer_mut("/local/readRanges") {
        for row in rows.values_mut() {
            let synced = row
                .get("syncedAt")
                .is_some_and(|v| v.as_i64().unwrap_or(0) != 0);
            row["syncedAt"] = json!(synced);
        }
    }
}

#[test]
fn operations_match_python() {
    let fx = fixture();
    let failed_ms = failed_copy_created_ms();
    let tz_shift = fx["failed_copy_created_ms"].as_i64().unwrap() - failed_ms;
    assert!(
        tz_shift % 900_000 == 0 && tz_shift.abs() <= 26 * 3_600_000,
        "{tz_shift}"
    );
    for sc in fx["scenarios"].as_array().unwrap() {
        let name = sc["name"].as_str().unwrap();
        let mut run = setup(&fx, sc);
        for (i, step) in sc["steps"].as_array().unwrap().iter().enumerate() {
            *run.fake.log.lock().unwrap() =
                step["log"].as_array().unwrap().iter().cloned().collect();
            let got = run_step(&mut run, step, failed_ms);
            assert!(
                run.fake.log.lock().unwrap().is_empty(),
                "{name} step {i}: calls left over"
            );
            let expected = &step["result"];
            if expected.get("error").is_some() {
                assert_eq!(got.get("error"), Some(&json!(true)), "{name} step {i}");
            } else {
                assert_eq!(canon(&got), canon(expected), "{name} step {i}");
            }
        }
        let mut got = canon(&state(&run, sc, failed_ms));
        normalize_read_ranges(&mut got);
        let expected = &canon(&sc["state"]);
        for key in expected.as_object().unwrap().keys() {
            assert_eq!(got[key], expected[key], "{name} state {key}");
        }
    }
}

#[test]
fn xk_values_convert_to_thrift() {
    let value = XkValue::Struct([(1, XkValue::Str("a".into())), (2, XkValue::I64(5))].into());
    assert_eq!(
        ThriftValue::from(&value),
        ThriftValue::Struct(vec![
            (1, ThriftValue::String("a".into())),
            (2, ThriftValue::I64(5))
        ])
    );
}
