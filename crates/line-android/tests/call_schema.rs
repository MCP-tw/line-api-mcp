use line_android::call::planet::proto::{decode, varint, Pb, Value};
use line_android::call::planet::schema::{
    self, cc, decode_msg, decode_msg_hdr, decode_offer, pack_chan_msg, pack_feature, pack_msg,
    pack_msg_hdr, pack_offer, pack_rel_req, pack_setup_req, pack_user_agent, MsgHdr, OfferMaterial,
    SetupReq, UserAgent,
};

const USER: &str = "u00000000000000000000000000000000";

fn tags(b: &[u8]) -> Vec<u32> {
    decode(b).unwrap().0.iter().map(|(t, _)| *t).collect()
}

fn material() -> OfferMaterial {
    let mut pub_key = [0u8; 33];
    pub_key[0] = 2;
    for (i, b) in pub_key.iter_mut().enumerate().skip(1) {
        *b = i as u8;
    }
    OfferMaterial {
        media_pub_key: pub_key,
        media_key_id: 0x572f_f1a1,
        media_nonce: std::array::from_fn(|i| 0xa0 + i as u8),
        media_secret: std::array::from_fn(|i| 0xc0 + i as u8),
    }
}

#[test]
fn varints_match_protobuf() {
    for (v, want) in [(150u64, vec![0x96, 0x01]), (4353, vec![0x81, 0x22])] {
        let mut out = Vec::new();
        varint(&mut out, v);
        assert_eq!(out, want);
    }
    let mut out = Vec::new();
    varint(&mut out, 7_642_030_284_661_133_203);
    assert_eq!(out.len(), 9);
}

#[test]
fn msg_header_matches_observed_shape() {
    let sess = [
        0xb0, 0xc2, 0xa7, 0x4c, 0xe7, 0xcd, 0x45, 0x02, 0xa0, 0xfa, 0x32, 0x58, 0x6d, 0xa9, 0x0e,
        0x54,
    ];
    let tran = [
        0xfc, 0x4e, 0xd0, 0x77, 0xd5, 0xe2, 0x41, 0x75, 0xab, 0x59, 0x6e, 0xda, 0x73, 0x51, 0xcb,
        0xe3,
    ];
    let mut want = vec![0x0a, 0x21];
    want.extend_from_slice(USER.as_bytes());
    want.extend_from_slice(&[0x10, 0x81, 0x22, 0x1a, 0x10]);
    want.extend_from_slice(&sess);
    want.extend_from_slice(&[0x22, 0x10]);
    want.extend_from_slice(&tran);
    want.extend_from_slice(&[0x28, 0xb2, 0xf0, 0x8c, 0xfc, 0x02]);
    want.extend_from_slice(&[0x30, 0xcc, 0xca, 0xc7, 0x8a, 0x01]);
    want.extend_from_slice(&[0x38, 0x93, 0x9f, 0x84, 0x80, 0xe0, 0xc1, 0xfc, 0x86, 0x6a]);
    let hdr = MsgHdr {
        user_id: USER.into(),
        msg_id: 4353,
        sess_id: sess.to_vec(),
        tran_id: tran.to_vec(),
        tran_seq: 797_128_754,
        loc_nonce: 290_579_788,
        rmt_nonce: 7_642_030_284_661_133_203,
    };
    assert_eq!(pack_msg_hdr(&hdr), want);
    assert_eq!(decode_msg_hdr(&want).unwrap(), hdr);
}

#[test]
fn empty_session_and_zero_nonce_are_omitted() {
    let hdr = MsgHdr {
        user_id: USER.into(),
        msg_id: 1,
        tran_id: vec![0xbb; 16],
        tran_seq: 1,
        loc_nonce: 0x6a0e_122c_0e9d_22ac,
        ..MsgHdr::default()
    };
    assert_eq!(tags(&pack_msg_hdr(&hdr)), [1, 2, 4, 5, 6]);
    assert_eq!(
        decode_msg_hdr(&pack_msg_hdr(&hdr)).unwrap().loc_nonce,
        0x6a0e_122c_0e9d_22ac
    );
}

