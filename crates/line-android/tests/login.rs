use std::collections::VecDeque;
use std::io;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_android::config::{AndroidConfig, AndroidTabletDevice};
use line_android::login::{
    logout, qr_png, qr_url, CurveKey, Error, LoginEvents, LoginResult, LoginStatus, QrLogin,
};
use line_android::session::{Params, RefreshRequired, Rpc};
use line_android::transport::{self, unwrap_result, NativeError, Transport};
use line_core::qr::{EcLevel, QrCode};
use line_core::thrift::{compact, ThriftValue};
use line_store::{KeyPair, Store, Tokens};
use serde_json::{json, Map, Value};

fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    let text = std::fs::read_to_string(path)
        .unwrap()
        .replace(" (eg5.z0)", "");
    serde_json::from_str(&text).unwrap()
}

struct Fake {
    config: AndroidConfig,
    script: Mutex<VecDeque<Value>>,
    requests: Mutex<Vec<Value>>,
}

impl Fake {
    fn new(script: &Value) -> Self {
        Self {
            config: AndroidConfig::default(),
            script: Mutex::new(script.as_array().unwrap().iter().cloned().collect()),
            requests: Mutex::new(Vec::new()),
        }
    }
}

impl Rpc for Fake {
    fn config(&self) -> &AndroidConfig {
        &self.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        let body = compact::write_request(method, params, AndroidTabletDevice::THRIFT_SEQID);
        self.requests.lock().unwrap().push(json!({
            "path": path,
            "body": hex::encode(body),
            "headers": headers.iter().map(|(k, v)| json!([k, v])).collect::<Vec<_>>(),
            "timeout": Transport::read_timeout(path, timeout).as_secs_f64(),
        }));
        let step = self
            .script
            .lock()
            .unwrap()
            .pop_front()
            .expect("scripted response");
        if step["timeout"] == true {
            return Err(io::Error::new(io::ErrorKind::TimedOut, "timed out").into());
        }
        let content = hex::decode(step["content"].as_str().unwrap_or("")).unwrap();
        let status = step["status"].as_i64().unwrap_or(200);
        if status != 200 {
            let text: String = String::from_utf8_lossy(&content)
                .chars()
                .take(200)
                .collect();
            return Err(NativeError::http(method, text, status).into());
        }
        if content.is_empty() {
            return Ok(None);
        }
        Ok(unwrap_result(
            method,
            compact::read_response(&content).unwrap(),
        )?)
    }

    fn call_raw(
        &self,
        _: &str,
        _: &[u8],
        _: &str,
        _: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        unreachable!()
    }

    fn on_refresh_required(&self, _: RefreshRequired) {}
}

#[derive(Default)]
struct Recorder(Vec<Value>);

impl LoginEvents for Recorder {
    fn status(&mut self, message: &str) {
        self.0.push(json!(["status", message]));
    }

    fn qr(&mut self, url: &str) {
        self.0.push(json!(["qr", url]));
    }

    fn pin(&mut self, pin: &str) {
        self.0.push(json!(["pin", pin]));
    }
}

fn store() -> (tempfile::TempDir, Store) {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    (dir, store)
}

fn opt(v: &Value) -> Option<String> {
    v.as_str().map(String::from)
}

fn save_python_tokens(store: &Store, saved: &Value) {
    if saved.is_null() {
        return;
    }
    store
        .save_tokens(&Tokens {
            mid: opt(&saved["mid"]),
            auth_token: opt(&saved["auth_token"]),
            refresh_token: opt(&saved["refresh_token"]),
            token_v3: saved["token_v3"].as_object().cloned().unwrap_or_default(),
            ..Tokens::default()
        })
        .unwrap();
}

