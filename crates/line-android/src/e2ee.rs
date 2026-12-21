//! Letter Sealing (E2EE) primitives and Android state policy.
//!
//! Mirrors `src/native/e2ee.py` and `src/android/e2ee.py`.
//! Uses only cached offline crates (`aes`, `cipher`, `sha2`, `hmac`) plus pure-Rust
//! X25519 (RFC 7748) and AES-256-GCM (NIST SP 800-38D).

use aes::Aes256;
use cipher::{generic_array::GenericArray, BlockDecrypt, BlockEncrypt, KeyInit};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use thiserror::Error;

pub const KEY_VERSION: i32 = 1;
pub const DEFAULT_SPEC_VERSION: i32 = 2;
pub const E2EE_INVALID_ARGUMENT: i64 = 85;
pub const NOT_FOUND: i64 = 5;
pub const INVALID_MID: i64 = 9;
pub const UNRESOLVABLE_KEY_CODES: &[i64] = &[E2EE_INVALID_ARGUMENT, NOT_FOUND, INVALID_MID];
pub const RETRY_PLAIN_CODES: &[i64] = &[98, 100];

pub const MY_KEY_MISSING: &str = "MY_KEY_MISSING";
pub const CREATOR_KEY_UNAVAILABLE: &str = "CREATOR_KEY_UNAVAILABLE";
pub const SHARED_KEY_UNDECRYPTABLE: &str = "SHARED_KEY_UNDECRYPTABLE";

#[derive(Debug, Error, PartialEq, Eq)]
pub enum E2eeError {
    #[error("{0}")]
    Error(String),
    #[error("unresolvable key: {0}")]
    UnresolvableKey(String),
    #[error("own key missing: {0}")]
    OwnKeyMissing(String),
    #[error("V1 message MAC mismatch")]
    V1MacMismatch,
    #[error("V2 message authentication failed")]
    V2AuthFailed,
    #[error("invalid PKCS7 padding")]
    InvalidPadding,
    #[error("group shared key did not unwrap to a 32-byte key")]
    InvalidGroupKeyLength,
}

pub fn sha256(parts: &[&[u8]]) -> [u8; 32] {
    let mut h = Sha256::new();
    for p in parts {
        h.update(p);
    }
    let out = h.finalize();
    let mut arr = [0u8; 32];
    arr.copy_from_slice(&out);
    arr
}

pub fn fold(h: &[u8; 32]) -> [u8; 16] {
    let mut out = [0u8; 16];
    for i in 0..16 {
        out[i] = h[i] ^ h[i + 16];
    }
    out
}

pub fn be4(n: i32) -> [u8; 4] {
    n.to_be_bytes()
}

// ── AES-256-ECB / CBC (PKCS7) ──

fn aes256_encrypt_block(key: &[u8; 32], block: &[u8; 16]) -> [u8; 16] {
    let cipher = Aes256::new(GenericArray::from_slice(key));
    let mut out = *GenericArray::from_slice(block);
    cipher.encrypt_block(&mut out);
    let mut arr = [0u8; 16];
    arr.copy_from_slice(&out);
    arr
}

fn aes256_decrypt_block(key: &[u8; 32], block: &[u8; 16]) -> [u8; 16] {
    let cipher = Aes256::new(GenericArray::from_slice(key));
    let mut out = *GenericArray::from_slice(block);
    cipher.decrypt_block(&mut out);
    let mut arr = [0u8; 16];
    arr.copy_from_slice(&out);
    arr
}

pub fn aes256_cbc_encrypt(key: &[u8; 32], iv: &[u8; 16], data: &[u8]) -> Vec<u8> {
    let pad_len = 16 - (data.len() % 16);
    let mut buf = Vec::with_capacity(data.len() + pad_len);
    buf.extend_from_slice(data);
    buf.resize(data.len() + pad_len, pad_len as u8);

    let mut prev = *iv;
    let mut out = Vec::with_capacity(buf.len());
    for chunk in buf.chunks_exact(16) {
        let mut block = [0u8; 16];
        for i in 0..16 {
            block[i] = chunk[i] ^ prev[i];
        }
        let enc = aes256_encrypt_block(key, &block);
        out.extend_from_slice(&enc);
        prev = enc;
    }
    out
}

