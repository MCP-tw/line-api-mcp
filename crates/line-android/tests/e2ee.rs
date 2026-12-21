use std::cell::RefCell;

use base64::{engine::general_purpose::STANDARD, Engine};
use line_android::e2ee::crypto::*;
use line_android::e2ee::message::{android_body, python_dumps};
use line_android::e2ee::{E2ee, E2eeError, GroupSharedKey, KeyServer, Negotiation, PublicKey};
use line_core::error::{LineError, Result as LineResult};
use line_store::{KeyPair, Store};
use serde::de::DeserializeOwned;
use serde_json::{json, Map, Value};

const ME: &str = "uaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/e2ee.json")).unwrap()
}

fn hex(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().unwrap()).unwrap()
}

fn b64(v: &Value) -> Vec<u8> {
    STANDARD.decode(v.as_str().unwrap()).unwrap()
}

struct Server {
    me: String,
    responses: RefCell<Map<String, Value>>,
    calls: RefCell<Vec<Value>>,
}

impl Server {
    fn new(me: &str, responses: &Value) -> Self {
        Self {
            me: me.into(),
            responses: RefCell::new(responses.as_object().cloned().unwrap_or_default()),
            calls: RefCell::new(Vec::new()),
        }
    }

    fn next(&self, name: &str) -> LineResult<Value> {
        let mut responses = self.responses.borrow_mut();
        let queue = responses
            .get_mut(name)
            .and_then(Value::as_array_mut)
            .expect(name);
        let first = queue.remove(0);
        match first.get("err") {
            Some(code) => Err(LineError::with_code(format!("code={code}"), code.clone())),
            None => Ok(first),
        }
    }

    fn answer<T: DeserializeOwned>(&self, name: &str, args: Value) -> LineResult<T> {
        let mut call = vec![json!(name)];
        call.extend(args.as_array().unwrap().iter().cloned());
        self.calls.borrow_mut().push(Value::Array(call));
        Ok(serde_json::from_value(self.next(name)?["ok"].clone()).unwrap())
    }
}

impl KeyServer for Server {
    fn negotiate_e2ee_public_key(&self, mid: &str) -> LineResult<Negotiation> {
        self.answer("negotiateE2EEPublicKey", json!([mid]))
    }

    fn get_e2ee_public_key(
        &self,
        mid: &str,
        key_version: i32,
        key_id: i32,
    ) -> LineResult<PublicKey> {
        self.answer("getE2EEPublicKey", json!([mid, key_version, key_id]))
    }

    fn get_last_e2ee_public_keys(&self, chat_mid: &str) -> LineResult<Vec<(String, PublicKey)>> {
        let keys: Map<String, Value> = self.answer("getLastE2EEPublicKeys", json!([chat_mid]))?;
        Ok(keys
            .into_iter()
            .map(|(m, v)| (m, serde_json::from_value(v).unwrap()))
            .collect())
    }

    fn get_last_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
    ) -> LineResult<Option<GroupSharedKey>> {
        self.answer("getLastE2EEGroupSharedKey", json!([key_version, chat_mid]))
    }

    fn get_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        group_key_id: i32,
    ) -> LineResult<GroupSharedKey> {
        self.answer(
            "getE2EEGroupSharedKey",
            json!([key_version, chat_mid, group_key_id]),
        )
    }

    fn register_e2ee_group_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        members: &[String],
        key_ids: &[i32],
        wrapped: &[Vec<u8>],
    ) -> LineResult<GroupSharedKey> {
        self.calls.borrow_mut().push(json!([
            "registerE2EEGroupKey",
            key_version,
            chat_mid,
            members,
            key_ids
        ]));
        let echo = self.next("registerE2EEGroupKey")?["echo"].clone();
        let i = members.iter().position(|m| *m == self.me).unwrap();
        let mut sk: GroupSharedKey = serde_json::from_value(echo).unwrap();
        sk.creator = self.me.clone();
        sk.receiver = self.me.clone();
        sk.receiver_key_id = key_ids[i];
        sk.encrypted_shared_key = wrapped[i].clone();
        Ok(sk)
    }
}

