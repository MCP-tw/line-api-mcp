use line_android::e2ee::public_of;
use line_android::{
    build_ffmpeg_args, render_login_html, AndroidBackend, AndroidConfig, AndroidTabletDevice,
    FileLock, InMemoryLocalDb, LoginWebState, SavedTokens, SqliteLocalDb, TokenRefresher,
    TranscodePolicy,
};
use line_core::{Account, LineResult, Transport, TransportResponse};
use line_thrift::{CompactWriter, MessageType, ThriftValue};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::{Arc, Mutex};

struct RecordingTransport {
    paths: Mutex<Vec<String>>,
}

impl Transport for RecordingTransport {
    fn post(
        &self,
        path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        self.paths.lock().unwrap().push(path.to_string());
        let body = if path == "/EXT/auth/tokenrefresh/v1" {
            let mut w = CompactWriter::new();
            w.write_message_begin("refresh", MessageType::Reply, 1);
            w.write_value(&ThriftValue::Struct(vec![(
                0,
                ThriftValue::Struct(vec![
                    (1, ThriftValue::String("new-access".to_string())),
                    (2, ThriftValue::I32(3600)),
                    (5, ThriftValue::String("new-refresh".to_string())),
                ]),
            )]));
            w.into_bytes()
        } else {
            vec![1, 2, 10, 20]
        };
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body,
        })
    }
}

#[test]
fn filelock_and_token_refresher() {
    let dir = std::env::temp_dir().join("line_android_rust_final_test");
    let lock_path = dir.join("test.lock");
    let l1 = FileLock::try_acquire(&lock_path).unwrap();
    assert!(l1.is_some());
    let l2 = FileLock::try_acquire(&lock_path).unwrap();
    assert!(l2.is_none());
    drop(l1);
    assert!(FileLock::try_acquire(&lock_path).unwrap().is_some());

    let tokens_path = dir.join("android_tokens.json");
    let t = Arc::new(RecordingTransport {
        paths: Mutex::new(Vec::new()),
    });
    let refresher = TokenRefresher::new(t.as_ref(), &tokens_path);
    let current = SavedTokens {
        mid: "u1".to_string(),
        access_token: "old-access".to_string(),
        refresh_token: Some("old-refresh".to_string()),
        token_v3: None,
        duration_until_refresh_sec: Some(60),
        saved_at_epoch_sec: 1000,
    };
    let updated = refresher.refresh_if_due(&current, 2000).unwrap();
    assert_eq!(updated.access_token, "new-access");
    assert_eq!(updated.refresh_token.as_deref(), Some("new-refresh"));
    let paths = t.paths.lock().unwrap().clone();
    assert_eq!(paths, vec!["/S4", "/EXT/auth/tokenrefresh/v1", "/S4"]);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn e2ee_send_routes_through_eca5() {
    let db = Arc::new(InMemoryLocalDb::new());
    let t = Arc::new(RecordingTransport {
        paths: Mutex::new(Vec::new()),
    });
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new("uME", "tok", dev, db, t.clone());
    let chat = "u0123456789abcdef0123456789abcdef";
    {
        let mut st = backend.e2ee_state().lock().unwrap();
        let my_priv = [0x11u8; 32];
        let peer_priv = [0x22u8; 32];
        st.my_keys.insert(10, my_priv);
        st.public_keys
            .entry(chat.to_string())
            .or_default()
            .insert(20, public_of(&peer_priv));
    }
    let acct = Account::new(backend);
    let mut meta = BTreeMap::new();
    meta.insert("e2eeVersion".to_string(), "2".to_string());
    let _ = acct.send_message(chat, "secret", Some(&meta), None).unwrap();
    assert_eq!(t.paths.lock().unwrap().as_slice(), &["/ECA5"]);
}

#[test]
fn video_args_login_html_and_sqlite_schema() {
    let args = build_ffmpeg_args(
        Path::new("in.mov"),
        Path::new("out.mp4"),
        &TranscodePolicy::default(),
    );
    assert!(args.iter().any(|a| a == "libx264"));
    assert!(args.iter().any(|a| a == "+faststart"));

    let html = render_login_html(
        &LoginWebState {
            qr_url: "line://au/q/abc".to_string(),
            pin: Some("1234".to_string()),
            status: "scan".to_string(),
            done: false,
        },
        "dark",
    );
    assert!(html.contains("line://au/q/abc"));
    assert!(html.contains("1234"));

    let sdb = SqliteLocalDb::new(Path::new("android_local.db"));
    assert_eq!(sdb.path(), Path::new("android_local.db"));
}

#[test]
fn parses_http2_raw_response() {
    let raw = b"HTTP/2 200\r\ncontent-type: application/x-thrift\r\nx-lc: 200\r\n\r\nhello";
    let resp = line_android::parse_raw_http_response(raw).unwrap();
    assert_eq!(resp.status, 200);
    assert_eq!(resp.headers.get("x-lc").map(String::as_str), Some("200"));
    assert_eq!(resp.body, b"hello");
}

#[test]
fn random_bytes_and_load_e2ee_keys_and_thrift_reply() {
    use base64::{engine::general_purpose::STANDARD as BASE64, Engine};

    let a = line_android::random_bytes::<16>();
    let b = line_android::random_bytes::<16>();
    assert_ne!(a, b);

    let dir = std::env::temp_dir().join("line_android_keys_test");
    std::fs::create_dir_all(&dir).unwrap();
    let keys_path = dir.join("android_e2ee_keys.json");
    let key_b64 = BASE64.encode([0x55u8; 32]);
    let json = serde_json::json!({
        "uME": {
            "42": { "privateKey": key_b64 }
        }
    });
    std::fs::write(&keys_path, json.to_string()).unwrap();
    let mut state = line_android::e2ee::AndroidE2eeState::new();
    let loaded = state.load_my_keys_file(&keys_path, "uME").unwrap();
    assert_eq!(loaded, 1);
    assert_eq!(state.latest_my_key_id(), Some(42));
    let _ = std::fs::remove_dir_all(&dir);

    let mut w = CompactWriter::new();
    w.write_message_begin("getProfile", MessageType::Reply, 1);
    w.write_value(&ThriftValue::Struct(vec![(
        1,
        ThriftValue::Struct(vec![
            (1, ThriftValue::I32(8)),
            (2, ThriftValue::String("not authorized".to_string())),
        ]),
    )]));
    let err = line_android::parse_thrift_reply(w.as_bytes()).unwrap_err();
    assert_eq!(err.code, Some(8));
    assert!(err.need_login);
}
