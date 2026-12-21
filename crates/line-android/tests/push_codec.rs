use line_android::push::codec::{self, XkValue};
use serde_json::Value;
use std::collections::BTreeMap;

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/android_push_codec.json")).unwrap()
}

#[test]
fn frames_match_python() {
    let fx = fixture();
    assert_eq!(
        u64::from(codec::subscription_mask(codec::SERVICES)),
        fx["subscription_mask"]
    );
    let query: BTreeMap<String, String> = serde_json::from_value(fx["push_query"].clone()).unwrap();
    assert_eq!(codec::push_query(), query);
    assert_eq!(
        hex::encode(codec::status_frame(true, 30)),
        fx["status_fg_hex"]
    );
    assert_eq!(
        hex::encode(codec::status_frame(false, 60)),
        fx["status_bg_hex"]
    );
    assert_eq!(
        hex::encode(codec::ping_frame(codec::ACK, 42)),
        fx["ping_ack_hex"]
    );
    assert_eq!(
        hex::encode(codec::ping_frame(codec::ACK_REQUIRED, 1)),
        fx["ping_req_hex"]
    );
    let sign_on = codec::sign_on_request(1, codec::SERVICE_TALK, &[0x82, 0x21, 0x01]).unwrap();
    assert_eq!(hex::encode(sign_on), fx["sign_on_req_hex"]);
    assert_eq!(
        hex::encode(codec::push_ack(codec::SERVICE_CONTROL, 99)),
        fx["push_ack_hex"]
    );
}

#[test]
fn sync_requests_match_python() {
    let fx = fixture();
    let init = codec::sync_request(0, 0, 0, Some(1), &BTreeMap::new());
    assert_eq!(hex::encode(init), fx["sync_request_init_hex"]);
    let inc = codec::sync_request(12345, 50, 77, None, &BTreeMap::from([(2, 900)]));
    assert_eq!(hex::encode(inc), fx["sync_request_inc_hex"]);
}

#[test]
fn control_retry_after_matches_python() {
    for c in fixture()["control_retry_cases"].as_array().unwrap() {
        let payload = c["payload"].as_str().unwrap();
        assert_eq!(
            codec::control_retry_after(payload.as_bytes()),
            c["expected"].as_i64(),
            "{payload:?}"
        );
    }
}

#[test]
fn sync_result_decodes_like_python() {
    let fx = fixture();
    let expected = &fx["xk_expected_msg"];
    let bytes = hex::decode(fx["xk_sync_result_hex"].as_str().unwrap()).unwrap();
    let sync = codec::decode_sync_result(&bytes).unwrap();

    let Some(XkValue::Struct(op_resp)) = sync.get(&1) else {
        panic!("operationResponse")
    };
    let Some(XkValue::List(ops)) = op_resp.get(&1) else {
        panic!("operations")
    };
    let [XkValue::Struct(op)] = ops.as_slice() else {
        panic!("one operation")
    };
    assert_eq!(
        op.get(&1),
        Some(&XkValue::I64(expected["revision"].as_i64().unwrap()))
    );
    assert_eq!(
        op.get(&3),
        Some(&XkValue::I32(expected["op_type"].as_i64().unwrap() as i32))
    );
    let Some(XkValue::Struct(msg)) = op.get(&20) else {
        panic!("message")
    };
    for (id, key) in [(1, "from"), (2, "to"), (4, "id")] {
        assert_eq!(
            msg.get(&id),
            Some(&XkValue::Str(expected[key].as_str().unwrap().to_string()))
        );
    }
    assert_eq!(
        msg.get(&5),
        Some(&XkValue::I64(expected["createdTime"].as_i64().unwrap()))
    );
    let Some(XkValue::Bytes(text)) = msg.get(&10) else {
        panic!("text")
    };
    assert_eq!(
        String::from_utf8_lossy(text),
        expected["text"].as_str().unwrap()
    );
}

#[test]
fn control_push_is_delivered_before_retry_after() {
    let body = br#"{"retry-after": "5"}"#;
    let mut packet = vec![codec::ACK_REQUIRED, codec::SERVICE_CONTROL, 0, 0, 0, 9];
    packet.extend_from_slice(body);
    let mut state = codec::SessionState::new(codec::SERVICES);
    let (out, events) = state.handle(codec::T_PUSH, &packet);
    assert_eq!(out, [codec::push_ack(codec::SERVICE_CONTROL, 9)]);
    assert_eq!(
        events,
        [
            codec::SessionEvent::Push(codec::SERVICE_CONTROL, body.to_vec()),
            codec::SessionEvent::RetryAfter(5),
        ]
    );
}
