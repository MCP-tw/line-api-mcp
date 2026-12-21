use line_android::media::crypto::{chunk_hashes, decrypt_media, encrypt_media};
use serde_json::Value;
use sha2::{Digest, Sha256};

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/media_crypto.json")).unwrap()
}

fn pattern(n: usize) -> Vec<u8> {
    (0..n).map(|i| ((i * 7 + 3) % 251) as u8).collect()
}

#[test]
fn encrypt_media_matches_python() {
    for c in fixture()["cases"].as_array().unwrap() {
        let name = c["name"].as_str().unwrap();
        let km = c["km"].as_str().unwrap();
        let video = c["is_video"].as_bool().unwrap();
        let data = match c.get("data_hex") {
            Some(h) => hex::decode(h.as_str().unwrap()).unwrap(),
            None => pattern(c["size"].as_u64().unwrap() as usize),
        };
        assert_eq!(
            hex::encode(Sha256::digest(&data)),
            c["data_sha256"],
            "{name}"
        );
        let blob = encrypt_media(&data, km, video).unwrap();
        assert_eq!(
            hex::encode(Sha256::digest(&blob)),
            c["blob_sha256"],
            "{name}"
        );
        assert_eq!(
            hex::encode(&blob[..blob.len().min(48)]),
            c["blob_head_hex"],
            "{name}"
        );
        assert_eq!(
            hex::encode(&blob[blob.len() - 32..]),
            c["tag_hex"],
            "{name}"
        );
        let hashes = chunk_hashes(&blob[..blob.len() - 32]);
        assert_eq!(
            hex::encode(Sha256::digest(hashes)),
            c["chunk_hashes_sha256"],
            "{name}"
        );
        if let Some(h) = c.get("blob_hex") {
            assert_eq!(hex::encode(&blob), *h, "{name}");
        }
        assert_eq!(decrypt_media(&blob, km, video).unwrap(), data, "{name}");
    }
}

#[test]
fn decrypt_errors_match_python() {
    let fx = fixture();
    let km = fx["cases"][0]["km"].as_str().unwrap();
    for c in fx["errors"].as_array().unwrap() {
        let blob = hex::decode(c["hex"].as_str().unwrap()).unwrap();
        let err = decrypt_media(&blob, km, false).unwrap_err();
        assert_eq!(
            err.to_string(),
            c["error"].as_str().unwrap(),
            "{}",
            c["name"]
        );
    }
}
