use std::net::{SocketAddr, UdpSocket};
use std::thread;
use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_android::call::planet::crypto::{
    aes_ctr, derive_media_keys, ecdh, hmac_tag, planet_ctr_iv, stage1, stage2, Keypair,
    TransportKeys,
};
use line_android::call::planet::framing::{
    bootstrap_sec_header, looks_bootstrap, observed_header, regular_tail, sequence,
    BOOTSTRAP_CIPHER_OFFSET, HEADER_LEN, TAG_LEN,
};
use line_android::call::planet::proto::{decode, Pb};
use line_android::call::planet::schema::{
    self, cc, decode_msg, pack_chan_msg, pack_msg, pack_offer, ChanMsg, MsgHdr, OfferMaterial,
    PlanetMsg,
};
use line_android::call::planet::{End, Identity, Transport};
use line_android::call::srtp::{build_rtp, parse_rtp, Rtp, Srtp};
use line_android::call::{IncomingCall, Route};
use serde_json::json;

const CALLER: &str = "u11111111111111111111111111111111";
const CALLEE: &str = "u22222222222222222222222222222222";
const TIMEOUT: Duration = Duration::from_secs(5);
const SERVER_CHAN: u64 = 0x1234_5678;
const SERVER_MEDIA_CHAN: u64 = 0x0abc_def0;
const SERVER_NONCE: u64 = 0x3344_5566;

struct Relay {
    sock: UdpSocket,
    kp: Keypair,
    send: Option<TransportKeys>,
    recv: Option<TransportKeys>,
    client: Option<SocketAddr>,
    seq: u16,
    raw_frames: usize,
}

struct Frame {
    msg: PlanetMsg,
}

impl Relay {
    fn new() -> Self {
        let sock = UdpSocket::bind("127.0.0.1:0").unwrap();
        sock.set_read_timeout(Some(TIMEOUT)).unwrap();
        Self {
            sock,
            kp: Keypair::generate(),
            send: None,
            recv: None,
            client: None,
            seq: 700,
            raw_frames: 0,
        }
    }

    fn port(&self) -> u16 {
        self.sock.local_addr().unwrap().port()
    }

    fn mpkey(&self) -> String {
        STANDARD.encode(self.kp.public_key)
    }

    fn datagram(&mut self) -> Vec<u8> {
        let mut buf = [0u8; 4096];
        let (n, from) = self.sock.recv_from(&mut buf).unwrap();
        self.client = Some(from);
        buf[..n].to_vec()
    }

    fn frame(&mut self) -> Vec<u8> {
        loop {
            let wire = self.datagram();
            let offset = if looks_bootstrap(&wire) {
                let label = u16::from_be_bytes([wire[6], wire[7]]);
                let seed: [u8; 16] = wire[8..24].try_into().unwrap();
                let client: [u8; 33] = wire[24..57].try_into().unwrap();
                let secret = ecdh(&self.kp.private_key, &client).unwrap();
                self.recv = Some(stage2(
                    &stage1(&secret, &self.kp.public_key, &client),
                    &seed,
                    label,
                ));
                self.send = Some(stage2(
                    &stage1(&secret, &client, &self.kp.public_key),
                    &[0x5a; 16],
                    0x8bd7,
                ));
                BOOTSTRAP_CIPHER_OFFSET
            } else {
                HEADER_LEN
            };
            let Some(keys) = &self.recv else { continue };
            let (body, tag) = wire.split_at(wire.len() - TAG_LEN);
            assert_eq!(tag, hmac_tag(&keys.mac_key, body));
            if wire[4] & 0xf8 == 0x48 {
                self.raw_frames += 1;
                continue;
            }
            return aes_ctr(
                &keys.enc_key,
                &planet_ctr_iv(&keys.ctr_base, sequence(&wire)),
                &body[offset..],
            );
        }
    }

    fn expect(&mut self, kind: &str, tag: u32) -> Frame {
        loop {
            let msg = decode_msg(&self.frame()).unwrap();
            let got = match kind {
                "cc" => msg.cc.as_ref().map(|c| c.tag),
                "sc" => msg.sc.as_ref().map(|_| 0),
                "mc" => msg.mc.as_ref().map(|c| c.tag),
                _ => None,
            };
            if got == Some(tag) {
                return Frame { msg };
            }
        }
    }