pub fn aes256_cbc_decrypt(key: &[u8; 32], iv: &[u8; 16], ct: &[u8]) -> Result<Vec<u8>, E2eeError> {
    if ct.is_empty() || ct.len() % 16 != 0 {
        return Err(E2eeError::InvalidPadding);
    }
    let mut prev = *iv;
    let mut out = Vec::with_capacity(ct.len());
    for chunk in ct.chunks_exact(16) {
        let mut block = [0u8; 16];
        block.copy_from_slice(chunk);
        let dec = aes256_decrypt_block(key, &block);
        for i in 0..16 {
            out.push(dec[i] ^ prev[i]);
        }
        prev = block;
    }
    let pad = *out.last().ok_or(E2eeError::InvalidPadding)? as usize;
    if pad == 0 || pad > 16 || pad > out.len() {
        return Err(E2eeError::InvalidPadding);
    }
    if !out[out.len() - pad..].iter().all(|&b| b as usize == pad) {
        return Err(E2eeError::InvalidPadding);
    }
    out.truncate(out.len() - pad);
    Ok(out)
}

// ── AES-256-GCM (NIST SP 800-38D, 12-byte nonce, 16-byte tag) ──

fn gf128_mul(mut x: u128, y: u128) -> u128 {
    // Polynomial x^128 + x^7 + x^2 + x + 1 in big-endian bit order.
    const R: u128 = 0xE100_0000_0000_0000_0000_0000_0000_0000;
    let mut z: u128 = 0;
    for i in 0..128 {
        if (y >> (127 - i)) & 1 == 1 {
            z ^= x;
        }
        let lsb = x & 1;
        x >>= 1;
        if lsb == 1 {
            x ^= R;
        }
    }
    z
}

fn ghash(h: u128, aad: &[u8], ct: &[u8]) -> [u8; 16] {
    let mut y: u128 = 0;
    let feed = |state: &mut u128, data: &[u8]| {
        for chunk in data.chunks(16) {
            let mut blk = [0u8; 16];
            blk[..chunk.len()].copy_from_slice(chunk);
            *state ^= u128::from_be_bytes(blk);
            *state = gf128_mul(*state, h);
        }
    };
    feed(&mut y, aad);
    feed(&mut y, ct);
    let mut lens = [0u8; 16];
    lens[0..8].copy_from_slice(&((aad.len() as u64) * 8).to_be_bytes());
    lens[8..16].copy_from_slice(&((ct.len() as u64) * 8).to_be_bytes());
    y ^= u128::from_be_bytes(lens);
    y = gf128_mul(y, h);
    y.to_be_bytes()
}

fn inc32(counter: &mut [u8; 16]) {
    let c = u32::from_be_bytes([counter[12], counter[13], counter[14], counter[15]]);
    counter[12..16].copy_from_slice(&c.wrapping_add(1).to_be_bytes());
}

fn gcm_j0(nonce: &[u8; 12]) -> [u8; 16] {
    let mut j0 = [0u8; 16];
    j0[0..12].copy_from_slice(nonce);
    j0[15] = 1;
    j0
}

pub fn aes256_gcm_encrypt(
    key: &[u8; 32],
    nonce: &[u8; 12],
    aad: &[u8],
    plaintext: &[u8],
) -> Vec<u8> {
    let h = u128::from_be_bytes(aes256_encrypt_block(key, &[0u8; 16]));
    let j0 = gcm_j0(nonce);
    let mut ctr = j0;
    let mut out = Vec::with_capacity(plaintext.len() + 16);
    for chunk in plaintext.chunks(16) {
        inc32(&mut ctr);
        let ks = aes256_encrypt_block(key, &ctr);
        for i in 0..chunk.len() {
            out.push(chunk[i] ^ ks[i]);
        }
    }
    let s = ghash(h, aad, &out);
    let ej0 = aes256_encrypt_block(key, &j0);
    for i in 0..16 {
        out.push(s[i] ^ ej0[i]);
    }
    out
}