fn check_tokens(store: &Store, expected: &Value, name: &str) {
    let tokens = store.tokens().unwrap();
    if expected.is_null() {
        assert_eq!(tokens, None, "{name}");
        return;
    }
    let t = tokens.unwrap_or_default();
    assert_eq!(t.auth_token, opt(&expected["auth_token"]), "{name}");
    assert_eq!(t.refresh_token, opt(&expected["refresh_token"]), "{name}");
    assert_eq!(t.mid, opt(&expected["mid"]), "{name}");
    assert_eq!(t.device_type, opt(&expected["device_type"]), "{name}");
    assert_eq!(t.app, opt(&expected["app"]), "{name}");
    assert_eq!(
        Value::Object(t.token_v3),
        expected.get("token_v3").cloned().unwrap_or(json!({})),
        "{name}"
    );
}

fn key_json(k: &KeyPair) -> Value {
    json!({
        "keyId": k.key_id,
        "version": k.version,
        "publicKey": STANDARD.encode(&k.public_key),
        "privateKey": STANDARD.encode(&k.private_key),
        "createdTime": k.created_time,
    })
}

fn check_keys(store: &Store, mid: &str, expected: &Value, name: &str) {
    let got: Vec<Value> = store
        .e2ee_keys(mid)
        .all()
        .unwrap()
        .iter()
        .map(key_json)
        .collect();
    let mut want: Vec<Value> = expected
        .get(mid)
        .and_then(Value::as_object)
        .map(|m| m.values().cloned().collect())
        .unwrap_or_default();
    want.sort_by_key(|k| k["keyId"].as_i64());
    assert_eq!(got, want, "{name}");
}

fn result_json(outcome: &Result<LoginResult, Error>) -> Value {
    match outcome {
        Ok(r) => json!({
            "mid": r.mid,
            "access_token": r.access_token,
            "refresh_token": r.refresh_token,
            "token_v3": r.token_v3,
            "certificate": r.certificate,
            "e2ee_key_ids": r.e2ee_key_ids,
            "e2ee_error": r.e2ee_error,
            "post_login": r.post_login,
        }),
        Err(e) => json!({"error": e.to_string()}),
    }
}

#[test]
fn login_conversations_match_python() {
    let fx = fixture("login.json");
    let private: [u8; 32] = STANDARD
        .decode(fx["curve_private"].as_str().unwrap())
        .unwrap()
        .try_into()
        .unwrap();
    let me = fx["me"].as_str().unwrap();
    for case in fx["login"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let (_dir, store) = store();
        save_python_tokens(&store, &case["saved"]);
        if let Some(cert) = case["certificate_before"].as_str() {
            store.device().set_certificate(Some(cert)).unwrap();
        }
        let fake = Fake::new(&case["script"]);
        let mut events = Recorder::default();
        let summary = case["post_login"].clone();
        let outcome = QrLogin::with_curve(&fake, &store, CurveKey::from_private(private))
            .run(&mut events, |_| summary);

        assert_eq!(
            Value::Array(std::mem::take(&mut *fake.requests.lock().unwrap())),
            case["requests"],
            "{name} requests"
        );
        assert!(fake.script.lock().unwrap().is_empty(), "{name} script left");
        assert_eq!(Value::Array(events.0), case["events"], "{name} events");
        assert_eq!(result_json(&outcome), case["result"], "{name} result");
        check_tokens(&store, &case["tokens"], name);
        check_keys(&store, me, &case["e2ee_keys"], name);
        assert_eq!(
            store.device().certificate().unwrap().is_some(),
            case["certificate"].as_bool().unwrap(),
            "{name} certificate"
        );
    }
}