struct Account {
    _dir: tempfile::TempDir,
    store: Store,
}

fn account(fx: &Value) -> Account {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    for (mid, a) in fx["accounts"].as_object().unwrap() {
        let private = b64(&a["private"]);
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
    }
    Account { _dir: dir, store }
}

fn error_kind(e: &E2eeError) -> &'static str {
    match e {
        E2eeError::Unresolvable(_) => "UnresolvableKey",
        E2eeError::OwnKeyMissing(_) => "OwnKeyMissing",
        E2eeError::Talk(_) => "TalkError",
        E2eeError::Failed(_) | E2eeError::Store(_) => "E2EEError",
    }
}

fn chunk(v: &Value) -> Vec<u8> {
    match v {
        Value::String(_) => b64(v),
        _ => serde_json::from_value(v.clone()).unwrap(),
    }
}

fn summary(msg: &Value) -> Value {
    let mut keys: Vec<&String> = msg.as_object().unwrap().keys().collect();
    keys.sort();
    let mut out = json!({"contentMetadata": msg["contentMetadata"], "keys": keys});
    if let Some(chunks) = msg
        .get("chunks")
        .and_then(Value::as_array)
        .filter(|c| !c.is_empty())
    {
        let chunks: Vec<Vec<u8>> = chunks.iter().map(chunk).collect();
        out["chunkLens"] = chunks.iter().map(Vec::len).collect();
        out["keyIds"] = chunks[3..5]
            .iter()
            .map(|c| i32::from_be_bytes(c[..].try_into().unwrap()))
            .collect();
        if msg["contentMetadata"]["e2eeVersion"] == "2" {
            out["seq"] = u64::from_be_bytes(chunks[2][..8].try_into().unwrap()).into();
        }
    }
    out
}

fn run_op(e: &mut E2ee, rpc: &Server, op: &Value) -> Result<Value, E2eeError> {
    let s = |k: &str| op[k].as_str().unwrap();
    let n = |k: &str| op[k].as_i64().unwrap() as i32;
    Ok(match s("op") {
        "negotiate" => {
            serde_json::to_value(e.negotiate(rpc, s("chat"), op["force"] == true)?).unwrap()
        }
        "fetch_public_key" => STANDARD
            .encode(e.fetch_public_key(rpc, s("mid"), n("keyId"))?)
            .into(),
        "fetch_group_key" => STANDARD
            .encode(e.fetch_group_key(rpc, s("chat"), n("groupKeyId"))?)
            .into(),
        "register" => match e.register_group_key(rpc, s("chat"))? {
            Some(sk) => json!({"groupKeyId": sk.group_key_id, "receiverKeyId": sk.receiver_key_id}),
            None => Value::Null,
        },
        "mark_plain" => {
            e.mark_plain(s("chat"))?;
            Value::Null
        }
        "drop_own_key" => {
            e.drop_own_key();
            Value::Null
        }
        "encrypt" => summary(&e.encrypt_message(rpc, &op["message"])?),
        "decrypt" => {
            let out = e.decrypt_messages(rpc, &[op["message"].clone()]).remove(0);
            let keys = [
                "text",
                "location",
                "contentMetadata",
                "chunks",
                "_e2eeError",
            ];
            Value::Object(
                keys.iter()
                    .filter_map(|k| Some((k.to_string(), out.get(*k)?.clone())))
                    .collect(),
            )
        }
        other => panic!("{other}"),
    })
}

