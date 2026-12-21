use aes::cipher::{
    block_padding::Pkcs7, BlockDecryptMut, BlockEncrypt, BlockEncryptMut, KeyInit, KeyIvInit,
};
use aes::Aes256;
use aes_gcm::aead::{Aead, Payload};
use aes_gcm::{Aes256Gcm, Nonce};
use sha2::{Digest, Sha256};
use x25519_dalek::{PublicKey, StaticSecret};

use super::E2eeError;

type CbcEnc = cbc::Encryptor<Aes256>;
type CbcDec = cbc::Decryptor<Aes256>;

pub fn sha(parts: &[&[u8]]) -> [u8; 32] {
    let mut h = Sha256::new();
    for p in parts {
        h.update(p);
    }
    h.finalize().into()
}

pub fn fold(h: &[u8; 32]) -> [u8; 16] {
    std::array::from_fn(|i| h[i] ^ h[i + 16])
}

pub fn be4(n: i32) -> [u8; 4] {
    n.to_be_bytes()
}

pub fn random<const N: usize>() -> [u8; N] {
    let mut out = [0; N];
    getrandom::fill(&mut out).expect("OS random source");
    out
}

fn key32(bytes: &[u8], what: &str) -> Result<[u8; 32], E2eeError> {
    bytes
        .try_into()
        .map_err(|_| E2eeError::Failed(format!("An X25519 {what} key is 32 bytes long")))
}

pub fn public_of(private: &[u8]) -> Result<[u8; 32], E2eeError> {
    Ok(PublicKey::from(&StaticSecret::from(key32(private, "private")?)).to_bytes())
}

pub fn generate_key() -> ([u8; 32], [u8; 32]) {
    let mut private: [u8; 32] = random();
    private[0] &= 248;
    private[31] = (private[31] & 127) | 64;
    let public = PublicKey::from(&StaticSecret::from(private)).to_bytes();
    (private, public)
}

pub fn shared_secret(private: &[u8], peer_public: &[u8]) -> Result<[u8; 32], E2eeError> {
    let secret = StaticSecret::from(key32(private, "private")?);
    let shared = secret.diffie_hellman(&PublicKey::from(key32(peer_public, "public")?));
    if !shared.was_contributory() {
        return Err(E2eeError::Failed("Error computing shared key.".into()));
    }
    Ok(shared.to_bytes())
}

pub fn cbc_encrypt(key: &[u8; 32], iv: &[u8; 16], data: &[u8]) -> Vec<u8> {
    CbcEnc::new(key.into(), iv.into()).encrypt_padded_vec_mut::<Pkcs7>(data)
}

pub fn cbc_decrypt(key: &[u8; 32], iv: &[u8; 16], data: &[u8]) -> Result<Vec<u8>, E2eeError> {
    if !data.len().is_multiple_of(16) {
        return Err(E2eeError::Failed(
            "The length of the provided data is not a multiple of the block length.".into(),
        ));
    }
    CbcDec::new(key.into(), iv.into())
        .decrypt_padded_vec_mut::<Pkcs7>(data)
        .map_err(|_| E2eeError::Failed("Invalid padding bytes.".into()))
}

fn ecb_block(key: &[u8; 32], block: [u8; 16]) -> [u8; 16] {
    let mut b = block.into();
    Aes256::new(key.into()).encrypt_block(&mut b);
    b.into()
}

fn channel_key_iv(shared: &[u8], salt: &[u8]) -> ([u8; 32], [u8; 16]) {
    (
        sha(&[shared, salt, b"Key"]),
        fold(&sha(&[shared, salt, b"IV"])),
    )
}

pub fn wrap_group_key(shared: &[u8], group_private: &[u8]) -> Vec<u8> {
    let (key, iv) = channel_key_iv(shared, b"");
    cbc_encrypt(&key, &iv, group_private)
}

pub fn unwrap_group_key(shared: &[u8], wrapped: &[u8]) -> Result<[u8; 32], E2eeError> {
    let (key, iv) = channel_key_iv(shared, b"");
    cbc_decrypt(&key, &iv, wrapped)?
        .try_into()
        .map_err(|_| E2eeError::Failed("group shared key did not unwrap to a 32-byte key".into()))
}

fn v1_mac(key: &[u8; 32], ct: &[u8]) -> [u8; 16] {
    ecb_block(key, fold(&sha(&[ct])))
}

pub fn encrypt_v1(shared: &[u8], plaintext: &[u8], salt: &[u8; 8]) -> (Vec<u8>, [u8; 16]) {
    let (key, iv) = channel_key_iv(shared, salt);
    let ct = cbc_encrypt(&key, &iv, plaintext);
    let mac = v1_mac(&key, &ct);
    (ct, mac)
}

pub fn decrypt_v1(shared: &[u8], salt: &[u8], ct: &[u8], mac: &[u8]) -> Result<Vec<u8>, E2eeError> {
    let (key, iv) = channel_key_iv(shared, salt);
    if v1_mac(&key, ct) != mac {
        return Err(E2eeError::Failed("V1 message MAC mismatch".into()));
    }
    cbc_decrypt(&key, &iv, ct)
}

pub fn v2_aad(
    to: &str,
    from: &str,
    sender_key_id: i32,
    receiver_key_id: i32,
    content_type: i32,
) -> Vec<u8> {
    [
        to.as_bytes(),
        from.as_bytes(),
        &be4(sender_key_id),
        &be4(receiver_key_id),
        &be4(2),
        &be4(content_type),
    ]
    .concat()
}

pub fn v2_nonce(sequence: i64, tail: [u8; 4]) -> [u8; 12] {
    let mut n = [0; 12];
    n[..8].copy_from_slice(&sequence.to_be_bytes());
    n[8..].copy_from_slice(&tail);
    n
}

fn gcm(shared: &[u8], salt: &[u8]) -> Aes256Gcm {
    Aes256Gcm::new(&sha(&[shared, salt, b"Key"]).into())
}

pub fn encrypt_v2(
    shared: &[u8],
    plaintext: &[u8],
    aad: &[u8],
    salt: &[u8; 16],
    nonce: &[u8; 12],
) -> Vec<u8> {
    gcm(shared, salt)
        .encrypt(
            Nonce::from_slice(nonce),
            Payload {
                msg: plaintext,
                aad,
            },
        )
        .expect("AES-GCM encryption")
}

pub fn decrypt_v2(
    shared: &[u8],
    salt: &[u8],
    ct: &[u8],
    nonce: &[u8],
    aad: &[u8],
) -> Result<Vec<u8>, E2eeError> {
    let failed = || E2eeError::Failed("V2 message authentication failed".into());
    if nonce.len() != 12 {
        return Err(failed());
    }
    gcm(shared, salt)
        .decrypt(Nonce::from_slice(nonce), Payload { msg: ct, aad })
        .map_err(|_| failed())
}
