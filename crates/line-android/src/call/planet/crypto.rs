use aes::cipher::{KeyIvInit, StreamCipher};
use aes::{Aes128, Aes256};
use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use hmac::{Hmac, Mac};
use p256::elliptic_curve::sec1::ToEncodedPoint;
use p256::{PublicKey, SecretKey};
use sha2::{Digest, Sha256, Sha512};

use super::super::Error;

type HmacSha256 = Hmac<Sha256>;
type HmacSha512 = Hmac<Sha512>;

#[derive(Clone)]
pub struct Keypair {
    pub private_key: [u8; 32],
    pub public_key: [u8; 33],
}

impl Keypair {
    pub fn generate() -> Self {
        loop {
            let mut raw = [0u8; 32];
            getrandom::fill(&mut raw).expect("OS random source");
            if let Ok(secret) = SecretKey::from_slice(&raw) {
                let point = secret.public_key().to_encoded_point(true);
                return Self {
                    private_key: raw,
                    public_key: point.as_bytes().try_into().expect("compressed point"),
                };
            }
        }
    }
}

#[derive(Clone)]
pub struct TransportKeys {
    pub enc_key: [u8; 16],
    pub ctr_base: [u8; 16],
    pub mac_key: [u8; 32],
    pub raw: [u8; 64],
}

pub fn decode_mp_key(b64: &str) -> Result<[u8; 33], Error> {
    let raw = STANDARD
        .decode(b64)
        .map_err(|_| Error::Protocol("mpkey is not base64".into()))?;
    let key: [u8; 33] = raw.as_slice().try_into().map_err(|_| {
        Error::Protocol(format!(
            "decodeMpKey: expected 33 bytes (P-256 compressed), got {}",
            raw.len()
        ))
    })?;
    if key[0] != 2 && key[0] != 3 {
        return Err(Error::Protocol(format!(
            "decodeMpKey: unexpected parity byte 0x{:x}, want 0x02/0x03",
            key[0]
        )));
    }
    Ok(key)
}

pub fn ecdh(private_key: &[u8; 32], peer: &[u8]) -> Result<[u8; 32], Error> {
    let secret = SecretKey::from_slice(private_key)
        .map_err(|_| Error::Protocol("invalid P-256 private key".into()))?;
    let peer = PublicKey::from_sec1_bytes(peer)
        .map_err(|_| Error::Protocol("invalid P-256 public key".into()))?;
    let shared = p256::ecdh::diffie_hellman(secret.to_nonzero_scalar(), peer.as_affine());
    Ok((*shared.raw_secret_bytes()).into())
}

macro_rules! kdf {
    ($name:ident, $mac:ty) => {
        pub fn $name(salt: &[u8], ikm: &[u8], info: &[u8], out_len: usize) -> Vec<u8> {
            let mut prk = <$mac>::new_from_slice(ikm).expect("any key length");
            prk.update(salt);
            let prk = prk.finalize().into_bytes();
            let mut out = Vec::with_capacity(out_len);
            let mut counter = 0u32;
            while out.len() < out_len {
                let mut block = <$mac>::new_from_slice(&prk).expect("any key length");
                block.update(info);
                block.update(&counter.to_be_bytes());
                let block = block.finalize().into_bytes();
                let n = block.len().min(out_len - out.len());
                out.extend_from_slice(&block[..n]);
                counter += 1;
            }
            out
        }
    };
}

kdf!(kdf_sha512, HmacSha512);
kdf!(kdf_sha256, HmacSha256);

pub fn stage1(ecdh_secret: &[u8; 32], ikm_pub: &[u8; 33], info_pub: &[u8; 33]) -> [u8; 64] {
    kdf_sha512(ecdh_secret, ikm_pub, info_pub, 64)
        .try_into()
        .expect("64 bytes")
}

pub fn stage2(stage1: &[u8; 64], seed: &[u8; 16], label: u16) -> TransportKeys {
    let raw: [u8; 64] = kdf_sha512(stage1, seed, &label.to_be_bytes(), 64)
        .try_into()
        .expect("64 bytes");
    TransportKeys {
        enc_key: raw[..16].try_into().expect("16 bytes"),
        ctr_base: raw[16..32].try_into().expect("16 bytes"),
        mac_key: raw[32..].try_into().expect("32 bytes"),
        raw,
    }
}

pub fn planet_ctr_iv(ctr_base: &[u8; 16], sequence: u16) -> [u8; 16] {
    let [hi, lo] = sequence.to_be_bytes();
    std::array::from_fn(|i| ctr_base[i] ^ if i % 2 == 0 { hi } else { lo })
}