#[test]
fn primitives_match_python() {
    let p = &fixture()["primitives"];
    let (a, b) = (hex(&p["a_private"]), hex(&p["b_private"]));
    assert_eq!(public_of(&a).unwrap().to_vec(), hex(&p["a_public"]));
    assert_eq!(public_of(&b).unwrap().to_vec(), hex(&p["b_public"]));
    let shared = shared_secret(&a, &hex(&p["b_public"])).unwrap();
    assert_eq!(shared.to_vec(), hex(&p["shared"]));
    assert_eq!(shared_secret(&b, &hex(&p["a_public"])).unwrap(), shared);
    let pt = hex(&p["plaintext"]);

    let v1 = &p["v1"];
    let salt: [u8; 8] = hex(&v1["salt"]).try_into().unwrap();
    let (ct, mac) = encrypt_v1(&shared, &pt, &salt);
    assert_eq!(ct, hex(&v1["ct"]));
    assert_eq!(mac.to_vec(), hex(&v1["mac"]));
    assert_eq!(decrypt_v1(&shared, &salt, &ct, &mac).unwrap(), pt);

    let v2 = &p["v2"];
    let n = |k: &str| v2[k].as_i64().unwrap() as i32;
    let aad = v2_aad(
        v2["to"].as_str().unwrap(),
        v2["from"].as_str().unwrap(),
        n("sender_key_id"),
        n("receiver_key_id"),
        n("content_type"),
    );
    assert_eq!(aad, hex(&v2["aad"]));
    let nonce: [u8; 12] = hex(&v2["nonce"]).try_into().unwrap();
    assert_eq!(nonce[..8], v2["sequence"].as_i64().unwrap().to_be_bytes());
    assert_eq!(v2_nonce(42, nonce[8..].try_into().unwrap()), nonce);
    let salt: [u8; 16] = hex(&v2["salt"]).try_into().unwrap();
    let ct = encrypt_v2(&shared, &pt, &aad, &salt, &nonce);
    assert_eq!(ct, hex(&v2["ct"]));
    assert_eq!(decrypt_v2(&shared, &salt, &ct, &nonce, &aad).unwrap(), pt);

    let group = hex(&p["group"]["private"]);
    let wrapped = wrap_group_key(&shared, &group);
    assert_eq!(wrapped, hex(&p["group"]["wrapped"]));
    assert_eq!(unwrap_group_key(&shared, &wrapped).unwrap().to_vec(), group);

    let errors = &p["errors"];
    let mut tampered = ct.clone();
    *tampered.last_mut().unwrap() ^= 1;
    let cases = [
        (
            "v1_mac",
            decrypt_v1(&shared, &hex(&v1["salt"]), &hex(&v1["ct"]), &[0; 16]).unwrap_err(),
        ),
        (
            "v2_auth",
            decrypt_v2(&shared, &salt, &tampered, &nonce, &aad).unwrap_err(),
        ),
        (
            "unwrap_length",
            unwrap_group_key(&shared, &wrap_group_key(&shared, b"short")).unwrap_err(),
        ),
        (
            "unwrap_padding",
            unwrap_group_key(&shared, &[0; 32]).unwrap_err(),
        ),
        (
            "unwrap_block",
            unwrap_group_key(&shared, &[0; 20]).unwrap_err(),
        ),
    ];
    for (name, err) in cases {
        assert_eq!(err.to_string(), errors[name], "{name}");
    }
}

#[test]
fn bodies_match_python() {
    for case in fixture()["bodies"].as_array().unwrap() {
        let msg = &case["message"];
        let meta = msg["contentMetadata"].as_object().unwrap();
        let ctype = msg["contentType"].as_i64().unwrap() as i32;
        assert_eq!(android_body(msg, meta, ctype), case["plaintext"], "{msg}");
    }
}

