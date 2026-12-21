use line_android::push::OperationProcessor;
use line_android::push_codec::{encode_frame, T_SIGN_ON_RESPONSE};
use line_android::{
    AndroidBackend, AndroidConfig, AndroidLocalStore, AndroidTabletDevice, InMemoryLocalDb,
    PushDriver,
};
use line_core::{Account, Backend, LineResult, Message, Transport, TransportResponse};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};

struct FakeServer {
    calls: Mutex<Vec<(String, String)>>,
    note_result: Vec<u8>,
}

impl FakeServer {
    fn new() -> Self {
        Self {
            calls: Mutex::new(Vec::new()),
            note_result: br#"{"code":0,"result":{"feeds":[{"postId":"p1"}]}}"#.to_vec(),
        }
    }
}

impl Transport for FakeServer {
    fn post(
        &self,
        path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        self.calls
            .lock()
            .unwrap()
            .push(("POST".to_string(), path.to_string()));
        let mut headers = BTreeMap::new();
        let body = if path == "/CA5" {
            vec![1, 2, 10, 20]
        } else if path.starts_with("/r/talk/") {
            headers.insert("x-obs-oid".to_string(), "oid-123".to_string());
            headers.insert("content-type".to_string(), "image/jpeg".to_string());
            Vec::new()
        } else if path == "/S4" {
            br#"[]"#.to_vec()
        } else if path.contains("/ext/note/nt/") {
            self.note_result.clone()
        } else {
            Vec::new()
        };
        Ok(TransportResponse {
            status: 200,
            headers,
            body,
        })
    }

    fn get(
        &self,
        path: &str,
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        self.calls
            .lock()
            .unwrap()
            .push(("GET".to_string(), path.to_string()));
        let mut headers = BTreeMap::new();
        let body = if path.contains("/ext/note/nt/") {
            self.note_result.clone()
        } else {
            headers.insert("content-type".to_string(), "image/jpeg".to_string());
            b"img-bytes".to_vec()
        };
        Ok(TransportResponse {
            status: 200,
            headers,
            body,
        })
    }
}

#[derive(Deserialize)]
struct PushXkFixture {
    xk_sync_result_hex: String,
}

#[test]
fn full_tablet_end_to_end_flows() {
    let db = Arc::new(InMemoryLocalDb::new());
    let local_store = Arc::new(AndroidLocalStore::new());
    let server = Arc::new(FakeServer::new());
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new("uME", "tok", dev, db.clone(), server.clone());
    backend.set_note_channel_token("ctok-1");
    let acct = Account::new(backend);

    // Receive message through PushDriver with real golden 0x92 SyncResponse
    let fx: PushXkFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_push_codec.json")).unwrap();
    let sync_payload = hex::decode(&fx.xk_sync_result_hex).unwrap();
    let mut driver = PushDriver::new(OperationProcessor::new("uME", db.clone(), local_store));
    let _req_frame = driver.build_sync_frame(0, 0, 0).unwrap();
    let mut resp_payload = ((1u16) | 0x8000).to_be_bytes().to_vec();
    resp_payload.extend_from_slice(&sync_payload);
    let wire = encode_frame(T_SIGN_ON_RESPONSE, &resp_payload).unwrap();
    let step = driver.feed_bytes(&wire).unwrap();
    assert_eq!(step.applied_ops, 1);
    assert!(!step.has_more_ops);
    assert_eq!(acct.get_messages("cdeadbeef00112233445566778899aabb", 10).unwrap().len(), 1);

    // Persistence save & reload
    let db_path = std::env::temp_dir().join("line_android_rust_db_test.json");
    db.save_to_file(&db_path).unwrap();
    let db2 = InMemoryLocalDb::new();
    db2.load_from_file(&db_path).unwrap();
    assert_eq!(
        line_core::MessageStore::local_revision(&db2).unwrap(),
        line_core::MessageStore::local_revision(db.as_ref()).unwrap()
    );
    let _ = std::fs::remove_file(&db_path);

    // Send text, reply, react, cancel react, forward
    let chat = "cdeadbeef00112233445566778899aabb";
    let sent = acct.send_message(chat, "hi", None, None).unwrap();
    assert!(!sent.id.is_empty());
    let _reply = acct.send_message(chat, "re", None, Some(&sent.id)).unwrap();

    acct.react(chat, "100001", Some("nice")).unwrap();
    assert_eq!(db.reactions(100001).len(), 1);
    assert_eq!(db.reactions(100001)[0].reaction, "nice");
    acct.react(chat, "100001", None).unwrap();
    assert!(db.reactions(100001).is_empty());
    assert!(acct.react("m123", "100001", Some("nice")).is_err());

    let src_msg = Message {
        id: "100001".to_string(),
        content_type: 0,
        text: Some("forward me".to_string()),
        ..Default::default()
    };
    let fwd = acct.forward_message(chat, &src_msg, chat).unwrap();
    assert_eq!(fwd.message_relation_type, Some(0));
    let sticker = Message {
        id: "100002".to_string(),
        content_type: 7,
        ..Default::default()
    };
    assert!(acct.forward_message(chat, &sticker, chat).is_err());

    // Announcements & Notes
    let anns = acct.get_announcements(chat).unwrap();
    assert!(anns.is_empty());
    assert!(acct.get_announcements("u123").is_err());

    let notes_res = acct.get_notes(chat, 10).unwrap();
    assert_eq!(notes_res["feeds"][0]["postId"], "p1");
    let _comments = acct.get_note_comments(chat, "p1", 20).unwrap();
    let _created = acct.comment_note(chat, "p1", "nice post").unwrap();
    assert!(acct.get_notes("u123", 10).is_err());

    // Send media, image group, download media & preview
    let media_res = acct.send_media(chat, b"jpegdata", "photo.jpg", false).unwrap();
    assert_eq!(media_res["id"], "oid-123");
    let group_res = acct
        .send_image_group(chat, &[b"a".to_vec(), b"b".to_vec()])
        .unwrap();
    assert_eq!(group_res.len(), 2);

    let dl = acct
        .backend()
        .download_media(
            &Message {
                id: "oid-123".to_string(),
                content_type: 1,
                ..Default::default()
            },
            true,
        )
        .unwrap();
    assert_eq!(dl.data, b"img-bytes");
    assert_eq!(dl.mime.as_deref(), Some("image/jpeg"));
}
