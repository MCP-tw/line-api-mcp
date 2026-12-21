use line_android::structs;
use line_core::thrift::{CompactType, ThriftValue};

#[test]
fn message_converts_like_python() {
    let fx: serde_json::Value =
        serde_json::from_str(include_str!("../../../fixtures/structs.json")).unwrap();
    let b = |s: &str| ThriftValue::Binary(s.as_bytes().to_vec());
    let msg = ThriftValue::Struct(vec![
        (1, b("u0123456789abcdef0123456789abcdef")),
        (2, b("cdeadbeef00112233445566778899aabb")),
        (3, ThriftValue::I32(2)),
        (4, b("123456789")),
        (5, ThriftValue::I64(1700000000000)),
        (10, b("哈囉")),
        (15, ThriftValue::I32(0)),
        (
            18,
            ThriftValue::Map(
                CompactType::Binary,
                CompactType::Binary,
                vec![(b("e2eeVersion"), b("2"))],
            ),
        ),
        (21, b("123456780")),
        (99, ThriftValue::I32(42)),
    ]);
    assert_eq!(
        structs::convert_struct(&msg, "Message"),
        fx["message_struct"]
    );
}

#[test]
fn all_structs_registered() {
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
        assert!(structs::struct_fields(name).is_some(), "{name}");
    }
}