fn negotiated(fx: &Value, store: &Store, msg: &Value, spec: i64) -> (E2ee, Server) {
    let to = msg["to"].as_str().unwrap();
    let accounts = &fx["accounts"];
    let pk = |mid: &str| {
        let private = b64(&accounts[mid]["private"]);
        json!({"keyId": accounts[mid]["keyId"], "keyData": STANDARD.encode(public_of(&private).unwrap())})
    };
    let other = &format!("u{}", "c".repeat(32));
    let responses = if to.starts_with('u') {
        json!({
            "negotiateE2EEPublicKey": [{"ok": {"allowedTypes": [0, 1, 2, 3, 14, 15], "publicKey": pk(to), "specVersion": spec}}],
            "getE2EEPublicKey": [{"ok": pk(to)}],
        })
    } else {
        let shared = shared_secret(
            &b64(&accounts[other]["private"]),
            &public_of(&b64(&accounts[ME]["private"])).unwrap(),
        )
        .unwrap();
        let wrapped = wrap_group_key(&shared, &hex(&fx["primitives"]["group"]["private"]));
        let sk = json!({"keyVersion": 1, "groupKeyId": 7, "creator": other, "creatorKeyId": 33, "receiver": ME,
                        "receiverKeyId": 11, "encryptedSharedKey": STANDARD.encode(wrapped),
                        "allowedTypes": [0, 1, 2, 3, 14, 15], "specVersion": spec});
        json!({"getLastE2EEGroupSharedKey": [{"ok": sk}], "getE2EEPublicKey": [{"ok": pk(other)}]})
    };
    let server = Server::new(ME, &responses);
    let mut e = E2ee::load(store.clone(), ME).unwrap();
    e.negotiate(&server, to, false).unwrap();
    (e, server)
}

#[test]
fn messages_cross_decrypt_with_python() {
    let fx = fixture();
    for case in fx["bodies"].as_array().unwrap() {
        let acct = account(&fx);
        let spec = case["spec"].as_i64().unwrap();
        let (mut e, server) = negotiated(&fx, &acct.store, &case["message"], spec);
        let decrypted = e.decrypt_message(&server, &case["encrypted"]).unwrap();
        assert_eq!(
            decrypted, case["decrypted"],
            "python → rust {}",
            case["message"]
        );

        let enc = e.encrypt_message(&server, &case["message"]).unwrap();
        let mut expected = summary(&case["encrypted"]);
        let mut got = summary(&enc);
        if spec == 2 {
            assert_eq!(got["seq"], 1);
            got.as_object_mut().unwrap().remove("seq");
            expected.as_object_mut().unwrap().remove("seq");
        }
        assert_eq!(got, expected, "{}", case["message"]);
        let back = e.decrypt_message(&server, &enc).unwrap();
        assert_eq!(back, case["decrypted"], "rust → rust {}", case["message"]);
    }
}

#[test]
fn scenarios_match_python() {
    let fx = fixture();
    for sc in fx["scenarios"].as_array().unwrap() {
        let name = sc["name"].as_str().unwrap();
        let mid = sc["mid"].as_str().unwrap();
        let acct = account(&fx);
        let server = Server::new(mid, &sc["responses"]);
        let mut e = E2ee::load(acct.store.clone(), mid).unwrap();
        for r in sc["results"].as_array().unwrap() {
            let op = &r["op"];
            if op["op"] == "reload" {
                e = E2ee::load(acct.store.clone(), mid).unwrap();
                continue;
            }
            let start = server.calls.borrow().len();
            match run_op(&mut e, &server, op) {
                Ok(v) => assert_eq!(
                    Some(&v),
                    r.get("result"),
                    "{name} {op} {:?}",
                    r.get("error")
                ),
                Err(err) => {
                    assert_eq!(
                        Some(&Value::from(err.to_string())),
                        r.get("error"),
                        "{name} {op}"
                    );
                    let kind = r["errorKind"].as_str().unwrap();
                    let kind = if kind == "ValueError" {
                        "E2EEError"
                    } else {
                        kind
                    };
                    assert_eq!(error_kind(&err), kind, "{name} {op}");
                }
            }
            assert_eq!(
                server.calls.borrow()[start..],
                r["calls"].as_array().unwrap()[..],
                "{name} {op}"
            );
        }
        let reloaded = E2ee::load(acct.store.clone(), mid).unwrap();
        for (chat, info) in sc["negotiation"].as_object().unwrap() {
            let state = serde_json::to_value(e.chat_state(chat).unwrap()).unwrap();
            assert_eq!(state, *info, "{name} {chat}");
            assert_eq!(
                serde_json::to_value(reloaded.chat_state(chat).unwrap()).unwrap(),
                *info,
                "{name} {chat}"
            );
        }
        for (key, n) in sc["counters"].as_object().unwrap() {
            assert_eq!(
                acct.store.counters(mid).get(key).unwrap(),
                n.as_i64(),
                "{name} {key}"
            );
        }
    }
}