#[test]
fn logout_matches_python() {
    let fx = fixture("login.json");
    let me = fx["me"].as_str().unwrap();
    for case in fx["logout"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let (_dir, store) = store();
        save_python_tokens(&store, &case["saved"]);
        let mid = case["saved"]["mid"].as_str().unwrap_or(me);
        if case["keys"] == true {
            let key = KeyPair {
                key_id: 1001,
                version: 1,
                public_key: vec![0; 32],
                private_key: vec![0; 32],
                created_time: 0,
            };
            store.e2ee_keys(mid).save(&[key]).unwrap();
        }
        if case["local"] == true {
            store
                .local(mid)
                .put("contacts", "u1", Some(&json!({"mid": "u1"})))
                .unwrap();
        }
        if case["db"] == true {
            let peer = format!("u{}", "b".repeat(32));
            let message = json!({"id": "1", "from": peer, "to": mid, "createdTime": 1, "contentType": 0, "text": "hi"});
            store
                .messages(mid)
                .add_message(&peer, &message, false, true)
                .unwrap();
        }
        if case["certificate_before"] == true {
            store.device().set_certificate(Some("CERT")).unwrap();
        }
        let fake = Fake::new(&case["script"]);
        let forget = case["forget_certificate"].as_bool().unwrap();
        let result = logout(&fake, &store, None, forget).unwrap();

        assert_eq!(
            Value::Array(std::mem::take(&mut *fake.requests.lock().unwrap())),
            case["requests"],
            "{name} requests"
        );
        assert!(fake.script.lock().unwrap().is_empty(), "{name} script left");
        assert_eq!(
            serde_json::to_value(&result).unwrap(),
            case["result"],
            "{name} result"
        );
        check_tokens(&store, &case["tokens"], name);
        check_keys(&store, mid, &case["e2ee_keys"], name);
        assert_eq!(
            store.device().certificate().unwrap().is_some(),
            case["certificate"].as_bool().unwrap(),
            "{name} certificate"
        );
    }
}

#[test]
fn logout_uses_the_current_login() {
    let (_dir, store) = store();
    let current = Tokens {
        mid: Some("u1".into()),
        auth_token: Some("LIVE".into()),
        ..Tokens::default()
    };
    let ok = fixture("login.json")["logout"][0]["script"].clone();
    let fake = Fake::new(&ok);
    let result = logout(&fake, &store, Some(&current), false).unwrap();
    assert!(result.logged_out_on_server);
    assert_eq!(
        fake.requests.lock().unwrap()[0]["headers"],
        json!([["x-line-access", "LIVE"]])
    );
}

#[test]
fn qr_url_matches_python() {
    for case in fixture("qr.json")["qr_url"].as_array().unwrap() {
        let url = qr_url(
            case["callback"].as_str().unwrap(),
            case["secret"].as_str().unwrap(),
        );
        assert_eq!(url, case["url"].as_str().unwrap());
    }
}

fn login_result(mid: &str, keys: Vec<i64>) -> LoginResult {
    LoginResult {
        mid: mid.into(),
        access_token: String::new(),
        refresh_token: None,
        token_v3: Map::new(),
        certificate: None,
        e2ee_key_ids: keys,
        e2ee_error: None,
        post_login: None,
    }
}

#[test]
fn status_follows_login_session() {
    let fx = fixture("login.json");
    let shared = Arc::new(Mutex::new(LoginStatus::default()));
    let mut events = shared.clone();
    for step in fx["status"]["steps"].as_array().unwrap() {
        let arg = step["arg"].as_str().unwrap_or_default();
        match step["action"].as_str().unwrap() {
            "status" => events.status(arg),
            "qr" => events.qr(arg),
            "pin" => events.pin(arg),
            "done" => shared
                .lock()
                .unwrap()
                .finish(&Ok(login_result(fx["me"].as_str().unwrap(), vec![1, 2]))),
            "failed" => {
                let mut failed = LoginStatus::default();
                failed.finish(&Err(Error::Timeout(arg.into())));
                assert_eq!(failed.status(None), step["status"]);
                assert!(!failed.active());
                continue;
            }
            _ => {}
        }
        let st = shared.lock().unwrap();
        assert_eq!(st.status(None), step["status"], "{step}");
        assert_eq!(st.active(), step["active"].as_bool().unwrap());
        assert_eq!(st.qr_text("dark"), opt(&step["qr_text"]), "{step}");
        assert_eq!(st.qr_png_b64.is_some(), step["png"].as_bool().unwrap());
    }
}