pub fn aes256_gcm_decrypt(
    key: &[u8; 32],
    nonce: &[u8; 12],
    aad: &[u8],
    ct_and_tag: &[u8],
) -> Result<Vec<u8>, E2eeError> {
    if ct_and_tag.len() < 16 {
        return Err(E2eeError::V2AuthFailed);
    }
    let (ct, tag) = ct_and_tag.split_at(ct_and_tag.len() - 16);
    let h = u128::from_be_bytes(aes256_encrypt_block(key, &[0u8; 16]));
    let j0 = gcm_j0(nonce);
    let s = ghash(h, aad, ct);
    let ej0 = aes256_encrypt_block(key, &j0);
    let mut diff = 0u8;
    for i in 0..16 {
        diff |= (s[i] ^ ej0[i]) ^ tag[i];
    }
    if diff != 0 {
        return Err(E2eeError::V2AuthFailed);
    }
    let mut ctr = j0;
    let mut out = Vec::with_capacity(ct.len());
    for chunk in ct.chunks(16) {
        inc32(&mut ctr);
        let ks = aes256_encrypt_block(key, &ctr);
        for i in 0..chunk.len() {
            out.push(chunk[i] ^ ks[i]);
        }
    }
    Ok(out)
}

// ── Pure-Rust X25519 (RFC 7748, TweetNaCl 16-limb GF(2^255-19)) ──

type Gf = [i64; 16];

const GF_ZERO: Gf = [0; 16];
const GF_ONE: Gf = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
const GF_121665: Gf = [0xDB41, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];

fn gf_car(o: &mut Gf) {
    for i in 0..16 {
        o[i] += 1 << 16;
        let c = o[i] >> 16;
        o[(i + 1) * usize::from(i < 15)] += c - 1 + 37 * (c - 1) * i64::from(i == 15);
        o[i] -= c << 16;
    }
}

fn gf_sel(p: &mut Gf, q: &mut Gf, b: i64) {
    let c = !(b - 1);
    for i in 0..16 {
        let t = c & (p[i] ^ q[i]);
        p[i] ^= t;
        q[i] ^= t;
    }
}

fn gf_unpack(n: &[u8; 32]) -> Gf {
    let mut o = GF_ZERO;
    for i in 0..16 {
        o[i] = (n[2 * i] as i64) + ((n[2 * i + 1] as i64) << 8);
    }
    o[15] &= 0x7FFF;
    o
}

fn gf_pack(n: &Gf) -> [u8; 32] {
    let mut t = *n;
    gf_car(&mut t);
    gf_car(&mut t);
    gf_car(&mut t);
    let mut m = GF_ZERO;
    for _ in 0..2 {
        m[0] = t[0] - 0xFFED;
        for i in 1..15 {
            m[i] = t[i] - 0xFFFF - ((m[i - 1] >> 16) & 1);
            m[i - 1] &= 0xFFFF;
        }
        m[15] = t[15] - 0x7FFF - ((m[14] >> 16) & 1);
        let b = (m[15] >> 16) & 1;
        m[14] &= 0xFFFF;
        gf_sel(&mut t, &mut m, 1 - b);
    }
    let mut o = [0u8; 32];
    for i in 0..16 {
        o[2 * i] = (t[i] & 0xFF) as u8;
        o[2 * i + 1] = ((t[i] >> 8) & 0xFF) as u8;
    }
    o
}

fn gf_add(a: &Gf, b: &Gf) -> Gf {
    let mut o = GF_ZERO;
    for i in 0..16 {
        o[i] = a[i] + b[i];
    }
    o
}

fn gf_sub(a: &Gf, b: &Gf) -> Gf {
    let mut o = GF_ZERO;
    for i in 0..16 {
        o[i] = a[i] - b[i];
    }
    o
}

fn gf_mul(a: &Gf, b: &Gf) -> Gf {
    let mut t = [0i64; 31];
    for i in 0..16 {
        for j in 0..16 {
            t[i + j] += a[i] * b[j];
        }
    }
    for i in 0..15 {
        t[i] += 38 * t[i + 16];
    }
    let mut o = GF_ZERO;
    o.copy_from_slice(&t[0..16]);
    gf_car(&mut o);
    gf_car(&mut o);
    o
}

fn gf_sq(a: &Gf) -> Gf {
    gf_mul(a, a)
}

