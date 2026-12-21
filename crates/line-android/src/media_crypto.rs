use aes::Aes256;
use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use cipher::{generic_array::GenericArray, BlockEncrypt, KeyInit};
use hmac::{Hmac, Mac};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

type HmacSha256 = Hmac<Sha256>;

pub const VIDEO_CHUNK_SIZE: usize = 128 * 1024;
pub const MAX_VIDEO_BYTES: usize = 209_715_200;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MediaKind {
    Image,
    Video,
    Audio,
    File,
}

impl MediaKind {
    pub fn v2_sid(self) -> &'static str {
        match self {
            Self::Image => "emi",
            Self::Video => "emv",
            Self::Audio => "ema",
            Self::File => "emf",
        }
    }
}

pub fn obs_upload_path(kind: MediaKind, v2: bool, is_square: bool, req_id: &str) -> String {
    if !v2 || is_square {
        let ns = if is_square { "g2" } else { "talk" };
        return format!("/r/{ns}/m/reqseq");
    }
    format!("/r/talk/{}/reqid-{req_id}", kind.v2_sid())
}

pub fn obs_preview_path(kind: MediaKind, oid: &str, v2: bool) -> Option<String> {
    match kind {
        MediaKind::Image | MediaKind::Video => {
            if v2 {
                Some(format!("/r/talk/{}/{oid}__ud-preview", kind.v2_sid()))
            } else {
                Some(format!("/r/talk/m/{oid}/preview.500x500?q=70"))
            }
        }
        MediaKind::Audio | MediaKind::File => None,
    }
}

pub fn obs_copy_payload(src_oid: &str, src_sid: &str, dst_oid: &str, dst_sid: &str) -> Value {
    json!({
        "src": { "oid": src_oid, "sid": src_sid },
        "dst": { "oid": dst_oid, "sid": dst_sid },
        "options": { "commonHeaders": ["x-real-ip"] }
    })
}

pub fn derive_media_key_material(secret: &[u8; 32]) -> String {
    BASE64.encode(secret)
}

pub fn hkdf_sha256(ikm: &[u8], salt: &[u8], info: &[u8], length: usize) -> Vec<u8> {
    let actual_salt = if salt.is_empty() { &[0u8; 32] } else { salt };
    let mut extract = <HmacSha256 as Mac>::new_from_slice(actual_salt).unwrap();
    extract.update(ikm);
    let prk = extract.finalize().into_bytes();

    let mut okm = Vec::with_capacity(length);
    let mut prev: Vec<u8> = Vec::new();
    let mut counter: u8 = 1;
    while okm.len() < length {
        let mut expand = <HmacSha256 as Mac>::new_from_slice(&prk).unwrap();
        expand.update(&prev);
        expand.update(info);
        expand.update(&[counter]);
        let block = expand.finalize().into_bytes();
        prev = block.to_vec();
        okm.extend_from_slice(&block);
        counter = counter.wrapping_add(1);
    }
    okm.truncate(length);
    okm
}

fn derive_file_encryption_keys(km_b64: &str) -> Result<([u8; 32], [u8; 32], [u8; 12]), String> {
    let ikm = BASE64
        .decode(km_b64)
        .map_err(|e| format!("invalid keyMaterial base64: {e}"))?;
    let okm = hkdf_sha256(&ikm, b"", b"FileEncryption", 76);
    let mut enc = [0u8; 32];
    let mut mac = [0u8; 32];
    let mut nonce = [0u8; 12];
    enc.copy_from_slice(&okm[0..32]);
    mac.copy_from_slice(&okm[32..64]);
    nonce.copy_from_slice(&okm[64..76]);
    Ok((enc, mac, nonce))
}

fn aes256_ctr_apply(key: &[u8; 32], nonce: &[u8; 12], data: &[u8]) -> Vec<u8> {
    let cipher = Aes256::new(GenericArray::from_slice(key));
    let mut ctr = [0u8; 16];
    ctr[0..12].copy_from_slice(nonce);
    let mut out = Vec::with_capacity(data.len());
    for chunk in data.chunks(16) {
        let mut block = *GenericArray::from_slice(&ctr);
        cipher.encrypt_block(&mut block);
        for i in 0..chunk.len() {
            out.push(chunk[i] ^ block[i]);
        }
        let next = u128::from_be_bytes(ctr).wrapping_add(1);
        ctr = next.to_be_bytes();
    }
    out
}

pub fn chunk_hashes_sha256(ciphertext: &[u8]) -> Vec<[u8; 32]> {
    ciphertext
        .chunks(VIDEO_CHUNK_SIZE)
        .map(|chunk| {
            let mut h = Sha256::new();
            h.update(chunk);
            let digest = h.finalize();
            let mut arr = [0u8; 32];
            arr.copy_from_slice(&digest);
            arr
        })
        .collect()
}

pub fn android_chunk_hashes(blob: &[u8]) -> Vec<u8> {
    if blob.len() < 32 {
        return Vec::new();
    }
    let ct = &blob[..blob.len() - 32];
    let mut out = Vec::new();
    for h in chunk_hashes_sha256(ct) {
        out.extend_from_slice(&h);
    }
    out
}

fn hmac_sha256_tag(mac_key: &[u8; 32], signed: &[u8]) -> [u8; 32] {
    let mut mac = <HmacSha256 as Mac>::new_from_slice(mac_key).unwrap();
    mac.update(signed);
    let digest = mac.finalize().into_bytes();
    let mut tag = [0u8; 32];
    tag.copy_from_slice(&digest);
    tag
}

pub fn encrypt_media_v2(data: &[u8], km_b64: &str, is_video: bool) -> Result<Vec<u8>, String> {
    let (enc, mac, nonce) = derive_file_encryption_keys(km_b64)?;
    let ct = aes256_ctr_apply(&enc, &nonce, data);
    let tag = if is_video {
        let mut hashes = Vec::new();
        for h in chunk_hashes_sha256(&ct) {
            hashes.extend_from_slice(&h);
        }
        hmac_sha256_tag(&mac, &hashes)
    } else {
        hmac_sha256_tag(&mac, &ct)
    };
    let mut out = Vec::with_capacity(ct.len() + 32);
    out.extend_from_slice(&ct);
    out.extend_from_slice(&tag);
    Ok(out)
}

pub fn decrypt_media_v2(blob: &[u8], km_b64: &str, is_video: bool) -> Result<Vec<u8>, String> {
    let (enc, mac, nonce) = derive_file_encryption_keys(km_b64)?;
    if blob.len() < 32 {
        return Err("media blob too short".to_string());
    }
    let (ct, tag) = blob.split_at(blob.len() - 32);
    let expected = if is_video {
        let mut hashes = Vec::new();
        for h in chunk_hashes_sha256(ct) {
            hashes.extend_from_slice(&h);
        }
        hmac_sha256_tag(&mac, &hashes)
    } else {
        hmac_sha256_tag(&mac, ct)
    };
    let mut diff = 0u8;
    for i in 0..32 {
        diff |= expected[i] ^ tag[i];
    }
    if diff != 0 {
        return Err("E2EE_HMAC_NOT_MATCHED: media integrity check failed".to_string());
    }
    Ok(aes256_ctr_apply(&enc, &nonce, ct))
}