#[test]
fn png_draws_the_qr_code() {
    let fx = fixture("login.json");
    let url = fx["status"]["png"]["url"].as_str().unwrap();
    let side = fx["status"]["png"]["side"].as_u64().unwrap() as u32;
    let img = image::load_from_memory(&qr_png(url).unwrap())
        .unwrap()
        .to_luma8();
    assert_eq!(img.dimensions(), (side, side));
    let qr = QrCode::encode(url.as_bytes(), EcLevel::M).unwrap();
    for (x, y, p) in img.enumerate_pixels() {
        let (col, row) = ((x / 8) as i64 - 2, (y / 8) as i64 - 2);
        let n = qr.size() as i64;
        let dark =
            (0..n).contains(&col) && (0..n).contains(&row) && qr.dark(row as usize, col as usize);
        assert_eq!(p.0[0], if dark { 0 } else { 255 });
    }
}

mod common;

const RSA_N: &str = "aa352bc64ad2171e5897733a723e8cb28c31b878dd91fda9365bcc510ddc3b13d8fa92af992d232110520194bcabe240769c9b60359f81615649251c2671b211f0d91b63f69b2aedf9d631b06d80ae72a4905a3d5ae3b8d22633e7e9b477ac5a4a9116346559e89d0e1345c8065501ab137418f379f7500d5c93ae98d308ff3f";
const RSA_D: &str = "a69902aec53f5bf78cf93885059ba9b57db990f964ce67bd7f825cbb1d58e9ce647be6a5cfc539743c783829f07e41279db16df7bea4d04b88dc71615b53bfd96b9dad0e423aebcd634554ca4d9d22eeb6d6b4fdc2cd594fd3863d6d474d674ddb26f4840bfcf657ef328f8f5ce6c08cf061c15826c1ae7732eed9dac7a4e8b9";
const EMAIL: &str = "someone@example.com";
const PASSWORD: &str = "Hunter2!pass";

fn binary_reply(method: &str, value: ThriftValue) -> common::Reply {
    let mut buf = 0x8001_0002u32.to_be_bytes().to_vec();
    buf.extend_from_slice(&(method.len() as i32).to_be_bytes());
    buf.extend_from_slice(method.as_bytes());
    buf.extend_from_slice(&1i32.to_be_bytes());
    line_core::thrift::binary::write_fields(&mut buf, &[(0, value)]);
    buf.push(0);
    common::Reply::Thrift(buf)
}

fn login_args(body: &[u8]) -> Vec<(i16, ThriftValue)> {
    let mut reader = compact::CompactReader::new(body);
    reader.read_message_begin().unwrap();
    match reader.read_struct().unwrap().remove(0).1 {
        ThriftValue::Struct(f) => f,
        other => panic!("{other:?}"),
    }
}

fn field(fields: &[(i16, ThriftValue)], id: i16) -> Option<ThriftValue> {
    fields
        .iter()
        .find(|(f, _)| *f == id)
        .map(|(_, v)| v.clone())
}

fn bin(v: &str) -> ThriftValue {
    ThriftValue::Binary(v.as_bytes().to_vec())
}

fn key_chain(server: &[u8; 32], curve_public: &[u8]) -> (Vec<u8>, [u8; 32], KeyPair) {
    use line_android::e2ee::crypto::{cbc_encrypt, public_of, shared_secret};
    let private = [0x21u8; 32];
    let key = KeyPair {
        key_id: 77,
        version: 1,
        public_key: public_of(&private).unwrap().to_vec(),
        private_key: private.to_vec(),
        created_time: 1_700_000_000_000,
    };
    let entry = ThriftValue::Struct(vec![
        (1, ThriftValue::I32(1)),
        (2, ThriftValue::I32(77)),
        (4, ThriftValue::Binary(key.public_key.clone())),
        (5, ThriftValue::Binary(key.private_key.clone())),
        (6, ThriftValue::I64(key.created_time)),
    ]);
    let mut w = compact::CompactWriter::new();
    w.write_struct_begin();
    w.write_field_begin(line_core::thrift::CompactType::List, 1);
    w.write_value(&ThriftValue::List(
        line_core::thrift::CompactType::Struct,
        vec![entry],
    ));
    w.write_field_stop();
    w.write_struct_end();
    let shared = shared_secret(server, curve_public).unwrap();
    let (k, iv) = line_android::login::channel_key_iv(&shared);
    (cbc_encrypt(&k, &iv, w.as_bytes()), k, key)
}