fn gf_inv(i: &Gf) -> Gf {
    let mut c = *i;
    for a in (0..=253).rev() {
        c = gf_sq(&c);
        if a != 2 && a != 4 {
            c = gf_mul(&c, i);
        }
    }
    c
}

pub fn x25519(scalar: &[u8; 32], u: &[u8; 32]) -> [u8; 32] {
    let mut k = *scalar;
    k[0] &= 248;
    k[31] = (k[31] & 127) | 64;
    let x_1 = gf_unpack(u);
    let mut x_2 = GF_ONE;
    let mut z_2 = GF_ZERO;
    let mut x_3 = x_1;
    let mut z_3 = GF_ONE;
    let mut swap = 0i64;
    for t in (0..=254).rev() {
        let k_t = ((k[t >> 3] >> (t & 7)) & 1) as i64;
        swap ^= k_t;
        gf_sel(&mut x_2, &mut x_3, swap);
        gf_sel(&mut z_2, &mut z_3, swap);
        swap = k_t;
        let a = gf_add(&x_2, &z_2);
        let aa = gf_sq(&a);
        let b = gf_sub(&x_2, &z_2);
        let bb = gf_sq(&b);
        let e = gf_sub(&aa, &bb);
        let c = gf_add(&x_3, &z_3);
        let d = gf_sub(&x_3, &z_3);
        let da = gf_mul(&d, &a);
        let cb = gf_mul(&c, &b);
        x_3 = gf_sq(&gf_add(&da, &cb));
        z_3 = gf_mul(&x_1, &gf_sq(&gf_sub(&da, &cb)));
        x_2 = gf_mul(&aa, &bb);
        z_2 = gf_mul(&e, &gf_add(&aa, &gf_mul(&GF_121665, &e)));
    }
    gf_sel(&mut x_2, &mut x_3, swap);
    gf_sel(&mut z_2, &mut z_3, swap);
    gf_pack(&gf_mul(&x_2, &gf_inv(&z_2)))
}

pub fn public_of(private: &[u8; 32]) -> [u8; 32] {
    let mut base = [0u8; 32];
    base[0] = 9;
    x25519(private, &base)
}

pub fn shared_secret(private: &[u8; 32], peer_public: &[u8; 32]) -> [u8; 32] {
    x25519(private, peer_public)
}

// ── LINE Letter Sealing operations ──

pub fn wrap_group_key(shared: &[u8; 32], group_private: &[u8; 32]) -> Vec<u8> {
    let key = sha256(&[shared, b"Key"]);
    let iv = fold(&sha256(&[shared, b"IV"]));
    aes256_cbc_encrypt(&key, &iv, group_private)
}

pub fn unwrap_group_key(shared: &[u8; 32], wrapped: &[u8]) -> Result<[u8; 32], E2eeError> {
    let key = sha256(&[shared, b"Key"]);
    let iv = fold(&sha256(&[shared, b"IV"]));
    let priv_bytes = aes256_cbc_decrypt(&key, &iv, wrapped)?;
    if priv_bytes.len() != 32 {
        return Err(E2eeError::InvalidGroupKeyLength);
    }
    let mut out = [0u8; 32];
    out.copy_from_slice(&priv_bytes);
    Ok(out)
}

pub fn encrypt_v1(shared: &[u8; 32], plaintext: &[u8], salt: &[u8]) -> (Vec<u8>, Vec<u8>, [u8; 16]) {
    let key = sha256(&[shared, salt, b"Key"]);
    let iv = fold(&sha256(&[shared, salt, b"IV"]));
    let ct = aes256_cbc_encrypt(&key, &iv, plaintext);
    let mac = aes256_encrypt_block(&key, &fold(&sha256(&[&ct])));
    (salt.to_vec(), ct, mac)
}

pub fn decrypt_v1(
    shared: &[u8; 32],
    salt: &[u8],
    ct: &[u8],
    mac: &[u8; 16],
) -> Result<Vec<u8>, E2eeError> {
    let key = sha256(&[shared, salt, b"Key"]);
    let iv = fold(&sha256(&[shared, salt, b"IV"]));
    let expected = aes256_encrypt_block(&key, &fold(&sha256(&[ct])));
    if expected != *mac {
        return Err(E2eeError::V1MacMismatch);
    }
    aes256_cbc_decrypt(&key, &iv, ct)
}