    fn send(&mut self, pt: &[u8], bootstrap: bool) {
        let keys = self.send.clone().unwrap();
        let seq = self.seq;
        self.seq += 1;
        let ct = aes_ctr(&keys.enc_key, &planet_ctr_iv(&keys.ctr_base, seq), pt);
        let mut body = Vec::new();
        if bootstrap {
            body.extend_from_slice(&0x8bd7u16.to_be_bytes());
            body.extend_from_slice(&[0x5a; 16]);
            body.extend_from_slice(&self.kp.public_key);
            body.extend_from_slice(&bootstrap_sec_header(pt.len()));
        }
        body.extend_from_slice(&ct);
        let tail = if bootstrap {
            0x0602
        } else {
            regular_tail(pt.len(), false)
        };
        let mut wire =
            observed_header(HEADER_LEN + body.len() + TAG_LEN, seq, bootstrap, tail).to_vec();
        wire.extend_from_slice(&body);
        let tag = hmac_tag(&keys.mac_key, &wire);
        wire.extend_from_slice(&tag);
        self.sock.send_to(&wire, self.client.unwrap()).unwrap();
    }

    fn reply(&mut self, req: &Frame, msg_id: u32, tag: u32, body: &[u8], bootstrap: bool) {
        let h = req.msg.hdr.as_ref().unwrap();
        let c = req.msg.cc.as_ref().unwrap();
        let hdr = MsgHdr {
            user_id: "server".into(),
            msg_id,
            sess_id: vec![0x42; 16],
            tran_id: h.tran_id.clone(),
            tran_seq: h.tran_seq,
            loc_nonce: SERVER_NONCE,
            rmt_nonce: h.loc_nonce,
        };
        let data = pack_chan_msg(&c.cid, SERVER_CHAN, c.src_chan_id, tag, body);
        self.send(&pack_msg(&hdr, schema::KIND_CC, &data), bootstrap);
    }

    fn request(&mut self, last: &Frame, msg_id: u32, tag: u32, body: &[u8]) {
        let h = last.msg.hdr.as_ref().unwrap();
        let c = last.msg.cc.as_ref().unwrap();
        let hdr = MsgHdr {
            user_id: "server".into(),
            msg_id,
            sess_id: vec![0x42; 16],
            tran_id: vec![0x77; 16],
            tran_seq: 9,
            loc_nonce: SERVER_NONCE,
            rmt_nonce: h.loc_nonce,
        };
        let data = pack_chan_msg(&c.cid, SERVER_CHAN, c.src_chan_id, tag, body);
        self.send(&pack_msg(&hdr, schema::KIND_CC, &data), false);
    }

    fn rtp(&mut self) -> Vec<u8> {
        loop {
            let wire = self.datagram();
            if wire[0] & 0xc0 == 0x80
                && wire.len() >= 12
                && !looks_bootstrap(&wire)
                && wire[1] & 0x7f == 96
            {
                return wire;
            }
        }
    }
}

fn material(kp: &Keypair) -> OfferMaterial {
    OfferMaterial {
        media_pub_key: kp.public_key,
        media_key_id: 0x2233_4455,
        media_nonce: [0x61; 16],
        media_secret: [0x62; 30],
    }
}

fn identity(mid: &str) -> Identity {
    Identity {
        local_mid: mid.into(),
        ua: b"ua".to_vec(),
        dev_id: STANDARD.encode([7u8; 32]),
    }
}

fn cc_of(f: &Frame) -> &ChanMsg {
    f.msg.cc.as_ref().unwrap()
}