pub fn aes_ctr(key: &[u8], iv: &[u8; 16], data: &[u8]) -> Vec<u8> {
    let mut out = data.to_vec();
    match key.len() {
        16 => ctr::Ctr128BE::<Aes128>::new(key.into(), iv.into()).apply_keystream(&mut out),
        32 => ctr::Ctr128BE::<Aes256>::new(key.into(), iv.into()).apply_keystream(&mut out),
        n => panic!("AES-CTR key must be 16 or 32 bytes, got {n}"),
    }
    out
}

pub fn hmac_tag(key: &[u8], data: &[u8]) -> [u8; 16] {
    let mut mac = HmacSha256::new_from_slice(key).expect("any key length");
    mac.update(data);
    mac.finalize().into_bytes()[..16]
        .try_into()
        .expect("16 bytes")
}

pub fn tag_equals(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0, |d, (x, y)| d | (x ^ y)) == 0
}

pub fn sha256(data: &[u8]) -> [u8; 32] {
    Sha256::digest(data).into()
}

pub fn derive_call_keys(
    mpkey: &[u8; 33],
    local: &Keypair,
    seed: &[u8; 16],
    send_label: u16,
    recv_label: u16,
) -> Result<(TransportKeys, TransportKeys), Error> {
    let secret = ecdh(&local.private_key, mpkey)?;
    let send = stage2(&stage1(&secret, mpkey, &local.public_key), seed, send_label);
    let recv = stage2(&stage1(&secret, &local.public_key, mpkey), seed, recv_label);
    Ok((send, recv))
}

pub struct MediaKeyParty<'a> {
    pub public_key: &'a [u8; 33],
    pub key_id: u32,
    pub nonce: &'a [u8; 16],
}

pub struct MediaKeying {
    pub local_peer_peer: [u8; 30],
    pub peer_local_local: [u8; 30],
    pub local_peer_local: [u8; 30],
    pub peer_local_peer: [u8; 30],
}

fn media_key_info(key_id: u32) -> [u8; 8] {
    let mut out = [0u8; 8];
    out[..4].copy_from_slice(&key_id.to_be_bytes());
    out
}

pub fn media_keying(
    private_key: &[u8; 32],
    local: &MediaKeyParty,
    peer: &MediaKeyParty,
) -> Result<MediaKeying, Error> {
    let secret = ecdh(private_key, peer.public_key)?;
    let local_peer = kdf_sha256(&secret, local.public_key, peer.public_key, 32);
    let peer_local = kdf_sha256(&secret, peer.public_key, local.public_key, 32);
    let derive = |stage: &[u8], party: &MediaKeyParty| -> [u8; 30] {
        kdf_sha256(stage, party.nonce, &media_key_info(party.key_id), 32)[..30]
            .try_into()
            .expect("30 bytes")
    };
    Ok(MediaKeying {
        local_peer_peer: derive(&local_peer, peer),
        peer_local_local: derive(&peer_local, local),
        local_peer_local: derive(&local_peer, local),
        peer_local_peer: derive(&peer_local, peer),
    })
}

pub fn stream_keying(base: &[u8; 30], stream: &str) -> [u8; 30] {
    let mut mac = HmacSha256::new_from_slice(stream.as_bytes()).expect("any key length");
    mac.update(base);
    mac.finalize().into_bytes()[..30]
        .try_into()
        .expect("30 bytes")
}

pub fn random_bytes<const N: usize>() -> [u8; N] {
    let mut out = [0u8; N];
    getrandom::fill(&mut out).expect("OS random source");
    out
}

pub fn random_u32() -> u32 {
    u32::from_le_bytes(random_bytes())
}

pub fn random_bit_length(min: u32, max: u32) -> u64 {
    let bits = min + random_u32() % (max - min + 1);
    let top = 1u64 << (bits - 1);
    top | (u64::from(random_u32()) & (top - 1))
}

pub fn random_between(min: u32, max: u32) -> u32 {
    min + random_u32() % (max - min + 1)
}

pub type MediaKeys = ([u8; 30], [u8; 30]);

pub fn derive_media_keys(
    keypair: &Keypair,
    local: &super::schema::OfferMaterial,
    peer: &super::schema::Offer,
) -> Result<Option<MediaKeys>, Error> {
    let (Some(public_key), Some(key_id), Some(nonce)) = (
        peer.media_pub_key
            .as_deref()
            .and_then(|k| <&[u8; 33]>::try_from(k).ok()),
        peer.media_key_id,
        peer.media_nonce
            .as_deref()
            .and_then(|n| <&[u8; 16]>::try_from(n).ok()),
    ) else {
        return Ok(None);
    };
    let keying = media_keying(
        &keypair.private_key,
        &MediaKeyParty {
            public_key: &local.media_pub_key,
            key_id: local.media_key_id,
            nonce: &local.media_nonce,
        },
        &MediaKeyParty {
            public_key,
            key_id,
            nonce,
        },
    )?;
    Ok(Some((
        stream_keying(&keying.peer_local_local, "AUDIO"),
        stream_keying(&keying.local_peer_peer, "AUDIO"),
    )))
}
