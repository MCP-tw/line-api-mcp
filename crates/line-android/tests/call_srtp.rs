use line_android::call::srtp::{build_rtp, parse_rtp, Rtp, Srtp};

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect()
}

fn rtp(seq: u16, ssrc: u32, payload: &[u8], ext: Option<u16>) -> Vec<u8> {
    build_rtp(
        &Rtp {
            payload_type: 96,
            marker: false,
            seq,
            timestamp: 960,
            ssrc,
            payload,
        },
        ext,
    )
}

#[test]
fn rtp_round_trips() {
    let pkt = build_rtp(
        &Rtp {
            payload_type: 96,
            marker: true,
            seq: 0x1234,
            timestamp: 0xdead_beef,
            ssrc: 0xfeed_face,
            payload: &[1, 2, 3, 4, 5],
        },
        None,
    );
    let p = parse_rtp(&pkt).unwrap();
    assert!(p.marker);
    assert_eq!(
        (p.payload_type, p.seq, p.timestamp, p.ssrc),
        (96, 0x1234, 0xdead_beef, 0xfeed_face)
    );
    assert_eq!(p.payload, [1, 2, 3, 4, 5]);
}

#[test]
fn key_derivation_matches_rfc3711() {
    let mut keying = unhex("E1F97A0D3E018BE0D64FA32C06DE4139");
    keying.extend(unhex("0EC675AD498AFEEBB6960B3AABE6"));
    let ctx = Srtp::new(&keying).unwrap();
    assert_eq!(
        ctx.cipher_key.to_vec(),
        unhex("C61E7A93744F39EE10734AFE3FF7A087")
    );
    assert_eq!(
        ctx.cipher_salt.to_vec(),
        unhex("30CBBC08863D8C85D49DB34A9AE1")
    );
    assert_eq!(
        ctx.auth_key.to_vec(),
        unhex("CEBE321F6FF7716B6FD4AB49AF256A156D38BAA4")
    );
}

#[test]
fn rejects_short_keying() {
    assert!(Srtp::new(&[0; 29]).is_err());
}

#[test]
fn extension_header_stays_clear() {
    let mut a = Srtp::new(&[9; 30]).unwrap();
    let b = Srtp::new(&[9; 30]).unwrap();
    let pkt = rtp(0x215, 202, &[1, 2, 3, 4, 5, 6], Some(0x0240));
    let enc = a.encrypt(&pkt).unwrap();
    assert_eq!(enc[..16], pkt[..16]);
    assert_ne!(enc[16..pkt.len()], pkt[16..]);
    let dec = b.decrypt(&enc).unwrap();
    assert_eq!(dec, pkt);
    assert_eq!(parse_rtp(&dec).unwrap().payload, [1, 2, 3, 4, 5, 6]);
}

#[test]
fn round_trip_and_tamper_detection() {
    let keying: Vec<u8> = (0..30).map(|i| (i * 7) as u8).collect();
    let mut a = Srtp::new(&keying).unwrap();
    let b = Srtp::new(&keying).unwrap();
    let payload: Vec<u8> = (0..80).map(|i| (i * 13) as u8).collect();
    let pkt = rtp(0x1234, 0xabcd_ef01, &payload, None);
    let enc = a.encrypt(&pkt).unwrap();
    assert_eq!(enc.len(), pkt.len() + 10);
    assert!(
        enc[12..pkt.len()]
            .iter()
            .zip(&pkt[12..])
            .filter(|(x, y)| x != y)
            .count()
            > 60
    );
    assert_eq!(b.decrypt(&enc).unwrap(), pkt);
    let mut bad = enc.clone();
    bad[14] ^= 1;
    assert!(b.decrypt(&bad).is_err());
    let mut bad = enc;
    *bad.last_mut().unwrap() ^= 0xff;
    assert!(b.decrypt(&bad).is_err());
}