#[test]
fn python_dumps_uses_default_separators() {
    let v = json!({"a": [1, {"b": "台/x"}], "c": null});
    assert_eq!(python_dumps(&v), r#"{"a": [1, {"b": "台/x"}], "c": null}"#);
}

#[test]
fn missing_keys_fail_like_python() {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    let err = E2ee::load(store, ME).err().unwrap();
    assert_eq!(
        err.to_string(),
        "No E2EE keys stored for this account; run the native QR login again"
    );
}

#[test]
fn generated_private_keys_are_clamped() {
    for _ in 0..64 {
        let (private, public) = generate_key();
        assert_eq!(private[0] & 7, 0);
        assert_eq!(private[31] & 192, 64);
        assert_eq!(
            x25519_dalek::PublicKey::from(&x25519_dalek::StaticSecret::from(private)).to_bytes(),
            public
        );
    }
}

#[test]
fn linejs_location_messages() {
    let fx = fixture();
    let acct = account(&fx);
    let peer = format!("u{}", "b".repeat(32));
    let accounts = &fx["accounts"];
    let key_id = |mid: &str| accounts[mid]["keyId"].as_i64().unwrap() as i32;
    let location = json!({"title": "Taipei 101", "address": "No. 7, Xinyi Rd", "latitude": 25.033964, "longitude": 121.564468});
    let outgoing = json!({"from": ME, "to": peer, "toType": 0, "contentType": 15, "contentMetadata": {}, "location": location});
    let (mut e, server) = negotiated(&fx, &acct.store, &outgoing, 2);

    let shared = shared_secret(
        &b64(&accounts[peer.as_str()]["private"]),
        &public_of(&b64(&accounts[ME]["private"])).unwrap(),
    )
    .unwrap();
    let plaintext = json!({"location": location}).to_string();
    let aad = v2_aad(ME, &peer, key_id(&peer), key_id(ME), 15);
    let (salt, nonce) = ([3; 16], v2_nonce(1, [9; 4]));
    let ct = encrypt_v2(&shared, plaintext.as_bytes(), &aad, &salt, &nonce);
    let received = json!({
        "from": peer, "to": ME, "toType": 0, "id": "9001", "contentType": 15,
        "contentMetadata": {"e2eeVersion": "2", "contentType": "15", "e2eeMark": "2"},
        "chunks": [STANDARD.encode(salt), STANDARD.encode(&ct), STANDARD.encode(nonce),
                   STANDARD.encode(be4(key_id(&peer))), STANDARD.encode(be4(key_id(ME)))],
    });
    let decrypted = e.decrypt_message(&server, &received).unwrap();
    assert_eq!(decrypted["location"], location);
    assert_eq!(decrypted["chunks"], json!([]));

    let enc = e.encrypt_message(&server, &outgoing).unwrap();
    assert!(enc.get("location").is_none());
    assert_eq!(enc["contentMetadata"], json!({"e2eeVersion": "2"}));
    let chunks: Vec<Vec<u8>> = enc["chunks"]
        .as_array()
        .unwrap()
        .iter()
        .map(chunk)
        .collect();
    let aad = v2_aad(&peer, ME, key_id(ME), key_id(&peer), 15);
    let shared = shared_secret(
        &b64(&accounts[ME]["private"]),
        &public_of(&b64(&accounts[peer.as_str()]["private"])).unwrap(),
    )
    .unwrap();
    let opened = decrypt_v2(&shared, &chunks[0], &chunks[1], &chunks[2], &aad).unwrap();
    let body: Value = serde_json::from_slice(&opened).unwrap();
    assert_eq!(body, json!({"location": location}));
}
