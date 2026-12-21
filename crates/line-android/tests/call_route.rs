use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_android::call::planet::crypto::{sha256, Keypair};
use line_android::call::route::credential;
use line_android::call::{IncomingCall, Route};
use line_core::thrift::ThriftValue;
use serde_json::{json, Value};

fn caller() -> String {
    format!("u{}", "1".repeat(32))
}

fn local() -> String {
    format!("u{}", "2".repeat(32))
}

fn mpkey() -> String {
    STANDARD.encode(Keypair::generate().public_key)
}

fn params() -> Value {
    json!({
        "k": "CA",
        "n": "synthetic-token",
        "vs": "synthetic-call",
        "vfz": "JP",
        "vtz": "JP",
        "h": "127.0.0.1",
        "p": "9000",
        "vc": json!({ "mpkey": mpkey() }).to_string(),
    })
}

fn op(params: &Value) -> Value {
    json!({
        "type": 50,
        "param1": caller(),
        "param2": "synthetic-token",
        "param3": params.to_string(),
        "createdTime": 1,
    })
}

#[test]
fn incoming_call_binds_identity_and_credential() {
    let call = IncomingCall::parse(&op(&params()), &local()).unwrap();
    assert_eq!(call.call_id, "synthetic-call");
    assert_eq!(call.caller, caller());
    assert_eq!(call.route.to_mid, caller());
    assert_eq!(
        (call.route.host.as_str(), call.route.port),
        ("127.0.0.1", 9000)
    );
    let want =
        sha256(format!("{}::{}::synthetic-token::synthetic-call", caller(), local()).as_bytes());
    assert_eq!(call.credential, want);
    assert_eq!(
        credential(&caller(), &local(), "synthetic-token", "synthetic-call"),
        want
    );
}

#[test]
fn incoming_call_rejects_bad_operations() {
    let patches = [
        json!({"k": "CV"}),
        json!({"k": null}),
        json!({"g": "group"}),
        json!({"sei": "group"}),
        json!({"n": "other"}),
        json!({"vs": ""}),
        json!({"p": "0"}),
        json!({"h": "bad/host"}),
        json!({"vc": "{}"}),
        json!({"vc": "not-json"}),
    ];
    for patch in patches {
        let mut p = params();
        for (k, v) in patch.as_object().unwrap() {
            if v.is_null() {
                p.as_object_mut().unwrap().remove(k);
            } else {
                p[k] = v.clone();
            }
        }
        assert!(IncomingCall::parse(&op(&p), &local()).is_none(), "{patch}");
    }
    let good = op(&params());
    assert!(IncomingCall::parse(&good, &caller()).is_none());
    assert!(IncomingCall::parse(&good, "").is_none());
    let mut group = good.clone();
    group["param1"] = json!(format!("c{}", "1".repeat(32)));
    assert!(IncomingCall::parse(&group, &local()).is_none());
    let mut cancel = good;
    cancel["type"] = json!(51);
    assert!(IncomingCall::parse(&cancel, &local()).is_none());
}

#[test]
fn call_route_parses_thrift_result() {
    let comm = json!({ "mpkey": mpkey() }).to_string();
    let v = ThriftValue::Struct(vec![
        (1, ThriftValue::String("token".into())),
        (3, ThriftValue::String("198.51.100.7,198.51.100.8".into())),
        (4, ThriftValue::I32(10000)),
        (6, ThriftValue::String("JP".into())),
        (7, ThriftValue::String("TW".into())),
        (8, ThriftValue::Bool(false)),
        (10, ThriftValue::String(caller())),
        (12, ThriftValue::Binary(comm.into_bytes())),
        (13, ThriftValue::String("stid".into())),
    ]);
    let r = Route::from_thrift(&v).unwrap();
    assert_eq!((r.host.as_str(), r.port), ("198.51.100.7", 10000));
    assert_eq!(r.from_zone.as_deref(), Some("JP"));
    assert_eq!(r.to_zone.as_deref(), Some("TW"));
    assert_eq!(r.stid.as_deref(), Some("stid"));
    assert!(Route::from_thrift(&ThriftValue::Struct(vec![])).is_err());
}
