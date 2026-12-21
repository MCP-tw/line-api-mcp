use line_android::e2ee::{aes256_cbc_encrypt, fold, sha256};
use line_android::{
    decrypt_media_v2, encrypt_media_v2, load_tokens, obs_copy_payload, obs_preview_path,
    obs_upload_path, remove_tokens, save_tokens, unwrap_keychain_strict, AndroidConfig,
    AndroidTabletDevice, FullSyncState, MediaKind, QrLoginClient, SavedTokens, SyncCategory,
};
use line_core::{LineResult, Transport, TransportResponse};
use line_thrift::{CompactReader, MessageType};
use std::collections::BTreeMap;

struct NoopTransport;

impl Transport for NoopTransport {
    fn post(
        &self,
        _path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body: Vec::new(),
        })
    }
}

#[test]
fn token_store_roundtrip() {
    let dir = std::env::temp_dir().join("line_android_rust_token_test");
    let path = dir.join("android_tokens.json");
    let tokens = SavedTokens {
        mid: "u0123".to_string(),
        access_token: "acc".to_string(),
        refresh_token: Some("ref".to_string()),
        token_v3: Some("v3".to_string()),
        duration_until_refresh_sec: Some(3600),
        saved_at_epoch_sec: 1700000000,
    };
    save_tokens(&path, &tokens).unwrap();
    let loaded = load_tokens(&path).unwrap().unwrap();
    assert_eq!(loaded, tokens);
    remove_tokens(&path).unwrap();
    assert!(load_tokens(&path).unwrap().is_none());
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn qr_login_requests_and_strict_keychain() {
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let qr = QrLoginClient::new(&dev, &NoopTransport);

    let req = qr.build_verify_certificate("sess-1");
    let mut r = CompactReader::new(&req);
    let (name, mtype, seq) = r.read_message_begin().unwrap();
    assert_eq!(name, "verifyCertificate");
    assert_eq!(mtype, MessageType::Call);
    assert_eq!(seq, 1);

    let login_req = qr.build_login_v2_for_secure("sess-1", "nonce-1");
    let mut r2 = CompactReader::new(&login_req);
    let (name2, _, seq2) = r2.read_message_begin().unwrap();
    assert_eq!(name2, "qrCodeLoginV2ForSecure");
    assert_eq!(seq2, 1);

    let shared = [0x42u8; 32];
    let plain = b"keychain-secret-payload";
    let key = sha256(&[&shared, b"Key"]);
    let iv = fold(&sha256(&[&shared, b"IV"]));
    let enc = aes256_cbc_encrypt(&key, &iv, plain);
    let hash = sha256(&[plain]);

    assert!(unwrap_keychain_strict(&shared, &enc, None).is_err());
    assert!(unwrap_keychain_strict(&shared, &enc, Some(&[0u8; 32])).is_err());
    assert_eq!(
        unwrap_keychain_strict(&shared, &enc, Some(&hash)).unwrap(),
        plain
    );
}

#[test]
fn fullsync_state_machine() {
    let mut st = FullSyncState::start(100, 2);
    assert!(!st.is_done());
    assert_eq!(st.remaining().len(), 18);
    assert!(!st.is_category_ready(SyncCategory::Contact));

    for &cat in SyncCategory::ALL {
        st.mark_done(cat);
    }
    assert!(st.is_done());
    assert!(st.is_category_ready(SyncCategory::Contact));
    assert!(st.record_retry());
    assert!(st.record_retry());
    assert!(!st.record_retry());
    assert_eq!(FullSyncState::shrink_batch(100), 50);
    assert_eq!(FullSyncState::shrink_batch(1), 1);
}

#[test]
fn media_paths_copy_payload_and_v2_crypto() {
    assert_eq!(
        obs_upload_path(MediaKind::Image, false, false, "1"),
        "/r/talk/m/reqseq"
    );
    assert_eq!(
        obs_upload_path(MediaKind::Image, true, false, "abc"),
        "/r/talk/emi/reqid-abc"
    );
    assert_eq!(
        obs_upload_path(MediaKind::Video, true, true, "abc"),
        "/r/g2/m/reqseq"
    );
    assert_eq!(
        obs_preview_path(MediaKind::Image, "oid1", false).as_deref(),
        Some("/r/talk/m/oid1/preview.500x500?q=70")
    );
    assert_eq!(
        obs_preview_path(MediaKind::Video, "oid2", true).as_deref(),
        Some("/r/talk/emv/oid2__ud-preview")
    );
    assert_eq!(obs_preview_path(MediaKind::File, "oid3", true), None);

    let copy = obs_copy_payload("s1", "emi", "d1", "emi");
    assert_eq!(copy["src"]["oid"], "s1");
    assert_eq!(copy["options"]["commonHeaders"][0], "x-real-ip");

    use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
    let km_b64 = BASE64.encode([0x12u8; 32]);
    let pt = b"media-binary-payload";
    let mut enc = encrypt_media_v2(pt, &km_b64, false).unwrap();
    assert_eq!(decrypt_media_v2(&enc, &km_b64, false).unwrap(), pt);

    enc[0] ^= 0xFF;
    assert!(decrypt_media_v2(&enc, &km_b64, false).is_err());

    let big = vec![7u8; 128 * 1024 + 5];
    let enc_vid = encrypt_media_v2(&big, &km_b64, true).unwrap();
    assert_eq!(decrypt_media_v2(&enc_vid, &km_b64, true).unwrap(), big);
    assert_eq!(line_android::android_chunk_hashes(&enc_vid).len(), 64);
}
