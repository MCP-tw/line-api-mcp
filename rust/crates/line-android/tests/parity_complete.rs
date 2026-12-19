use line_android::e2ee::public_of;
use line_android::{
    AndroidBackend, AndroidConfig, AndroidTabletDevice, InMemoryLocalDb, PushRunner, QrLoginClient,
};
use line_core::{LineResult, Transport, TransportResponse};
use line_thrift::{CompactReader, CompactWriter, MessageType, ThriftValue};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};

struct QrFakeTransport;

impl Transport for QrFakeTransport {
    fn post(
        &self,
        _path: &str,
        body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        let mut r = CompactReader::new(body);
        let (method, _, _) = r.read_message_begin().unwrap();
        let mut w = CompactWriter::new();
        w.write_message_begin(&method, MessageType::Reply, 1);
        let payload = match method.as_str() {
            "createSession" => ThriftValue::Struct(vec![(1, ThriftValue::String("sess-1".to_string()))]),
            "createQrCodeForSecure" => ThriftValue::Struct(vec![(1, ThriftValue::String("line://au/q/xyz".to_string()))]),
            "verifyCertificate" => {
                w.write_value(&ThriftValue::Struct(vec![(
                    1,
                    ThriftValue::Struct(vec![
                        (1, ThriftValue::I32(2)),
                        (2, ThriftValue::String("VERIFICATION_FAILED".to_string())),
                    ]),
                )]));
                return Ok(TransportResponse {
                    status: 200,
                    headers: BTreeMap::new(),
                    body: w.into_bytes(),
                });
            }
            "createPinCode" => ThriftValue::Struct(vec![(1, ThriftValue::String("4321".to_string()))]),
            "qrCodeLoginV2ForSecure" => ThriftValue::Struct(vec![
                (1, ThriftValue::String("cert-1".to_string())),
                (
                    3,
                    ThriftValue::Struct(vec![
                        (1, ThriftValue::String("acc-new".to_string())),
                        (2, ThriftValue::String("ref-new".to_string())),
                    ]),
                ),
                (4, ThriftValue::String("uNEW".to_string())),
            ]),
            _ => ThriftValue::Struct(vec![]),
        };
        w.write_value(&ThriftValue::Struct(vec![(0, payload)]));
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body: w.into_bytes(),
        })
    }
}

#[test]
fn qr_login_full_flow() {
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let qr = QrLoginClient::new(&dev, &QrFakeTransport);
    let mut got_qr = String::new();
    let mut got_pin = String::new();
    let tok = qr
        .run_flow(
            "nonce-1",
            "PUBKEYB64",
            |u| got_qr = u.to_string(),
            |p| got_pin = p.to_string(),
        )
        .unwrap();
    assert_eq!(got_qr, "line://au/q/xyz?secret=PUBKEYB64&e2eeVersion=1");
    assert_eq!(got_pin, "4321");
    assert_eq!(tok.mid, "uNEW");
    assert_eq!(tok.access_token, "acc-new");
    assert_eq!(tok.refresh_token.as_deref(), Some("ref-new"));
}

#[test]
fn push_runner_lock_and_backoff() {
    let dir = std::env::temp_dir().join("line_android_push_runner_test");
    let tokens_path = dir.join("android_tokens.json");
    let runner = PushRunner::new(&tokens_path);
    assert!(runner.first_sync_running(0));
    runner.mark_first_sync_done();
    assert!(!runner.first_sync_running(0));
    assert!(!runner.is_stopped());
    runner.stop();
    assert!(runner.is_stopped());
    assert_eq!(PushRunner::reconnect_delay_ms(), 1500);
    let _l1 = runner.try_acquire_lock().unwrap().unwrap();
    assert!(runner.try_acquire_lock().unwrap().is_none());
    drop(_l1);
    let _ = std::fs::remove_dir_all(&dir);
}

struct E2eeRetryTransport {
    first_eca5_err: Mutex<Option<i32>>,
    paths: Mutex<Vec<String>>,
}

impl Transport for E2eeRetryTransport {
    fn post(
        &self,
        path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        self.paths.lock().unwrap().push(path.to_string());
        let mut headers = BTreeMap::new();
        let body = if path == "/ECA5" {
            if let Some(code) = self.first_eca5_err.lock().unwrap().take() {
                let mut b = vec![0];
                b.extend_from_slice(&line_android::compact::write_i32(code));
                b
            } else {
                vec![1, 2, 10, 20]
            }
        } else if path == "/CA5" {
            vec![1, 2, 10, 20]
        } else if path == "/S4" {
            let mut w = CompactWriter::new();
            w.write_message_begin("negotiateE2EEPublicKey", MessageType::Reply, 1);
            w.write_value(&ThriftValue::Struct(vec![(
                0,
                ThriftValue::Struct(vec![(
                    2,
                    ThriftValue::Struct(vec![
                        (2, ThriftValue::I32(99)),
                        (4, ThriftValue::Binary(public_of(&[0x33u8; 32]).to_vec())),
                    ]),
                )]),
            )]));
            w.into_bytes()
        } else {
            headers.insert("x-obs-oid".to_string(), "oid-v2-1".to_string());
            Vec::new()
        };
        Ok(TransportResponse {
            status: 200,
            headers,
            body,
        })
    }
}

#[test]
fn e2ee_retry_negotiate_and_v2_media_copy() {
    let chat = "u0123456789abcdef0123456789abcdef";
    let t = Arc::new(E2eeRetryTransport {
        first_eca5_err: Mutex::new(Some(82)),
        paths: Mutex::new(Vec::new()),
    });
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let db = Arc::new(InMemoryLocalDb::new());
    let backend = AndroidBackend::new("uME", "tok", dev, db, t.clone());
    {
        let mut st = backend.e2ee_state().lock().unwrap();
        st.my_keys.insert(10, [0x11u8; 32]);
        st.public_keys
            .entry(chat.to_string())
            .or_default()
            .insert(20, public_of(&[0x22u8; 32]));
    }
    let msg = backend.send_text_with_e2ee_retry(chat, "hello").unwrap();
    assert!(!msg.id.is_empty());
    assert_eq!(t.paths.lock().unwrap().as_slice(), &["/ECA5", "/S4", "/ECA5"]);

    let v2 = backend
        .send_media_with_flow(chat, b"photo", "a.jpg", false, true, None)
        .unwrap();
    assert_eq!(v2["flow"], 2);
    assert_eq!(v2["sid"], "emi");
    assert_eq!(v2["chunks"], 1);

    let copied = backend
        .send_media_with_flow(chat, b"photo", "a.jpg", false, true, Some("src-oid"))
        .unwrap();
    assert_eq!(copied["copied"], true);
}
