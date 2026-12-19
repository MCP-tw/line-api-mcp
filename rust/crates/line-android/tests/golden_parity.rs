use line_android::compact::{self, CompactReply};
use line_android::config::{AndroidConfig, AndroidTabletDevice};
use line_android::push_codec;
use line_android::{AndroidBackend, InMemoryLocalDb};
use line_core::{Account, Device, LineResult, Message, Transport, TransportResponse};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};

#[derive(Deserialize)]
struct ConfigFixture {
    defaults: serde_json::Value,
    locale_cases: Vec<LocaleCase>,
}

#[derive(Deserialize)]
struct LocaleCase {
    locale: String,
    lal: String,
    locale_country: String,
    shop_language: String,
    note_user_agent: String,
}

#[test]
fn android_config_matches_python_golden() {
    let fx: ConfigFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_config.json")).unwrap();
    let cfg = AndroidConfig::default();
    let dev = AndroidTabletDevice::new(cfg.clone());

    assert_eq!(dev.name(), fx.defaults["name"].as_str().unwrap());
    assert_eq!(dev.device_type(), fx.defaults["device_type"].as_str().unwrap());
    assert_eq!(dev.host(), fx.defaults["host"].as_str().unwrap());
    assert_eq!(dev.talk_path(), fx.defaults["talk_path"].as_str().unwrap());
    assert_eq!(dev.auth_path(), fx.defaults["auth_path"].as_str().unwrap());
    assert_eq!(dev.sync_path(), fx.defaults["sync_path"].as_str().unwrap());
    assert_eq!(
        dev.token_refresh_path(),
        fx.defaults["token_refresh_path"].as_str().unwrap()
    );
    assert_eq!(dev.thrift_seqid(), fx.defaults["thrift_seqid"].as_i64().unwrap() as i32);
    assert_eq!(dev.send_saved_certificate(), fx.defaults["send_saved_certificate"].as_bool().unwrap());
    assert_eq!(dev.auto_login_required(), fx.defaults["auto_login_required"].as_bool());
    assert_eq!(dev.honor_retry_after(), fx.defaults["honor_retry_after"].as_bool().unwrap());
    assert_eq!(dev.honor_x_lc(), fx.defaults["honor_x_lc"].as_bool().unwrap());
    assert_eq!(dev.honor_next_access(), fx.defaults["honor_next_access"].as_bool().unwrap());
    assert_eq!(dev.honor_refresh_required(), fx.defaults["honor_refresh_required"].as_bool().unwrap());
    assert_eq!(dev.keychain_strict(), fx.defaults["keychain_strict"].as_bool().unwrap());
    assert_eq!(dev.pin_poll_timeout_secs(), Some(fx.defaults["pin_poll_timeout"].as_u64().unwrap()));
    assert_eq!(dev.app_name(), fx.defaults["app_name"].as_str().unwrap());
    assert_eq!(dev.user_agent(), fx.defaults["user_agent"].as_str().unwrap());
    assert_eq!(dev.label(), fx.defaults["label"].as_str().unwrap());

    let expected_headers: BTreeMap<String, String> =
        serde_json::from_value(fx.defaults["headers"].clone()).unwrap();
    assert_eq!(dev.headers(), expected_headers);

    for lc in fx.locale_cases {
        assert_eq!(cfg.lal(&lc.locale), lc.lal, "lal mismatch for {}", lc.locale);
        assert_eq!(
            cfg.locale_country(&lc.locale),
            lc.locale_country,
            "locale_country mismatch for {}",
            lc.locale
        );
        assert_eq!(
            cfg.shop_language(&lc.locale),
            lc.shop_language,
            "shop_language mismatch for {}",
            lc.locale
        );
        assert_eq!(
            cfg.note_user_agent(&lc.locale),
            lc.note_user_agent,
            "note_user_agent mismatch for {}",
            lc.locale
        );
    }
}

#[derive(Deserialize)]
struct CompactFixture {
    text_cases: Vec<TextCase>,
    to_type_cases: Vec<ToTypeCase>,
    classify_cases: Vec<ClassifyCase>,
    text_v2_cases: Vec<TextV2Case>,
    e2ee_cases: Vec<E2eeCase>,
    reply_cases: Vec<ReplyCase>,
}

#[derive(Deserialize)]
struct TextCase {
    text: String,
    encoded_hex: String,
}

#[derive(Deserialize)]
struct ToTypeCase {
    to: String,
    to_type: u8,
    mid_bytes_hex: String,
}

#[derive(Deserialize)]
struct ClassifyCase {
    name: String,
    msg: serde_json::Value,
    expected: i32,
}

#[derive(Deserialize)]
struct TextV2Case {
    seq: i32,
    to: String,
    text: String,
    meta: Option<BTreeMap<String, String>>,
    body_hex: String,
}