#[test]
fn outgoing_call_negotiates_media_and_honours_remote_release() {
    let mut relay = Relay::new();
    let route = Route {
        host: "127.0.0.1".into(),
        port: relay.port(),
        peer_pub: relay.kp.public_key,
        to_mid: String::new(),
        from_token: "token".into(),
        from_zone: Some("JP".into()),
        to_zone: Some("JP".into()),
        stid: None,
        fake_call: false,
    };
    let transport = Transport::connect(&route, identity(CALLER), TIMEOUT).unwrap();
    let media_kp = Keypair::generate();
    let server_material = material(&media_kp);
    thread::scope(|s| {
        let invite = s.spawn(|| transport.invite(CALLEE));
        let setup = relay.expect("cc", cc::SETUP_REQ);
        assert_eq!(setup.msg.hdr.as_ref().unwrap().msg_id, 0x2141);
        let body = decode(&cc_of(&setup).body).unwrap();
        assert_eq!(body.str(1).as_deref(), Some(CALLER));
        assert_eq!(body.str(2).as_deref(), Some(CALLEE));
        let client_offer = schema::decode_offer(body.bytes(9).unwrap()).unwrap();
        assert_eq!(body.bytes(9).unwrap().len(), 311);
        let rsp = Pb::new().uint(1, 0).uint(101, 30).build();
        relay.reply(&setup, 0x2242, cc::SETUP_RSP, &rsp, true);
        relay.expect("sc", 0);
        invite.join().unwrap().unwrap();
        assert_eq!(relay.raw_frames, 17);

        let addr = Pb::new()
            .uint(2, 1)
            .str(3, "127.0.0.1")
            .uint(5, u64::from(relay.port()))
            .build();
        let conn = Pb::new()
            .bytes(1, &pack_offer(&server_material, true))
            .uint(2, SERVER_MEDIA_CHAN)
            .bytes(101, &addr)
            .str(151, "svc")
            .build();
        let answered = s.spawn(|| transport.wait_answer(TIMEOUT));
        relay.request(&setup, 0x2144, cc::CONN_REQ, &conn);
        let conn_rsp = relay.expect("cc", cc::CONN_RSP);
        assert!(answered.join().unwrap().unwrap());
        assert_eq!(conn_rsp.msg.hdr.as_ref().unwrap().msg_id, 0x2244);
        assert_eq!(conn_rsp.msg.hdr.as_ref().unwrap().tran_id, vec![0x77; 16]);
        assert_eq!(cc_of(&conn_rsp).dst_chan_id, SERVER_CHAN);
        let rsp = decode(&cc_of(&conn_rsp).body).unwrap();
        assert_eq!(rsp.str(151).as_deref(), Some("svc"));
        let info = relay.expect("cc", cc::INFO_REQ);
        assert_eq!(info.msg.hdr.as_ref().unwrap().msg_id, 0x2147);
        let info_body = decode(&cc_of(&info).body).unwrap();
        assert_eq!(info_body.str(1).as_deref(), Some("exchange_app_str_data"));
        assert_eq!(info_body.str(4).as_deref(), Some(CALLER));

        let data_req = Pb::new().uint(3, 2).build();
        let hdr = MsgHdr {
            user_id: "server".into(),
            msg_id: 0x3189,
            sess_id: vec![0x42; 16],
            tran_id: vec![0x78; 16],
            tran_seq: 10,
            loc_nonce: SERVER_NONCE,
            rmt_nonce: setup.msg.hdr.as_ref().unwrap().loc_nonce,
        };
        let data = pack_chan_msg(
            &cc_of(&setup).cid,
            SERVER_MEDIA_CHAN,
            cc_of(&setup).src_chan_id,
            schema::mc::DATA_REQ,
            &data_req,
        );
        relay.send(&pack_msg(&hdr, schema::KIND_MC, &data), false);
        let data_rsp = relay.expect("mc", schema::mc::DATA_RSP);
        assert_eq!(data_rsp.msg.hdr.as_ref().unwrap().msg_id, 0x3289);
        assert_eq!(data_rsp.msg.hdr.as_ref().unwrap().tran_id, vec![0x78; 16]);
        let mc = data_rsp.msg.mc.as_ref().unwrap();
        assert_eq!(mc.dst_chan_id, SERVER_MEDIA_CHAN);
        let body = decode(&mc.body).unwrap();
        assert_eq!(
            (body.uint(4), body.bytes(5).map(<[u8]>::len)),
            (Some(2), Some(148))
        );

        let (server_send, server_recv) =
            derive_media_keys(&media_kp, &server_material, &client_offer)
                .unwrap()
                .unwrap();
        transport.send_audio(&[0, 1, 2, 3]).unwrap();
        let wire = relay.rtp();
        let packet = Srtp::new(&server_recv).unwrap().decrypt(&wire).unwrap();
        let rtp = parse_rtp(&packet).unwrap();
        assert_eq!(packet[0], 0x90);
        assert_eq!(rtp.payload, [0, 1, 2, 3]);
        assert_eq!(rtp.timestamp, 960);
        assert_eq!(rtp.ssrc, 202);

        let reply = build_rtp(
            &Rtp {
                payload_type: 96,
                marker: false,
                seq: 1,
                timestamp: 960,
                ssrc: 202,
                payload: &[9, 8, 7],
            },
            None,
        );
        let enc = Srtp::new(&server_send).unwrap().encrypt(&reply).unwrap();
        relay.sock.send_to(&enc, relay.client.unwrap()).unwrap();
        assert_eq!(transport.recv_audio(TIMEOUT), Some(vec![9, 8, 7]));

        let rel = schema::pack_rel_req(1, "responder");
        relay.request(&setup, 0x2147, cc::REL_REQ, &rel);
        let rel_rsp = relay.expect("cc", cc::REL_RSP);
        assert_eq!(rel_rsp.msg.hdr.as_ref().unwrap().msg_id, 0x2245);
        assert_eq!(cc_of(&rel_rsp).body, [8, 0]);
        assert_eq!(cc_of(&rel_rsp).dst_chan_id, SERVER_CHAN);
        assert_eq!(
            transport.wait_end(TIMEOUT),
            Some(End::Remote {
                rel_code: Some(1),
                releaser: Some("responder".into())
            })
        );
        assert!(transport.send_audio(&[0]).is_err());
    });
    transport.close();
}

