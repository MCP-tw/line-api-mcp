use line_android::config::{AndroidConfig, AndroidTabletDevice};
use line_android::e2ee::AndroidE2eeState;
use line_android::push::{
    OpOutcome, Operation, OperationProcessor, OP_DESTROY_MESSAGE, OP_EDIT_MESSAGE,
    OP_NOTIFIED_REGISTER_E2EE_PUBLIC_KEY, OP_RECEIVE_MESSAGE, OP_SEND_CHAT_HIDDEN,
};
use line_android::push_codec::{self, XkValue};
use line_android::structs;
use line_android::{
    AccountSettings, AndroidLocalStore, AndroidTransport, CounterStore, InMemoryLocalDb,
};
use line_core::{LineResult, Message, MessageStore, Transport, TransportResponse};
use line_thrift::ThriftValue;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::sync::Arc;

#[derive(Deserialize)]
struct PushXkFixture {
    xk_sync_result_hex: String,
    xk_expected_msg: serde_json::Value,
}

#[test]
fn xk8d_0x92_decodes_python_sync_response() {
    let fx: PushXkFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_push_codec.json")).unwrap();
    let bytes = hex::decode(&fx.xk_sync_result_hex).unwrap();
    let sync_resp = push_codec::decode_sync_result(&bytes).unwrap();

    let Some(XkValue::Struct(op_resp)) = sync_resp.get(&1) else {
        panic!("expected operationResponse");
    };
    let Some(XkValue::List(ops)) = op_resp.get(&1) else {
        panic!("expected operations list");
    };
    assert_eq!(ops.len(), 1);
    let XkValue::Struct(op) = &ops[0] else {
        panic!("expected operation struct");
    };
    assert_eq!(
        op.get(&1),
        Some(&XkValue::I64(fx.xk_expected_msg["revision"].as_i64().unwrap()))
    );
    assert_eq!(
        op.get(&3),
        Some(&XkValue::I32(fx.xk_expected_msg["op_type"].as_i64().unwrap() as i32))
    );
    let Some(XkValue::Struct(msg)) = op.get(&20) else {
        panic!("expected message struct");
    };
    assert_eq!(
        msg.get(&1),
        Some(&XkValue::Str(fx.xk_expected_msg["from"].as_str().unwrap().to_string()))
    );
    assert_eq!(
        msg.get(&2),
        Some(&XkValue::Str(fx.xk_expected_msg["to"].as_str().unwrap().to_string()))
    );
    assert_eq!(
        msg.get(&4),
        Some(&XkValue::Str(fx.xk_expected_msg["id"].as_str().unwrap().to_string()))
    );
    assert_eq!(
        msg.get(&5),
        Some(&XkValue::I64(fx.xk_expected_msg["createdTime"].as_i64().unwrap()))
    );
    let Some(XkValue::Bytes(text_bytes)) = msg.get(&10) else {
        panic!("expected message text bytes");
    };
    assert_eq!(
        String::from_utf8_lossy(text_bytes),
        fx.xk_expected_msg["text"].as_str().unwrap()
    );
}

#[test]
fn structs_convert_matches_python_golden() {
    let raw_json: serde_json::Value =
        serde_json::from_str(include_str!("../../../fixtures/structs.json")).unwrap();
    let expected = &raw_json["message_struct"];

    let msg_val = ThriftValue::Struct(vec![
        (1, ThriftValue::Binary(b"u0123456789abcdef0123456789abcdef".to_vec())),
        (2, ThriftValue::Binary(b"cdeadbeef00112233445566778899aabb".to_vec())),
        (3, ThriftValue::I32(2)),
        (4, ThriftValue::Binary(b"123456789".to_vec())),
        (5, ThriftValue::I64(1700000000000)),
        (10, ThriftValue::Binary("哈囉".as_bytes().to_vec())),
        (15, ThriftValue::I32(0)),
        (
            18,
            ThriftValue::Map(
                line_thrift::CompactType::Binary,
                line_thrift::CompactType::Binary,
                vec![(
                    ThriftValue::Binary(b"e2eeVersion".to_vec()),
                    ThriftValue::Binary(b"2".to_vec()),
                )],
            ),
        ),
        (21, ThriftValue::Binary(b"123456780".to_vec())),
        (99, ThriftValue::I32(42)),
    ]);

    let converted = structs::convert_struct(&msg_val, "Message");
    assert_eq!(&converted, expected);
}