#[derive(Deserialize)]
struct E2eeCase {
    type_id: u8,
    seq: i32,
    to: String,
    meta: Option<BTreeMap<String, String>>,
    chunks_hex: Vec<String>,
    body_hex: String,
}

#[derive(Deserialize)]
struct ReplyCase {
    hex: String,
    parsed: serde_json::Value,
}

#[test]
fn android_compact_matches_python_golden() {
    let fx: CompactFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_compact.json")).unwrap();

    for tc in fx.text_cases {
        assert_eq!(
            hex::encode(compact::encode_text(&tc.text)),
            tc.encoded_hex,
            "encode_text mismatch for {:?}",
            tc.text
        );
    }

    for tt in fx.to_type_cases {
        assert_eq!(compact::to_type(&tt.to), tt.to_type);
        assert_eq!(
            hex::encode(compact::mid_bytes(&tt.to).unwrap()),
            tt.mid_bytes_hex
        );
    }

    for cc in fx.classify_cases {
        let msg: Message = serde_json::from_value(cc.msg).unwrap();
        assert_eq!(
            compact::classify(&msg).unwrap(),
            cc.expected,
            "classify mismatch for {}",
            cc.name
        );
    }

    for c in fx.text_v2_cases {
        let body = compact::text_v2_body(c.seq, &c.to, &c.text, c.meta.as_ref()).unwrap();
        assert_eq!(hex::encode(body), c.body_hex);
    }

    for c in fx.e2ee_cases {
        let chunks: Vec<Vec<u8>> = c
            .chunks_hex
            .iter()
            .map(|h| hex::decode(h).unwrap())
            .collect();
        let body =
            compact::e2ee_body(c.type_id, c.seq, &c.to, c.meta.as_ref(), &chunks).unwrap();
        assert_eq!(hex::encode(body), c.body_hex);
    }

    for rc in fx.reply_cases {
        let bytes = hex::decode(&rc.hex).unwrap();
        let parsed = compact::parse_reply(&bytes).unwrap();
        if rc.parsed["ok"].as_bool().unwrap() {
            assert_eq!(
                parsed,
                CompactReply::Ok {
                    id: rc.parsed["id"].as_str().unwrap().to_string(),
                    created_time: rc.parsed["createdTime"].as_i64().unwrap(),
                }
            );
        } else {
            assert_eq!(
                parsed,
                CompactReply::Err {
                    code: rc.parsed["code"].as_i64().unwrap() as i32,
                }
            );
        }
    }
}

#[derive(Deserialize)]
struct PushFixture {
    subscription_mask: u32,
    push_query: BTreeMap<String, String>,
    status_fg_hex: String,
    status_bg_hex: String,
    ping_ack_hex: String,
    ping_req_hex: String,
    sign_on_req_hex: String,
    push_ack_hex: String,
    sync_request_init_hex: String,
    sync_request_inc_hex: String,
    control_retry_cases: Vec<ControlRetryCase>,
}

#[derive(Deserialize)]
struct ControlRetryCase {
    payload: String,
    expected: Option<i64>,
}

#[test]
fn android_push_codec_matches_python_golden() {
    let fx: PushFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_push_codec.json")).unwrap();

    assert_eq!(push_codec::subscription_mask(push_codec::SERVICES), fx.subscription_mask);
    assert_eq!(push_codec::push_query(), fx.push_query);
    assert_eq!(hex::encode(push_codec::status_frame(true, 30)), fx.status_fg_hex);
    assert_eq!(hex::encode(push_codec::status_frame(false, 60)), fx.status_bg_hex);
    assert_eq!(
        hex::encode(push_codec::ping_frame(push_codec::ACK, 42)),
        fx.ping_ack_hex
    );
    assert_eq!(
        hex::encode(push_codec::ping_frame(push_codec::ACK_REQUIRED, 1)),
        fx.ping_req_hex
    );
    assert_eq!(
        hex::encode(
            push_codec::sign_on_request(1, push_codec::SERVICE_TALK, &[0x82, 0x21, 0x01]).unwrap()
        ),
        fx.sign_on_req_hex
    );
    assert_eq!(
        hex::encode(push_codec::push_ack(push_codec::SERVICE_CONTROL, 99)),
        fx.push_ack_hex
    );

    let init_sync = push_codec::sync_request(0, 0, 0, Some(1), &BTreeMap::new());
    assert_eq!(hex::encode(init_sync), fx.sync_request_init_hex);

    let mut partial = BTreeMap::new();
    partial.insert(2, 900);
    let inc_sync = push_codec::sync_request(12345, 50, 77, None, &partial);
    assert_eq!(hex::encode(inc_sync), fx.sync_request_inc_hex);

    for c in fx.control_retry_cases {
        assert_eq!(
            push_codec::control_retry_after(c.payload.as_bytes()),
            c.expected,
            "control_retry_after mismatch for {:?}",
            c.payload
        );
    }
}