pub fn v2_aad(
    to: &str,
    from: &str,
    sender_key_id: i32,
    receiver_key_id: i32,
    content_type: i32,
) -> Vec<u8> {
    let mut out = Vec::with_capacity(to.len() + from.len() + 16);
    out.extend_from_slice(to.as_bytes());
    out.extend_from_slice(from.as_bytes());
    out.extend_from_slice(&be4(sender_key_id));
    out.extend_from_slice(&be4(receiver_key_id));
    out.extend_from_slice(&be4(2));
    out.extend_from_slice(&be4(content_type));
    out
}

pub fn encrypt_v2(
    shared: &[u8; 32],
    plaintext: &[u8],
    aad: &[u8],
    salt: &[u8],
    nonce: &[u8; 12],
) -> (Vec<u8>, Vec<u8>, [u8; 12]) {
    let key = sha256(&[shared, salt, b"Key"]);
    let ct = aes256_gcm_encrypt(&key, nonce, aad, plaintext);
    (salt.to_vec(), ct, *nonce)
}

pub fn decrypt_v2(
    shared: &[u8; 32],
    salt: &[u8],
    ct_and_tag: &[u8],
    nonce: &[u8; 12],
    aad: &[u8],
) -> Result<Vec<u8>, E2eeError> {
    let key = sha256(&[shared, salt, b"Key"]);
    aes256_gcm_decrypt(&key, nonce, aad, ct_and_tag)
}

// ── Android E2EE policy / negative caches (`lh8.h0`, `lh8.t`, `lh8.r`) ──

#[derive(Debug, Clone, Default)]
pub struct AndroidE2eeState {
    pub own_key_dropped: bool,
    pub my_keys: BTreeMap<i32, [u8; 32]>,
    pub public_keys: BTreeMap<String, BTreeMap<i32, [u8; 32]>>,
    pub group_keys: BTreeMap<String, BTreeMap<i32, [u8; 32]>>,
    pub bad_public: BTreeSet<(String, i32)>,
    pub bad_group: BTreeMap<(String, i32), String>,
}

impl AndroidE2eeState {
    pub fn new() -> Self {
        Self::default()
    }

    /// `h0.a()`: tablet never registers a new own key; clear unresolvable caches.
    pub fn drop_own_key(&mut self) {
        self.own_key_dropped = true;
        self.bad_public.clear();
        self.bad_group.clear();
    }

    pub fn mark_public_unresolvable(&mut self, mid: &str, key_id: i32, code: i64) {
        if UNRESOLVABLE_KEY_CODES.contains(&code) {
            self.bad_public.insert((mid.to_string(), key_id));
        }
    }

    pub fn is_public_unresolvable(&self, mid: &str, key_id: i32) -> bool {
        self.bad_public.contains(&(mid.to_string(), key_id))
    }

