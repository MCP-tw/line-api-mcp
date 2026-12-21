use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_android::call::planet::crypto::{
    aes_ctr, decode_mp_key, derive_call_keys, derive_media_keys, ecdh, hmac_tag, kdf_sha256,
    kdf_sha512, planet_ctr_iv, sha256, stage1, stage2, stream_keying, tag_equals, Keypair,
};
use line_android::call::planet::schema::{Offer, OfferMaterial};

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

#[test]
fn decode_mp_key_accepts_compressed_points_only() {
    let mut raw = [0u8; 33];
    raw[0] = 2;
    for (i, b) in raw.iter_mut().enumerate().skip(1) {
        *b = i as u8;
    }
    assert_eq!(decode_mp_key(&STANDARD.encode(raw)).unwrap(), raw);
    assert!(decode_mp_key(&STANDARD.encode(b"short")).is_err());
    raw[0] = 4;
    assert!(decode_mp_key(&STANDARD.encode(raw)).is_err());
}

#[test]
fn ecdh_agrees_between_parties() {
    let a = Keypair::generate();
    let b = Keypair::generate();
    assert_eq!(
        ecdh(&a.private_key, &b.public_key).unwrap(),
        ecdh(&b.private_key, &a.public_key).unwrap()
    );
}

#[test]
fn kdf_matches_native_vectors() {
    let out = kdf_sha512(b"salt material", b"ikm key", b"label", 64);
    assert_eq!(
        hex(&out),
        "54f6d4e47d5626904da26d8b5a94593d084f4d2f08d5b9a68e4738446fb5e028aed635928bad222cf8ccadbb82e7cca9c06525b75917507261cf625b20954d2a"
    );
    let out = kdf_sha256(b"salt material", b"ikm key", b"label", 64);
    assert_eq!(
        hex(&out),
        "167aa50312736560a497178812df827c7b999f86d8d6157bd7cce4479eba894bf0680590a44c729c8c76810348eea091ecb6aa81e602c23b1f3eeefdb8ca4aec"
    );
}

#[test]
fn stream_keying_matches_native_vector() {
    let base: [u8; 30] = std::array::from_fn(|i| i as u8);
    assert_eq!(
        hex(&stream_keying(&base, "AUDIO")),
        "3ebc662d4d812b04d940362540d64ecf18bbcc2cb2253cf722676d1e2554"
    );
}

#[test]
fn stages_are_deterministic_and_directional() {
    let secret = [0xab; 32];
    let mut ours = [0u8; 33];
    ours[0] = 2;
    let mut peer = [0u8; 33];
    peer[0] = 3;
    assert_eq!(stage1(&secret, &ours, &peer), stage1(&secret, &ours, &peer));
    assert_ne!(stage1(&secret, &ours, &peer), stage1(&secret, &peer, &ours));
    let s1: [u8; 64] = std::array::from_fn(|i| i as u8);
    let keys = stage2(&s1, &[0xcc; 16], 0x329a);
    assert_eq!(keys.enc_key, keys.raw[..16]);
    assert_eq!(keys.ctr_base, keys.raw[16..32]);
    assert_eq!(keys.mac_key, keys.raw[32..]);
    assert_ne!(keys.enc_key[..], keys.mac_key[..16]);
}

#[test]
fn call_keys_cover_both_directions() {
    let local = Keypair::generate();
    let peer = Keypair::generate();
    let (send, recv) =
        derive_call_keys(&peer.public_key, &local, &[0x77; 16], 0x329a, 0x8bd7).unwrap();
    assert_ne!(send.enc_key, recv.enc_key);
    assert_ne!(send.ctr_base, recv.ctr_base);
}

#[test]
fn planet_ctr_iv_xors_sequence() {
    let base: [u8; 16] = std::array::from_fn(|i| i as u8);
    let iv = planet_ctr_iv(&base, 0x0253);
    for (i, b) in iv.iter().enumerate() {
        assert_eq!(*b, base[i] ^ if i % 2 == 0 { 0x02 } else { 0x53 });
    }
}

#[test]
fn aes_ctr_round_trips_and_tags_compare() {
    for key in [vec![0x44; 16], vec![0x55; 32]] {
        let iv = [0x22; 16];
        let ct = aes_ctr(&key, &iv, b"hello native PLANET");
        assert_ne!(ct, b"hello native PLANET");
        assert_eq!(aes_ctr(&key, &iv, &ct), b"hello native PLANET");
        let tag = hmac_tag(&[0xaa; 32], &ct);
        assert!(tag_equals(&tag, &hmac_tag(&[0xaa; 32], &ct)));
        assert!(!tag_equals(&tag, &[0; 16]));
    }
}

#[test]
fn sha256_empty_vector() {
    assert_eq!(
        hex(&sha256(b"")),
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
}

fn party(nonce: u8, key_id: u32) -> (Keypair, OfferMaterial) {
    let kp = Keypair::generate();
    let material = OfferMaterial {
        media_pub_key: kp.public_key,
        media_key_id: key_id,
        media_nonce: [nonce; 16],
        media_secret: [nonce; 30],
    };
    (kp, material)
}

fn as_offer(m: &OfferMaterial) -> Offer {
    Offer {
        media_pub_key: Some(m.media_pub_key.to_vec()),
        media_key_id: Some(m.media_key_id),
        media_nonce: Some(m.media_nonce.to_vec()),
        ..Offer::default()
    }
}

#[test]
fn media_keys_mirror_between_peers() {
    let (a, am) = party(0xa1, 0x1122_3344);
    let (b, bm) = party(0xb2, 0x5566_7788);
    let (a_send, a_recv) = derive_media_keys(&a, &am, &as_offer(&bm)).unwrap().unwrap();
    let (b_send, b_recv) = derive_media_keys(&b, &bm, &as_offer(&am)).unwrap().unwrap();
    assert_eq!(a_send, b_recv);
    assert_eq!(a_recv, b_send);
    assert_ne!(a_send, a_recv);
    assert!(derive_media_keys(&a, &am, &Offer::default())
        .unwrap()
        .is_none());
}