struct RecordedRequest {
    path: String,
    body: Vec<u8>,
    headers: BTreeMap<String, String>,
}

struct MockTransport {
    requests: Mutex<Vec<RecordedRequest>>,
    reply_body: Vec<u8>,
}

impl Transport for MockTransport {
    fn post(
        &self,
        path: &str,
        body: &[u8],
        extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        self.requests.lock().unwrap().push(RecordedRequest {
            path: path.to_string(),
            body: body.to_vec(),
            headers: extra_headers.clone(),
        });
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body: self.reply_body.clone(),
        })
    }
}

#[test]
fn account_send_text_uses_android_compact_and_updates_local_db() {
    // ok reply from fixture
    let fx: CompactFixture =
        serde_json::from_str(include_str!("../../../fixtures/android_compact.json")).unwrap();
    let ok_reply = hex::decode(&fx.reply_cases[0].hex).unwrap();

    let store = Arc::new(InMemoryLocalDb::new());
    let transport = Arc::new(MockTransport {
        requests: Mutex::new(Vec::new()),
        reply_body: ok_reply,
    });
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new(
        "u00000000000000000000000000000001",
        "token-abc",
        dev,
        store.clone(),
        transport.clone(),
    );
    let acct = Account::new(backend);

    let chat_id = "u0123456789abcdef0123456789abcdef";
    let sent = acct.send_message(chat_id, "hi 你好", None, None).unwrap();
    assert_eq!(sent.id, fx.reply_cases[0].parsed["id"].as_str().unwrap());

    let reqs = transport.requests.lock().unwrap();
    assert_eq!(reqs.len(), 1);
    assert_eq!(reqs[0].path, "/CA5");
    assert_eq!(reqs[0].headers.get("x-lai").map(String::as_str), Some("1"));
    assert_eq!(
        reqs[0].headers.get("x-line-application").map(String::as_str),
        Some("ANDROIDSECONDARY\t26.19.0\tAndroid OS\t14")
    );
    // Body matches compact::text_v2_body(1, chat_id, "hi 你好", None)
    assert_eq!(
        reqs[0].body,
        compact::text_v2_body(1, chat_id, "hi 你好", None).unwrap()
    );

    // Local DB should now contain the sent message and unread count should be 0
    let msgs = acct.get_messages(chat_id, 10).unwrap();
    assert_eq!(msgs.len(), 1);
    assert_eq!(msgs[0].text.as_deref(), Some("hi 你好"));
    assert!(acct.list_unread().unwrap().is_empty());
}

#[test]
fn extra_parity_hkdf_qr_url_unknown_label_and_sync_executor() {
    let fx: serde_json::Value =
        serde_json::from_str(include_str!("../../../fixtures/extra_parity.json")).unwrap();

    let ikm = hex::decode(fx["hkdf_file_encryption"]["ikm_hex"].as_str().unwrap()).unwrap();
    let okm = line_android::hkdf_sha256(&ikm, b"", b"FileEncryption", 76);
    assert_eq!(
        hex::encode(&okm),
        fx["hkdf_file_encryption"]["okm_hex"].as_str().unwrap()
    );

    let labels = fx["unknown_labels"].as_object().unwrap();
    for (loc, expected) in labels {
        assert_eq!(
            line_android::unknown_label(loc),
            expected.as_str().unwrap(),
            "unknown_label mismatch for {loc}"
        );
    }

    for case in fx["qr_url_cases"].as_array().unwrap() {
        let actual = line_android::qr_login::build_qr_url(
            case["callback"].as_str().unwrap(),
            case["pub_b64"].as_str().unwrap(),
        );
        assert_eq!(actual, case["expected"].as_str().unwrap());
    }

    let mut st = line_android::FullSyncState::start(777, 3);
    let mut attempts = 0;
    let done = line_android::run_full_sync(&mut st, |cat| {
        if cat == line_android::SyncCategory::Settings && attempts == 0 {
            attempts += 1;
            return line_android::SyncResult::Retryable;
        }
        if cat == line_android::SyncCategory::MultiProfile {
            return line_android::SyncResult::Degraded;
        }
        line_android::SyncResult::Success
    });
    assert_eq!(done, Ok(777));
    assert!(st.is_done());

    let mut st_fail = line_android::FullSyncState::start(888, 1);
    let failed = line_android::run_full_sync(&mut st_fail, |cat| {
        if cat == line_android::SyncCategory::Contact {
            line_android::SyncResult::Critical
        } else {
            line_android::SyncResult::Success
        }
    });
    assert_eq!(failed, Err(line_android::SyncCategory::Contact));
    assert!(!st_fail.is_done());
}