    pub fn latest_my_key_id(&self) -> Option<i32> {
        self.my_keys.keys().next_back().copied()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rfc7748_x25519_vector() {
        let scalar: [u8; 32] = [
            0xa5, 0x46, 0xe3, 0x6b, 0xf0, 0x52, 0x7c, 0x9d, 0x3b, 0x16, 0x15, 0x4b, 0x82, 0x46,
            0x5e, 0xdd, 0x62, 0x14, 0x4c, 0x0a, 0xc1, 0xfc, 0x5a, 0x18, 0x50, 0x6a, 0x22, 0x44,
            0xba, 0x44, 0x9a, 0xc4,
        ];
        let u: [u8; 32] = [
            0xe6, 0xdb, 0x68, 0x67, 0x58, 0x30, 0x30, 0xdb, 0x35, 0x94, 0xc1, 0xa4, 0x24, 0xb1,
            0x5f, 0x7c, 0x72, 0x66, 0x24, 0xec, 0x26, 0xb3, 0x35, 0x3b, 0x10, 0xa9, 0x03, 0xa6,
            0xd0, 0xab, 0x1c, 0x4c,
        ];
        let expected: [u8; 32] = [
            0xc3, 0xda, 0x55, 0x37, 0x9d, 0xe9, 0xc6, 0x90, 0x8e, 0x94, 0xea, 0x4d, 0xf2, 0x8d,
            0x08, 0x4f, 0x32, 0xec, 0xcf, 0x03, 0x49, 0x1c, 0x71, 0xf7, 0x54, 0xb4, 0x07, 0x55,
            0x77, 0xa2, 0x85, 0x52,
        ];
        assert_eq!(x25519(&scalar, &u), expected);
    }

    #[test]
    fn v1_v2_and_group_key_roundtrip() {
        let priv_a = [0x11u8; 32];
        let priv_b = [0x22u8; 32];
        let pub_a = public_of(&priv_a);
        let pub_b = public_of(&priv_b);
        let s1 = shared_secret(&priv_a, &pub_b);
        let s2 = shared_secret(&priv_b, &pub_a);
        assert_eq!(s1, s2);

        let pt = r#"{"text":"你好 Letter Sealing"}"#.as_bytes();
        let (salt1, ct1, mac1) = encrypt_v1(&s1, pt, &[1, 2, 3, 4, 5, 6, 7, 8]);
        assert_eq!(decrypt_v1(&s2, &salt1, &ct1, &mac1).unwrap(), pt);

        let aad = v2_aad("uB", "uA", 10, 20, 0);
        let nonce = [0, 0, 0, 0, 0, 0, 0, 1, 9, 8, 7, 6];
        let (salt2, ct2, n2) = encrypt_v2(&s1, pt, &aad, &[9u8; 16], &nonce);
        assert_eq!(decrypt_v2(&s2, &salt2, &ct2, &n2, &aad).unwrap(), pt);
        assert_eq!(
            decrypt_v2(&s2, &salt2, &ct2, &n2, b"wrong-aad"),
            Err(E2eeError::V2AuthFailed)
        );

        let gk = [0x33u8; 32];
        let wrapped = wrap_group_key(&s1, &gk);
        assert_eq!(unwrap_group_key(&s2, &wrapped).unwrap(), gk);
    }
}

pub fn random_bytes<const N: usize>() -> [u8; N] {
    let mut out = [0u8; N];
    fill_random(&mut out);
    out
}

#[cfg(windows)]
fn fill_random(buf: &mut [u8]) {
    #[link(name = "bcrypt")]
    extern "system" {
        fn BCryptGenRandom(
            h_algorithm: *mut core::ffi::c_void,
            pb_buffer: *mut u8,
            cb_buffer: u32,
            dw_flags: u32,
        ) -> i32;
    }
    const BCRYPT_USE_SYSTEM_PREFERRED_RNG: u32 = 0x0000_0002;
    let status = unsafe {
        BCryptGenRandom(
            core::ptr::null_mut(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status != 0 {
        panic!("BCryptGenRandom failed: {status}");
    }
}

#[cfg(not(windows))]
fn fill_random(buf: &mut [u8]) {
    use std::io::Read;
    let mut f = std::fs::File::open("/dev/urandom").expect("failed to open /dev/urandom");
    f.read_exact(buf).expect("failed to read /dev/urandom");
}

impl AndroidE2eeState {
    pub fn load_my_keys_file(&mut self, path: &std::path::Path, mid: &str) -> Result<usize, E2eeError> {
        use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
        if !path.exists() {
            return Ok(0);
        }
        let raw = std::fs::read_to_string(path).map_err(|e| E2eeError::Error(e.to_string()))?;
        let data: serde_json::Value =
            serde_json::from_str(&raw).map_err(|e| E2eeError::Error(e.to_string()))?;
        let Some(map) = data.get(mid).and_then(|v| v.as_object()) else {
            return Ok(0);
        };
        let mut count = 0usize;
        for (k, v) in map {
            let Ok(kid) = k.parse::<i32>() else {
                continue;
            };
            let Some(b64) = v.get("privateKey").and_then(|p| p.as_str()) else {
                continue;
            };
            let Ok(bytes) = BASE64.decode(b64) else {
                continue;
            };
            if bytes.len() == 32 {
                let mut arr = [0u8; 32];
                arr.copy_from_slice(&bytes);
                self.my_keys.insert(kid, arr);
                count += 1;
            }
        }
        Ok(count)
    }
}