#[test]
fn user_agent_field_layout() {
    let ua = pack_user_agent(&UserAgent {
        os_name: "Android".into(),
        os_version: "36".into(),
        device_name: "Pixel 6a".into(),
        app_version: Some("12.1.13-63078245f".into()),
        engine_version: Some("8.2.0-694e2367".into()),
        app_release_info: Some("ANDROID\t26.6.2\tAndroid OS\t16".into()),
        manufacturer: Some("google".into()),
    });
    assert_eq!(tags(&ua), [1, 2, 3, 5, 6, 7, 8]);
    assert_eq!(decode(&ua).unwrap().str(8).as_deref(), Some("google"));
}

#[test]
fn feature_records_match_capture() {
    assert_eq!(
        pack_feature(16, true, 0),
        [0x08, 0x10, 0x10, 0x01, 0x18, 0x00]
    );
    assert_eq!(
        pack_feature(17, false, 0),
        [0x08, 0x11, 0x10, 0x00, 0x18, 0x00]
    );
    assert_eq!(
        pack_feature(0, false, 0),
        [0x08, 0x00, 0x10, 0x00, 0x18, 0x00]
    );
}

#[test]
fn native_offer_is_311_bytes() {
    let m = material();
    let offer = pack_offer(&m, false);
    assert_eq!(offer.len(), 311);
    let top = decode(&offer).unwrap();
    assert_eq!(tags(&offer), [1, 1, 1, 2, 2, 3]);
    let lens: Vec<usize> = top
        .0
        .iter()
        .map(|(_, v)| match v {
            Value::Bytes(b) => b.len(),
            _ => 0,
        })
        .collect();
    assert_eq!(lens, [74, 79, 47, 61, 34, 4]);
    let decoded = decode_offer(&offer).unwrap();
    let names: Vec<_> = decoded
        .media
        .iter()
        .map(|m| m.name.clone().unwrap())
        .collect();
    assert_eq!(names, ["A", "V", "D"]);
    let ports: Vec<_> = decoded.media.iter().map(|m| m.rtp_port.unwrap()).collect();
    assert_eq!(ports, [101, 111, 121]);
    assert_eq!(decoded.media_pub_key.as_deref(), Some(&m.media_pub_key[..]));
    assert_eq!(decoded.media_key_id, Some(0x572f_f1a1));
    assert_eq!(decoded.media_nonce.as_deref(), Some(&m.media_nonce[..]));
    assert_eq!(decoded.media_secret.as_deref(), Some(&m.media_secret[..]));
    assert_eq!(decoded.version, Some((0, 3)));
    assert_eq!(decoded.audio().unwrap().rtp_id, Some(96));
}

#[test]
fn native_answer_shifts_ports_and_drops_secret() {
    let answer = decode_offer(&pack_offer(&material(), true)).unwrap();
    let ports: Vec<_> = answer.media.iter().map(|m| m.rtp_port.unwrap()).collect();
    assert_eq!(ports, [102, 112, 122]);
    assert!(answer.media_secret.is_none());
    assert_eq!(answer.media[1].enabled, Some(0));
}

#[test]
fn setup_req_tag_order() {
    let req = pack_setup_req(&SetupReq {
        initiator: "uA",
        responder: "uB",
        i_zone: Some("JP"),
        r_zone: Some("JP"),
        ua: b"ua",
        dev_id: "dev",
        offer: b"offer",
        credential: &[0; 32],
        stid: Some("stid"),
    });
    assert_eq!(
        tags(&req),
        [1, 2, 3, 4, 5, 6, 7, 8, 8, 8, 8, 8, 9, 10, 11, 12, 14, 21, 25, 25, 25, 53, 105]
    );
    let f = decode(&req).unwrap();
    assert_eq!(f.str(12).as_deref(), Some("freecall.audio"));
    assert_eq!(f.all_uint(8).collect::<Vec<_>>(), [1, 2, 3, 6, 7]);
}

