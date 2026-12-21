use aes::Aes256;
use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use ctr::cipher::{KeyIvInit, StreamCipher};
use hkdf::Hkdf;
use hmac::{Hmac, Mac};
use sha2::{Digest, Sha256};

pub const CHUNK: usize = 128 * 1024;

type HmacSha256 = Hmac<Sha256>;
type Aes256Ctr = ctr::Ctr128BE<Aes256>;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum MediaCryptoError {
    #[error("invalid keyMaterial base64")]
    KeyMaterial,
    #[error("media blob too short")]
    TooShort,
    #[error("E2EE_HMAC_NOT_MATCHED: media integrity check failed")]
    HmacMismatch,
}

struct Keys {
    enc: [u8; 32],
    mac: [u8; 32],
    iv: [u8; 16],
}

fn keys(km_b64: &str) -> Result<Keys, MediaCryptoError> {
    let ikm = BASE64
        .decode(km_b64)
        .map_err(|_| MediaCryptoError::KeyMaterial)?;
    let mut okm = [0u8; 76];
    Hkdf::<Sha256>::new(Some(b""), &ikm)
        .expand(b"FileEncryption", &mut okm)
        .expect("76 bytes is a valid HKDF length");
    let mut k = Keys {
        enc: [0; 32],
        mac: [0; 32],
        iv: [0; 16],
    };
    k.enc.copy_from_slice(&okm[..32]);
    k.mac.copy_from_slice(&okm[32..64]);
    k.iv[..12].copy_from_slice(&okm[64..]);
    Ok(k)
}

pub fn chunk_hashes(ct: &[u8]) -> Vec<u8> {
    ct.chunks(CHUNK).flat_map(Sha256::digest).collect()
}

fn tag(k: &Keys, ct: &[u8], is_video: bool) -> HmacSha256 {
    let mut mac = HmacSha256::new_from_slice(&k.mac).expect("any key length");
    if is_video {
        mac.update(&chunk_hashes(ct));
    } else {
        mac.update(ct);
    }
    mac
}

pub fn encrypt_media(
    data: &[u8],
    km_b64: &str,
    is_video: bool,
) -> Result<Vec<u8>, MediaCryptoError> {
    let k = keys(km_b64)?;
    let mut ct = data.to_vec();
    Aes256Ctr::new(&k.enc.into(), &k.iv.into()).apply_keystream(&mut ct);
    let t = tag(&k, &ct, is_video).finalize().into_bytes();
    ct.extend_from_slice(&t);
    Ok(ct)
}

pub fn decrypt_media(
    blob: &[u8],
    km_b64: &str,
    is_video: bool,
) -> Result<Vec<u8>, MediaCryptoError> {
    let k = keys(km_b64)?;
    if blob.len() < 32 {
        return Err(MediaCryptoError::TooShort);
    }
    let (ct, t) = blob.split_at(blob.len() - 32);
    tag(&k, ct, is_video)
        .verify_slice(t)
        .map_err(|_| MediaCryptoError::HmacMismatch)?;
    let mut out = ct.to_vec();
    Aes256Ctr::new(&k.enc.into(), &k.iv.into()).apply_keystream(&mut out);
    Ok(out)
}
