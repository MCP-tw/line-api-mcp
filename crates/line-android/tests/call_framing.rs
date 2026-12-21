use std::collections::HashSet;

use line_android::call::planet::framing::{
    bootstrap_sec_header, build_frame_header, looks_bootstrap, make_chunk_hdr, make_fixed_hdr,
    observed_header, parse_chunk_hdr, parse_fixed_hdr, parse_frame_header, regular_tail, sequence,
    FixedHdr,
};

#[test]
fn chunk_header_is_a_bijection() {
    let mut seen = HashSet::new();
    for i in 0..=u16::MAX {
        let wire = make_chunk_hdr(i);
        assert_eq!(parse_chunk_hdr(wire), i);
        assert!(seen.insert(wire));
    }
}

#[test]
fn fixed_header_round_trips() {
    let cases = [
        (0, false, 535, false, 0x1d5),
        (1, true, 100, false, 0x7fff),
        (2, false, 0x7ff, true, 0),
        (3, true, 1, true, 0x123),
    ];
    for (kind, flag_a, length, flag_b, sequence) in cases {
        let h = FixedHdr {
            kind,
            flag_a,
            length,
            flag_b,
            sequence,
        };
        assert_eq!(parse_fixed_hdr(make_fixed_hdr(h)), h);
    }
}

#[test]
fn frame_header_round_trips() {
    let fixed = FixedHdr {
        kind: 0,
        flag_a: false,
        length: 535,
        flag_b: false,
        sequence: 0x1d5,
    };
    let wire = build_frame_header(0x10de, fixed);
    assert_eq!(parse_frame_header(&wire), Some((0x10de, fixed)));
}

#[test]
fn observed_sequence_is_big_endian_bytes_two_and_three() {
    let observed: [([u8; 6], u16); 5] = [
        ([0xd2, 0x19, 0x01, 0xd5, 0x06, 0x02], 0x01d5),
        ([0xd1, 0x21, 0x01, 0xe8, 0x29, 0x0f], 0x01e8),
        ([0xd1, 0x1f, 0x01, 0xe9, 0x29, 0x0d], 0x01e9),
        ([0xd1, 0x53, 0x01, 0xea, 0x39, 0x41], 0x01ea),
        ([0xd0, 0x1c, 0x01, 0xe6, 0x48, 0x0a], 0x01e6),
    ];
    for (pkt, seq) in observed {
        assert_eq!(sequence(&pkt), seq);
    }
}

#[test]
fn observed_headers_carry_length_class_and_tail() {
    let h = observed_header(100, 0x01d5, true, 0x0602);
    assert_eq!(&h[2..], &[0x01, 0xd5, 0x06, 0x02]);
    let chunk = parse_chunk_hdr(u16::from_le_bytes([h[0], h[1]]));
    assert_eq!(chunk, (96 << 5) | 0x1d);
    assert_eq!(regular_tail(0x10a, false), 0x190a);
    assert_eq!(regular_tail(10, true), 0x480a);
    assert_eq!(bootstrap_sec_header(0x123), [0, 0, 0, 0x29, 0x23]);
    let mut frame = vec![0u8; 78];
    frame[4] = 0x06;
    frame[5] = 0x02;
    assert!(looks_bootstrap(&frame));
    assert!(!looks_bootstrap(&frame[..77]));
}