#[test]
fn incoming_call_verifies_answers_and_hangs_up() {
    let mut relay = Relay::new();
    let op = json!({
        "type": 50,
        "param1": CALLER,
        "param2": "token",
        "param3": json!({
            "k": "CA",
            "n": "token",
            "vs": "call-id",
            "vfz": "JP",
            "vtz": "JP",
            "h": "127.0.0.1",
            "p": relay.port(),
            "vc": json!({ "mpkey": relay.mpkey() }).to_string(),
        }).to_string(),
        "createdTime": 1,
    });
    let call = IncomingCall::parse(&op, CALLEE).unwrap();
    let transport = Transport::connect(&call.route, identity(CALLEE), TIMEOUT).unwrap();
    let media_kp = Keypair::generate();
    let server_material = material(&media_kp);
    thread::scope(|s| {
        let verify = s.spawn(|| transport.verify_incoming(&call));
        let req = relay.expect("cc", cc::VERIFY_REQ);
        assert_eq!(req.msg.hdr.as_ref().unwrap().msg_id, 0x2142);
        assert_eq!(cc_of(&req).cid, "call-id");
        let body = decode(&cc_of(&req).body).unwrap();
        assert_eq!(body.str(1).as_deref(), Some(CALLER));
        assert_eq!(body.bytes(9), Some(&call.credential[..]));
        let rsp = Pb::new()
            .uint(1, 0)
            .bytes(6, &pack_offer(&server_material, false))
            .build();
        relay.reply(&req, 0x2242, cc::VERIFY_RSP, &rsp, true);
        verify.join().unwrap().unwrap();

        let accept = s.spawn(|| transport.accept_incoming());
        let conn = relay.expect("cc", cc::CONN_REQ);
        assert_eq!(conn.msg.hdr.as_ref().unwrap().msg_id, 0x2144);
        assert_eq!(cc_of(&conn).dst_chan_id, SERVER_CHAN);
        let answer =
            schema::decode_offer(decode(&cc_of(&conn).body).unwrap().bytes(1).unwrap()).unwrap();
        assert!(answer.media_secret.is_none());
        let rsp = Pb::new().uint(1, 0).uint(4, SERVER_MEDIA_CHAN).build();
        relay.reply(&conn, 0x2244, cc::CONN_RSP, &rsp, false);
        accept.join().unwrap().unwrap();

        let (_, server_recv) = derive_media_keys(&media_kp, &server_material, &answer)
            .unwrap()
            .unwrap();
        transport.send_audio(&[0, 5, 6]).unwrap();
        let packet = Srtp::new(&server_recv)
            .unwrap()
            .decrypt(&relay.rtp())
            .unwrap();
        let rtp = parse_rtp(&packet).unwrap();
        assert_eq!(rtp.ssrc, 102);
        assert_eq!(rtp.payload, [0, 5, 6]);

        let closer = s.spawn(|| transport.close());
        let rel = relay.expect("cc", cc::REL_REQ);
        closer.join().unwrap();
        assert_eq!(rel.msg.hdr.as_ref().unwrap().msg_id, 0x2145);
        assert_eq!(
            schema::decode_rel_req(&cc_of(&rel).body).unwrap(),
            (Some(1), Some("responder".into()))
        );
    });
    assert_eq!(transport.end(), Some(End::Local));
    assert_eq!(relay.raw_frames, 0);
}