#[test]
fn planet_msg_nests_cc() {
    let cc_msg = pack_chan_msg(
        "call-001",
        1,
        2,
        cc::SETUP_RSP,
        &Pb::new().uint(1, 0).uint(101, 30).build(),
    );
    let hdr = MsgHdr {
        user_id: "uA".into(),
        msg_id: 1,
        sess_id: vec![1; 16],
        tran_id: vec![2; 16],
        tran_seq: 3,
        loc_nonce: 4,
        rmt_nonce: 5,
    };
    let msg = decode_msg(&pack_msg(&hdr, schema::KIND_CC, &cc_msg)).unwrap();
    assert_eq!(msg.hdr.unwrap(), hdr);
    let c = msg.cc.unwrap();
    assert_eq!(
        (c.cid.as_str(), c.src_chan_id, c.dst_chan_id, c.tag),
        ("call-001", 1, 2, cc::SETUP_RSP)
    );
    let rsp = schema::decode_setup_rsp(&c.body).unwrap();
    assert_eq!((rsp.result, rsp.alive_rpt_interval), (Some(0), Some(30)));
}

#[test]
fn rel_req_matches_local_hangup() {
    let rel = pack_rel_req(2, "initiator");
    assert_eq!(tags(&rel), [1, 3, 4]);
    assert_eq!(
        schema::decode_rel_req(&rel).unwrap(),
        (Some(2), Some("initiator".into()))
    );
    assert_eq!(schema::rel_rsp(), [8, 0]);
}

#[test]
fn keepalive_matches_capture() {
    assert_eq!(
        schema::keepalive(0x18b1_56dc_467a_ee80)[2..],
        [0x09, 0x80, 0xee, 0x7a, 0x46, 0xdc, 0x56, 0xb1, 0x18, 0x10, 0x00]
    );
}

#[test]
fn conn_and_info_round_trip() {
    let req_bytes = Pb::new()
        .uint(2, 77)
        .uint(3, 2)
        .bytes(
            101,
            &Pb::new()
                .str(3, "203.0.113.5")
                .str(4, "udp/40000-40010")
                .build(),
        )
        .str(151, "svc")
        .bool(153, true)
        .build();
    let req = schema::decode_conn_req(&req_bytes).unwrap();
    assert_eq!(req.m_chan_id, Some(77));
    assert_eq!(
        req.m_addr.as_ref().unwrap().endpoint(),
        Some(("203.0.113.5".into(), 40000))
    );
    let rsp = schema::pack_conn_rsp(9, &req, b"ua");
    let f = decode(&rsp).unwrap();
    assert_eq!(
        (f.uint(1), f.uint(4), f.uint(5), f.uint(6)),
        (Some(0), Some(9), Some(2), Some(120))
    );
    assert_eq!(f.str(151).as_deref(), Some("svc"));
    let info = schema::pack_exchange_info_req("uA", "uB", &req.svc);
    let f = decode(&info).unwrap();
    assert_eq!(f.str(1).as_deref(), Some("exchange_app_str_data"));
    assert_eq!(f.bytes(2), Some(&b"{\"csv\":1}\0"[..]));
    let echo = schema::pack_info_rsp(&info).unwrap();
    let echo = decode(&echo).unwrap();
    assert_eq!(echo.str(4).as_deref(), Some("exchange_app_str_data"));
    assert_eq!(echo.bytes(5), Some(&b"{\"csv\":1}\0"[..]));
}

#[test]
fn mc_data_rsp_carries_padded_strm_spec() {
    let spec = schema::strm_spec();
    let payload = schema::data_session_payload(&spec);
    assert_eq!((spec.len(), payload.len()), (139, 148));
    assert_eq!(
        usize::from(u16::from_be_bytes([payload[4], payload[5]])),
        spec.len()
    );
    let rsp = schema::pack_mc_data_rsp(2);
    assert_eq!(tags(&rsp), [1, 2, 4, 5]);
    assert_eq!(decode(&rsp).unwrap().bytes(5), Some(&payload[..]));
    assert_eq!(tags(&spec), [1, 1, 1, 2, 3, 5, 6, 6, 7]);
}