#[test]
fn operation_processor_applies_core_ops() {
    let db = Arc::new(InMemoryLocalDb::new());
    let store = Arc::new(AndroidLocalStore::new());
    let proc = OperationProcessor::new("uME", db.clone(), store.clone());

    let msg = Message {
        id: "m1".to_string(),
        from_mid: "uPEER".to_string(),
        to_mid: "uME".to_string(),
        text: Some("hello".to_string()),
        created_time: 1000,
        ..Default::default()
    };
    assert_eq!(
        proc.apply(&Operation {
            revision: 10,
            op_type: OP_RECEIVE_MESSAGE,
            message: Some(msg),
            ..Default::default()
        })
        .unwrap(),
        OpOutcome::Applied
    );
    assert_eq!(db.local_revision().unwrap(), 10);
    assert_eq!(db.chat("uPEER").unwrap().unwrap().message_count, 1);
    assert_eq!(db.chat("uPEER").unwrap().unwrap().read_message_count, 0);

    // Edit
    proc.apply(&Operation {
        revision: 11,
        op_type: OP_EDIT_MESSAGE,
        message: Some(Message {
            id: "m1".to_string(),
            from_mid: "uPEER".to_string(),
            to_mid: "uME".to_string(),
            text: Some("edited".to_string()),
            ..Default::default()
        }),
        ..Default::default()
    })
    .unwrap();
    assert_eq!(
        db.messages("uPEER", 1, None).unwrap()[0].text.as_deref(),
        Some("edited")
    );

    // Destroy (unsend)
    proc.apply(&Operation {
        revision: 12,
        op_type: OP_DESTROY_MESSAGE,
        param1: Some("uPEER".to_string()),
        param2: Some("m1".to_string()),
        ..Default::default()
    })
    .unwrap();
    assert_eq!(
        db.messages("uPEER", 1, None).unwrap()[0]
            .content_metadata
            .get("UNSENT")
            .map(String::as_str),
        Some("true")
    );

    // Hide chat
    proc.apply(&Operation {
        revision: 13,
        op_type: OP_SEND_CHAT_HIDDEN,
        param1: Some("uPEER".to_string()),
        ..Default::default()
    })
    .unwrap();
    assert!(db.chat("uPEER").unwrap().unwrap().is_archived);

    // Force logout (op 72)
    assert_eq!(
        proc.apply(&Operation {
            revision: 14,
            op_type: OP_NOTIFIED_REGISTER_E2EE_PUBLIC_KEY,
            ..Default::default()
        })
        .unwrap(),
        OpOutcome::ForceLogout
    );
    assert!(db.chats().unwrap().is_empty());
}

struct StubHttp {
    status: u16,
    headers: BTreeMap<String, String>,
}

impl Transport for StubHttp {
    fn post(
        &self,
        _path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        Ok(TransportResponse {
            status: self.status,
            headers: self.headers.clone(),
            body: Vec::new(),
        })
    }
}

#[test]
fn android_transport_honors_xlc_retry_after_and_refresh_required() {
    let mut headers = BTreeMap::new();
    headers.insert("x-lc".to_string(), "503".to_string());
    headers.insert("retry-after".to_string(), "30".to_string());
    headers.insert("x-line-access-refresh-required".to_string(), "1".to_string());

    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let t = AndroidTransport::new(dev, StubHttp { status: 200, headers });

    let resp = t.post("/S4", b"", &BTreeMap::new(), Some("tok")).unwrap();
    assert_eq!(resp.status, 503);
    assert!(t.take_refresh_required());

    // Subsequent call to same path is blocked locally without hitting StubHttp
    let err = t.post("/S4", b"", &BTreeMap::new(), Some("tok")).unwrap_err();
    assert_eq!(err.code, Some(503));
    // Other paths still allowed
    assert!(t.post("/CA5", b"", &BTreeMap::new(), Some("tok")).is_ok());
}