#[test]
fn email_login_follows_linejs() {
    use aes::cipher::{BlockEncrypt, KeyInit};
    use line_android::login::{key_chain_hash, EmailLogin};
    use line_core::rsa::modpow;

    let curve_private = [0x42u8; 32];
    let curve_public = line_android::e2ee::crypto::public_of(&curve_private).unwrap();
    let server_private = [0x09u8; 32];
    let server_public = line_android::e2ee::crypto::public_of(&server_private).unwrap();
    let (chain, channel_key, key) = key_chain(&server_private, &curve_public);
    let mid = "u0123456789abcdef0123456789abcdef";
    let rsa = ThriftValue::Struct(vec![
        (1, ThriftValue::String("kn-1".into())),
        (2, ThriftValue::String(RSA_N.into())),
        (3, ThriftValue::String("010001".into())),
        (4, ThriftValue::String("session-key".into())),
    ]);
    let token = ThriftValue::Struct(vec![
        (1, ThriftValue::String("ACCESS".into())),
        (2, ThriftValue::String("REFRESH".into())),
        (3, ThriftValue::I64(3600)),
        (6, ThriftValue::I64(1_766_000_000)),
    ]);
    let account = common::Account::new(vec![
        binary_reply("getRSAKeyInfo", rsa),
        common::Reply::success(ThriftValue::Struct(vec![(
            3,
            ThriftValue::String("VERIFIER-1".into()),
        )])),
        common::Reply::json(json!({"code": 0, "result": {"metadata": {
            "encryptedKeyChain": STANDARD.encode(&chain), "keyId": 77,
            "publicKey": STANDARD.encode(server_public), "e2eeVersion": 1,
        }}})),
        common::Reply::success(ThriftValue::String("VERIFIER-2".into())),
        common::Reply::success(ThriftValue::Struct(vec![
            (2, ThriftValue::String("CERT-1".into())),
            (9, token),
            (10, ThriftValue::String(mid.into())),
        ])),
    ]);
    let mut events = Recorder::default();
    let result = EmailLogin::with_curve(
        &*account.rpc,
        &account.store,
        CurveKey::from_private(curve_private),
    )
    .run(
        EMAIL,
        PASSWORD,
        &mut events,
        |r| json!({"result": "Success", "mid": r.mid}),
    )
    .unwrap();

    let sent = account.rpc.sent();
    assert_eq!(sent.len(), 5);
    assert_eq!(sent[0].target, "/api/v3/TalkService.do");
    assert_eq!(
        sent[0].body,
        line_core::thrift::binary::write_request(
            "getRSAKeyInfo",
            &[(1, ThriftValue::Struct(vec![(2, ThriftValue::I32(0))]))],
            1
        )
    );

    let first = login_args(&sent[1].body);
    assert_eq!(
        (sent[1].target.as_str(), sent[1].method.as_str()),
        ("/api/v4p/rs", "loginV2")
    );
    let ids: Vec<i16> = first.iter().map(|(f, _)| *f).collect();
    assert_eq!(ids, [1, 2, 3, 4, 5, 6, 7, 10, 11, 12]);
    assert_eq!(field(&first, 1), Some(ThriftValue::I32(2)));
    assert_eq!(field(&first, 2), Some(ThriftValue::I32(1)));
    assert_eq!(field(&first, 3), Some(bin("kn-1")));
    assert_eq!(field(&first, 5), Some(ThriftValue::Bool(false)));
    assert_eq!(field(&first, 6), Some(bin("")));
    assert_eq!(field(&first, 7), Some(bin("ANDROIDSECONDARY")));
    assert_eq!(field(&first, 11), Some(ThriftValue::I32(1)));
    assert_eq!(field(&first, 12), Some(bin("System Product Name")));
    let Some(ThriftValue::Binary(credentials)) = field(&first, 4) else {
        panic!("no credentials");
    };
    let block = modpow(
        &hex::decode(&credentials).unwrap(),
        &hex::decode(RSA_D).unwrap(),
        &hex::decode(RSA_N).unwrap(),
    );
    let start = block[2..].iter().position(|&b| b == 0).unwrap() + 3;
    let mut message = vec![11u8];
    message.extend_from_slice(b"session-key");
    message.push(EMAIL.len() as u8);
    message.extend_from_slice(EMAIL.as_bytes());
    message.push(PASSWORD.len() as u8);
    message.extend_from_slice(PASSWORD.as_bytes());
    assert_eq!(block[start..], message[..]);
    let pin_key = line_android::e2ee::crypto::sha(&[b"114514"]);
    let cipher = aes::Aes256::new(&pin_key.into());
    let mut expected = Vec::new();
    for half in curve_public.chunks(16) {
        let mut b = aes::Block::clone_from_slice(half);
        cipher.encrypt_block(&mut b);
        expected.extend_from_slice(&b);
    }
    assert_eq!(field(&first, 10), Some(ThriftValue::Binary(expected)));

    assert_eq!(sent[2].kind, "get");
    assert_eq!(sent[2].target, "https://legy.line-apps.com/LF1");
    assert_eq!(
        sent[2].header_names(),
        [
            "accept",
            "user-agent",
            "x-line-application",
            "x-line-access",
            "x-lal",
            "x-lpv",
            "x-lhm",
            "accept-encoding"
        ]
    );
    assert_eq!(sent[2].header("x-line-access"), Some("VERIFIER-1"));

    let mut reader = compact::CompactReader::new(&sent[3].body);
    let (name, _, _) = reader.read_message_begin().unwrap();
    assert_eq!(name, "confirmE2EELogin");
    let confirm = reader.read_struct().unwrap();
    assert_eq!(field(&confirm, 1), Some(bin("VERIFIER-1")));
    assert_eq!(
        field(&confirm, 2),
        Some(ThriftValue::Binary(
            key_chain_hash(&channel_key, &chain).to_vec()
        ))
    );

    let second = login_args(&sent[4].body);
    assert_eq!(field(&second, 1), Some(ThriftValue::I32(1)));
    assert_eq!(field(&second, 9), Some(bin("VERIFIER-2")));
    assert_eq!(field(&second, 4), Some(ThriftValue::Binary(credentials)));

    assert!(events.0.contains(&json!(["pin", "114514"])));
    assert_eq!(result.mid, mid);
    assert_eq!(result.access_token, "ACCESS");
    assert_eq!(result.e2ee_key_ids, [77]);
    assert_eq!(result.certificate.as_deref(), Some("CERT-1"));
    assert_eq!(
        account.store.device().certificate().unwrap().as_deref(),
        Some("CERT-1")
    );
    let tokens = account.store.tokens().unwrap().unwrap();
    assert_eq!(tokens.auth_token.as_deref(), Some("ACCESS"));
    assert_eq!(tokens.mid.as_deref(), Some(mid));
    assert_eq!(
        key_json(&account.store.e2ee_keys(mid).all().unwrap()[0]),
        key_json(&key)
    );

    let leaked = |data: &[u8]| {
        data.windows(PASSWORD.len())
            .any(|w| w == PASSWORD.as_bytes())
    };
    assert!(sent.iter().all(|s| !leaked(&s.body)));
    assert!(!events.0.iter().any(|e| e.to_string().contains(PASSWORD)));
}

#[test]
fn email_login_checks_credentials_first() {
    use line_android::login::{valid_email, valid_password, EmailLogin};
    assert!(valid_email("a.b+c@mail.example.co"));
    assert!(!valid_email("no-at-sign"));
    assert!(!valid_email("a@b..c"));
    assert!(valid_password("Abcdef1!"));
    assert!(!valid_password("short1!"));
    assert!(!valid_password("has space 123"));
    let account = common::Account::new(Vec::new());
    let err = EmailLogin::new(&*account.rpc, &account.store)
        .run("bad", PASSWORD, &mut Recorder::default(), |_| json!({}))
        .unwrap_err();
    assert!(err.to_string().contains("invalid email"));
    assert!(account.rpc.sent().is_empty());
}