#[test]
fn settings_and_e2ee_negative_cache() {
    let mut s = AccountSettings::default();
    assert!(!s.should_encrypt());
    s.e2ee_enable = true;
    assert!(!s.should_encrypt());
    s.configurations
        .insert("function.e2ee".to_string(), "Y".to_string());
    assert!(s.should_encrypt());
    s.configurations.insert(
        "function.file.extension.whitelist".to_string(),
        "txt,pdf,zip".to_string(),
    );
    assert!(s.file_extension_allowed(".PDF"));
    assert!(!s.file_extension_allowed("exe"));

    let mut counters = CounterStore::new();
    assert_eq!(counters.next("u:seq", 1), 1);
    assert_eq!(counters.next("u:seq", 1), 2);

    let mut e2ee = AndroidE2eeState::new();
    e2ee.mark_public_unresolvable("uX", 99, 85);
    assert!(e2ee.is_public_unresolvable("uX", 99));
    e2ee.drop_own_key();
    assert!(e2ee.own_key_dropped);
    assert!(!e2ee.is_public_unresolvable("uX", 99));
}

#[test]
fn android_client_calls_and_mimemap() {
    use line_android::{mime_from_extension, AndroidClient};
    use line_thrift::{CompactWriter, MessageType, ThriftValue};

    assert_eq!(mime_from_extension(".JPG"), Some("image/jpeg"));
    assert_eq!(mime_from_extension("pdf"), Some("application/pdf"));
    assert_eq!(mime_from_extension("m4a"), Some("audio/mp4"));
    assert_eq!(mime_from_extension("unknown_ext"), None);

    struct ReplyTransport;
    impl Transport for ReplyTransport {
        fn post(
            &self,
            _path: &str,
            _body: &[u8],
            _extra_headers: &BTreeMap<String, String>,
            _access_token: Option<&str>,
        ) -> LineResult<TransportResponse> {
            let mut w = CompactWriter::new();
            w.write_message_begin("getProfile", MessageType::Reply, 1);
            w.write_value(&ThriftValue::Struct(vec![(
                0,
                ThriftValue::Struct(vec![(20, ThriftValue::String("Tester".to_string()))]),
            )]));
            Ok(TransportResponse {
                status: 200,
                headers: BTreeMap::new(),
                body: w.into_bytes(),
            })
        }
    }

    let client = AndroidClient::new("uME", "tok", ReplyTransport);
    let profile = client.get_profile(2).unwrap();
    assert_eq!(profile["displayName"].as_str(), Some("Tester"));
}

#[test]
fn all_34_structs_registered() {
    for name in [
        "Contact",
        "ContactEntry",
        "GetContactsV2Response",
        "GetContactsV3Response",
        "GetProfileResponse",
        "RelationIdsResponse",
        "SettingsGetResponse",
        "Message",
        "Location",
        "Profile",
        "Chat",
        "ChatExtra",
        "GroupExtra",
        "E2EEPublicKey",
        "E2EENegotiationResult",
        "E2EEGroupSharedKey",
        "GetChatsResponse",
        "GetAllChatMidsResponse",
        "GetProfilesResponse",
        "Configurations",
        "MessageBoxV2MessageId",
        "MessageBox",
        "MessageBoxList",
        "TMessageReadRangeEntry",
        "TMessageReadRange",
        "Operation",
        "OperationResponse",
        "TGlobalEvents",
        "TIndividualEvents",
        "GlobalEvent",
        "FullSyncResponse",
        "SyncResponse",
        "RefreshAccessTokenResponse",
        "DetermineMediaMessageFlowResponse",
    ] {
        assert!(structs::struct_fields(name).is_some(), "missing struct {name}");
    }
}
