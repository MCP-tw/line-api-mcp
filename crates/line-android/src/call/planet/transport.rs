use std::collections::VecDeque;
use std::fmt;
use std::net::{SocketAddr, ToSocketAddrs, UdpSocket};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use super::crypto::{
    aes_ctr, derive_media_keys, hmac_tag, planet_ctr_iv, random_between, random_bit_length,
    random_bytes, random_u32, stage1, stage2, tag_equals, Keypair, TransportKeys,
};
use super::framing::{
    bootstrap_sec_header, bootstrap_tail, looks_bootstrap, observed_header, regular_tail, sequence,
    BOOTSTRAP_CIPHER_OFFSET, HEADER_LEN, TAG_LEN,
};
use super::proto::Pb;
use super::schema::{self, cc, mc, ChanMsg, MsgHdr, Offer, OfferMaterial, PlanetMsg};
use crate::call::route::{IncomingCall, Route};
use crate::call::srtp::{build_rtp, is_rtp_like, parse_rtp, Rtp, Srtp};
use crate::call::Error;

const MSG_SETUP: u32 = 0x2141;
const MSG_VERIFY: u32 = 0x2142;
const MSG_CONN_REQ: u32 = 0x2144;
const MSG_REL_REQ: u32 = 0x2145;
const MSG_VERIFY_RSP: u32 = 0x2242;
const MSG_KEEPALIVE: u32 = 0x1101;
const MSG_BEPI_OPEN: u32 = 0x1102;
const MSG_MC_JOIN_RSP: u32 = 0x3285;
const MSG_MC_CHANGE_RSP: u32 = 0x3286;
const MSG_MC_CHECK_RPT: u32 = 0x3287;
const MSG_MC_DATA_RSP: u32 = 0x3289;
const PINHOLE_PROBES: usize = 16;
const PINHOLE_ID_HIGH_BIT: u64 = 1 << 47;
const PINHOLE_ID_MASK: u64 = (1 << 48) - 1;
const RTP_EXTENSION_PROFILE: u16 = 0x0240;
const TIMESTAMP_STEP: u32 = 960;
const INCOMING_KEEPALIVE: Duration = Duration::from_secs(10);
const POLL: Duration = Duration::from_millis(100);

static LAST_PROBE_ID: AtomicU64 = AtomicU64::new(0);

fn cc_msg_id(tag: u32) -> u32 {
    match tag {
        cc::CONN_RSP => 0x2244,
        cc::REL_RSP => 0x2245,
        cc::INFO_REQ => 0x2147,
        cc::INFO_RSP => 0x2247,
        t => 0x2140 + t,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum End {
    Local,
    Remote {
        rel_code: Option<u64>,
        releaser: Option<String>,
    },
}

impl fmt::Display for End {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            End::Local => f.write_str("hung up locally"),
            End::Remote { rel_code, releaser } => write!(
                f,
                "released by {} (code {})",
                releaser.as_deref().unwrap_or("peer"),
                rel_code.map_or_else(|| "none".into(), |c| c.to_string())
            ),
        }
    }
}

#[derive(Debug, Clone)]
pub struct Identity {
    pub local_mid: String,
    pub ua: Vec<u8>,
    pub dev_id: String,
}

struct Inbound {
    hdr: MsgHdr,
    cc: ChanMsg,
    source: SocketAddr,
}

struct Media {
    send: Srtp,
    recv: Srtp,
    endpoint: SocketAddr,
    payload_type: u8,
    ssrc: u32,
    seq: u16,
    timestamp: u32,
}

struct LocalOffer {
    keypair: Keypair,
    material: OfferMaterial,
    offer: Vec<u8>,
}

impl LocalOffer {
    fn new(answer: bool) -> Self {
        let keypair = Keypair::generate();
        let material = OfferMaterial {
            media_pub_key: keypair.public_key,
            media_key_id: random_bit_length(29, 30) as u32,
            media_nonce: random_bytes(),
            media_secret: random_bytes(),
        };
        let offer = schema::pack_offer(&material, answer);
        Self {
            keypair,
            material,
            offer,
        }
    }
}

#[derive(PartialEq, Eq)]
enum Phase {
    Verifying,
    Verified,
    Answering,
    Answered,
}

struct Incoming {
    phase: Phase,
    expected: Option<(Vec<u8>, u32)>,
    peer: Option<Offer>,
    endpoint: Option<SocketAddr>,
}

struct State {
    identity: Identity,
    route: Route,
    local: Keypair,
    seed: [u8; 16],
    send_label: u16,
    send_keys: TransportKeys,
    recv_keys: Option<TransportKeys>,
    next_seq: u16,
    msg_id: u32,
    tran_seq: u32,
    loc_nonce: u64,
    rmt_nonce: u64,
    nonce_learned: bool,
    sess_id: Vec<u8>,
    cid: String,
    src_chan: u64,
    media_chan: u64,
    remote_cc_chan: u64,
    remote_media_chan: u64,
    target: Option<String>,
    setup_sent: bool,
    incoming: Option<Incoming>,
    local_offer: Option<LocalOffer>,
    media: Option<Media>,
    duplicates: bool,
    queue: VecDeque<Inbound>,
    audio: VecDeque<Vec<u8>>,
    end: Option<End>,
    keepalive: Option<Duration>,
    closed: bool,
}

struct Inner {
    socket: UdpSocket,
    relay: SocketAddr,
    timeout: Duration,
    state: Mutex<State>,
    cond: Condvar,
}

pub struct Transport {
    inner: Arc<Inner>,
    threads: Mutex<Vec<JoinHandle<()>>>,
}

fn resolve(host: &str, port: u16) -> Result<SocketAddr, Error> {
    (host, port)
        .to_socket_addrs()?
        .min_by_key(SocketAddr::is_ipv6)
        .ok_or_else(|| Error::Protocol(format!("cannot resolve {host}")))
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as u64)
}

fn next_probe_id() -> u64 {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64);
    let mut value = (now & PINHOLE_ID_MASK) | PINHOLE_ID_HIGH_BIT;
    let _ = LAST_PROBE_ID.try_update(Ordering::SeqCst, Ordering::SeqCst, |last| {
        if value <= last {
            value = ((last + 1) & PINHOLE_ID_MASK) | PINHOLE_ID_HIGH_BIT;
        }
        Some(value)
    });
    value
}

fn pinhole_probe() -> Vec<u8> {
    let inner = Pb::new()
        .uint(1, 16)
        .uint(2, next_probe_id())
        .uint(3, 300)
        .bytes(4, &random_bytes::<500>())
        .build();
    Pb::new().bytes(3, &inner).build()
}

fn pinhole_report() -> Vec<u8> {
    let inner = Pb::new().uint(1, 500).uint(2, 16).uint(3, 300).build();
    Pb::new().bytes(1, &inner).build()
}

fn decrypt_with(keys: &TransportKeys, wire: &[u8], offset: usize) -> Option<Vec<u8>> {
    if wire.len() < offset + TAG_LEN {
        return None;
    }
    let (body, tag) = wire.split_at(wire.len() - TAG_LEN);
    if !tag_equals(tag, &hmac_tag(&keys.mac_key, body)) {
        return None;
    }
    Some(aes_ctr(
        &keys.enc_key,
        &planet_ctr_iv(&keys.ctr_base, sequence(wire)),
        &body[offset..],
    ))
}

impl State {
    fn recv_keys_for(&self, seed: &[u8; 16], label: u16) -> Option<TransportKeys> {
        let secret = super::crypto::ecdh(&self.local.private_key, &self.route.peer_pub).ok()?;
        let s1 = stage1(&secret, &self.local.public_key, &self.route.peer_pub);
        Some(stage2(&s1, seed, label))
    }

    fn decrypt_bootstrap(&mut self, wire: &[u8]) -> Option<Vec<u8>> {
        if wire.len() < BOOTSTRAP_CIPHER_OFFSET + TAG_LEN {
            return None;
        }
        let label = u16::from_be_bytes([wire[HEADER_LEN], wire[HEADER_LEN + 1]]);
        let seed: [u8; 16] = wire[HEADER_LEN + 2..HEADER_LEN + 18].try_into().ok()?;
        let keys = self.recv_keys_for(&seed, label)?;
        let pt = decrypt_with(&keys, wire, BOOTSTRAP_CIPHER_OFFSET)?;
        self.recv_keys = Some(keys);
        Some(pt)
    }

    fn decrypt_regular(&self, wire: &[u8]) -> Option<Vec<u8>> {
        decrypt_with(self.recv_keys.as_ref()?, wire, HEADER_LEN)
    }

    fn decrypt(&mut self, wire: &[u8]) -> Option<Vec<u8>> {
        if wire.len() < HEADER_LEN + TAG_LEN {
            return None;
        }
        if looks_bootstrap(wire) {
            self.decrypt_bootstrap(wire)
                .or_else(|| self.decrypt_regular(wire))
        } else {
            self.decrypt_regular(wire)
                .or_else(|| self.decrypt_bootstrap(wire))
        }
    }

    fn header(&mut self, msg_id: Option<u32>, reply_to: Option<&MsgHdr>) -> MsgHdr {
        let msg_id = msg_id.unwrap_or_else(|| {
            let id = self.msg_id;
            self.msg_id = id.wrapping_add(1);
            id
        });
        let (sess_id, tran_id, tran_seq) = match reply_to {
            Some(r) => (
                if r.sess_id.is_empty() {
                    self.sess_id.clone()
                } else {
                    r.sess_id.clone()
                },
                r.tran_id.clone(),
                r.tran_seq,
            ),
            None => {
                let seq = self.tran_seq;
                self.tran_seq = seq.wrapping_add(1);
                (self.sess_id.clone(), random_bytes::<16>().to_vec(), seq)
            }
        };
        MsgHdr {
            user_id: self.identity.local_mid.clone(),
            msg_id,
            sess_id,
            tran_id,
            tran_seq,
            loc_nonce: self.loc_nonce,
            rmt_nonce: self.rmt_nonce,
        }
    }

    fn matches_incoming(&self, msg: &PlanetMsg) -> bool {
        let Some(state) = &self.incoming else {
            return true;
        };
        let (Some(h), Some(channel)) = (&msg.hdr, msg.cc.as_ref().or(msg.mc.as_ref())) else {
            return false;
        };
        if channel.cid != self.cid || h.rmt_nonce != self.loc_nonce {
            return false;
        }
        if msg.cc.is_some() && channel.dst_chan_id != self.src_chan {
            return false;
        }
        if msg.mc.is_some()
            && (self.remote_media_chan == 0
                || channel.dst_chan_id != self.media_chan
                || channel.src_chan_id != self.remote_media_chan)
        {
            return false;
        }
        let verifying = state.phase == Phase::Verifying;
        if !verifying
            && (h.sess_id != self.sess_id
                || h.loc_nonce != self.rmt_nonce
                || (msg.cc.is_some() && channel.src_chan_id != self.remote_cc_chan))
        {
            return false;
        }
        let tag = msg.cc.as_ref().map(|c| c.tag);
        if matches!(tag, Some(cc::VERIFY_RSP | cc::CONN_RSP)) {
            let expected = state
                .expected
                .as_ref()
                .is_some_and(|(id, seq)| *id == h.tran_id && *seq == h.tran_seq);
            if !expected {
                return false;
            }
            return if verifying {
                tag == Some(cc::VERIFY_RSP)
                    && h.msg_id == MSG_VERIFY_RSP
                    && h.sess_id.len() == 16
                    && channel.src_chan_id > 0
                    && h.loc_nonce > 0
            } else {
                state.phase == Phase::Answering
                    && tag == Some(cc::CONN_RSP)
                    && matches!(h.msg_id, 0x2344 | 0x2244)
            };
        }
        !verifying && h.tran_id.len() == 16
    }

    fn configure_media(
        &mut self,
        peer: &Offer,
        addrs: [Option<&schema::Addr>; 2],
        session_endpoint: Option<SocketAddr>,
        relay: SocketAddr,
    ) -> Result<bool, Error> {
        let Some(local) = &self.local_offer else {
            return Ok(false);
        };
        let Some((send, recv)) = derive_media_keys(&local.keypair, &local.material, peer)? else {
            return Ok(false);
        };
        let endpoint = match session_endpoint {
            Some(e) => e,
            None => match addrs.iter().flatten().find_map(|a| a.endpoint()) {
                Some((host, port)) => resolve(&host, port)?,
                None => relay,
            },
        };
        let audio = peer.audio();
        let ssrc = if self.incoming.is_some() {
            match schema::decode_offer(&local.offer)?
                .media
                .iter()
                .find(|m| m.name.as_deref() == Some("A"))
                .and_then(|m| m.rtp_port)
            {
                Some(port) => port as u32,
                None => return Ok(false),
            }
        } else {
            audio
                .and_then(|a| a.rtcp_id.or(a.rtp_port))
                .map_or_else(random_u32, |v| v as u32)
        };
        self.media = Some(Media {
            send: Srtp::new(&send)?,
            recv: Srtp::new(&recv)?,
            endpoint,
            payload_type: audio.and_then(|a| a.rtp_id).unwrap_or(96) as u8,
            ssrc,
            seq: random_between(0, 0xffff) as u16,
            timestamp: 0,
        });
        Ok(true)
    }
}

impl Inner {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn send_plain(
        &self,
        st: &mut State,
        pt: &[u8],
        bootstrap: bool,
        raw: bool,
    ) -> Result<(), Error> {
        let seq = st.next_seq;
        st.next_seq = seq.wrapping_add(1);
        let ct = aes_ctr(
            &st.send_keys.enc_key,
            &planet_ctr_iv(&st.send_keys.ctr_base, seq),
            pt,
        );
        let mut body = Vec::with_capacity(BOOTSTRAP_CIPHER_OFFSET + ct.len() + TAG_LEN);
        if bootstrap {
            body.extend_from_slice(&st.send_label.to_be_bytes());
            body.extend_from_slice(&st.seed);
            body.extend_from_slice(&st.local.public_key);
            body.extend_from_slice(&bootstrap_sec_header(pt.len()));
        }
        body.extend_from_slice(&ct);
        let total = HEADER_LEN + body.len() + TAG_LEN;
        let tail = if bootstrap {
            bootstrap_tail()
        } else {
            regular_tail(pt.len(), raw)
        };
        let mut wire = observed_header(total, seq, bootstrap, tail).to_vec();
        wire.extend_from_slice(&body);
        let tag = hmac_tag(&st.send_keys.mac_key, &wire);
        wire.extend_from_slice(&tag);
        self.socket.send_to(&wire, self.relay)?;
        Ok(())
    }

    fn send_env(
        &self,
        st: &mut State,
        kind: u32,
        data: &[u8],
        msg_id: Option<u32>,
        reply_to: Option<&MsgHdr>,
        bootstrap: bool,
    ) -> Result<(), Error> {
        if let Some(end) = &st.end {
            if !matches!(msg_id, Some(MSG_REL_REQ) | Some(0x2245)) {
                return Err(Error::Ended(end.clone()));
            }
        }
        let hdr = st.header(msg_id, reply_to);
        if let Some(incoming) = st.incoming.as_mut() {
            if matches!(msg_id, Some(MSG_VERIFY | MSG_CONN_REQ)) {
                incoming.expected = Some((hdr.tran_id.clone(), hdr.tran_seq));
            }
        }
        self.send_plain(st, &schema::pack_msg(&hdr, kind, data), bootstrap, false)
    }

    fn send_cc(
        &self,
        st: &mut State,
        dst: u64,
        tag: u32,
        body: &[u8],
        msg_id: u32,
        reply_to: Option<&MsgHdr>,
    ) -> Result<(), Error> {
        let data = schema::pack_chan_msg(&st.cid, st.src_chan, dst, tag, body);
        let bootstrap = matches!(msg_id, MSG_SETUP | MSG_VERIFY);
        self.send_env(
            st,
            schema::KIND_CC,
            &data,
            Some(msg_id),
            reply_to,
            bootstrap,
        )
    }

    fn send_mc(
        &self,
        st: &mut State,
        dst: u64,
        tag: u32,
        body: &[u8],
        msg_id: u32,
        reply_to: Option<&MsgHdr>,
    ) -> Result<(), Error> {
        let dst = if dst == 0 { st.remote_media_chan } else { dst };
        let data = schema::pack_chan_msg(&st.cid, st.media_chan, dst, tag, body);
        self.send_env(st, schema::KIND_MC, &data, Some(msg_id), reply_to, false)
    }

    fn send_keepalive(&self, st: &mut State) -> Result<(), Error> {
        let data = schema::keepalive(now_ms());
        self.send_env(st, schema::KIND_SC, &data, Some(MSG_KEEPALIVE), None, false)
    }

    fn send_conn_rsp(
        &self,
        st: &mut State,
        hdr: &MsgHdr,
        src: u64,
        req: &schema::ConnReq,
    ) -> Result<(), Error> {
        let body = schema::pack_conn_rsp(st.media_chan, req, &st.identity.ua);
        self.send_cc(
            st,
            src,
            cc::CONN_RSP,
            &body,
            cc_msg_id(cc::CONN_RSP),
            Some(hdr),
        )
    }

    fn on_mc(&self, st: &mut State, hdr: &MsgHdr, m: &ChanMsg) -> Result<(), Error> {
        match m.tag {
            mc::DATA_REQ => {
                let rsp = schema::pack_mc_data_rsp(schema::decode_mc_dispatch_id(&m.body)?);
                self.send_mc(
                    st,
                    m.src_chan_id,
                    mc::DATA_RSP,
                    &rsp,
                    MSG_MC_DATA_RSP,
                    Some(hdr),
                )
            }
            mc::JOIN_REQ => {
                let rsp = schema::pack_mc_session_rsp();
                self.send_mc(
                    st,
                    m.src_chan_id,
                    mc::JOIN_RSP,
                    &rsp,
                    MSG_MC_JOIN_RSP,
                    Some(hdr),
                )?;
                let open = schema::bepi_channel_open(u64::from_le_bytes(random_bytes()));
                self.send_env(st, schema::KIND_SC, &open, Some(MSG_BEPI_OPEN), None, false)?;
                let rpt = schema::pack_mc_check_rpt();
                self.send_mc(
                    st,
                    m.src_chan_id,
                    mc::CHECK_RPT,
                    &rpt,
                    MSG_MC_CHECK_RPT,
                    None,
                )
            }
            mc::CHANGE_REQ => {
                let rsp = schema::pack_mc_session_rsp();
                self.send_mc(
                    st,
                    m.src_chan_id,
                    mc::CHANGE_RSP,
                    &rsp,
                    MSG_MC_CHANGE_RSP,
                    Some(hdr),
                )
            }
            _ => Ok(()),
        }
    }

    fn on_wire(&self, wire: &[u8], source: SocketAddr) {
        let mut st = self.lock();
        let rtp = is_rtp_like(wire);
        if st.end.is_some() && rtp {
            return;
        }
        if rtp && st.media.is_some() {
            let incoming = st.incoming.is_some();
            let media = st.media.as_mut().expect("media");
            if !incoming {
                media.endpoint = source;
            }
            if let Ok(packet) = media.recv.decrypt(wire) {
                if let Ok(parsed) = parse_rtp(&packet) {
                    st.audio.push_back(parsed.payload.to_vec());
                    self.cond.notify_all();
                }
            }
            return;
        }
        let previous = st.recv_keys.clone();
        let Some(pt) = st.decrypt(wire) else {
            return;
        };
        let msg = match schema::decode_msg(&pt) {
            Ok(m) if st.matches_incoming(&m) => m,
            _ => {
                if st.incoming.is_some() {
                    st.recv_keys = previous;
                }
                return;
            }
        };
        let Some(hdr) = msg.hdr else {
            return;
        };
        if !st.nonce_learned && hdr.loc_nonce != 0 {
            st.rmt_nonce = hdr.loc_nonce;
            st.nonce_learned = true;
        }
        if st.end.is_some() && msg.cc.as_ref().map(|c| c.tag) != Some(cc::REL_REQ) {
            return;
        }
        if let Some(m) = &msg.mc {
            let _ = self.on_mc(&mut st, &hdr, m);
        }
        if !hdr.sess_id.is_empty() {
            st.sess_id = hdr.sess_id.clone();
        }
        let Some(c) = msg.cc else {
            return;
        };
        match c.tag {
            cc::INFO_REQ => {
                if let Ok(body) = schema::pack_info_rsp(&c.body) {
                    let _ = self.send_cc(
                        &mut st,
                        c.src_chan_id,
                        cc::INFO_RSP,
                        &body,
                        cc_msg_id(cc::INFO_RSP),
                        Some(&hdr),
                    );
                }
            }
            cc::REL_REQ => {
                let (rel_code, releaser) = schema::decode_rel_req(&c.body).unwrap_or_default();
                let data = schema::pack_chan_msg(
                    &c.cid,
                    c.dst_chan_id,
                    c.src_chan_id,
                    cc::REL_RSP,
                    &schema::rel_rsp(),
                );
                let _ = self.send_env(
                    &mut st,
                    schema::KIND_CC,
                    &data,
                    Some(cc_msg_id(cc::REL_RSP)),
                    Some(&hdr),
                    false,
                );
                st.end.get_or_insert(End::Remote { rel_code, releaser });
                self.cond.notify_all();
                return;
            }
            cc::CONN_REQ if st.duplicates && st.end.is_none() => {
                if let Ok(req) = schema::decode_conn_req(&c.body) {
                    let _ = self.send_conn_rsp(&mut st, &hdr, c.src_chan_id, &req);
                }
            }
            _ => {}
        }
        if st.end.is_some() {
            return;
        }
        st.queue.push_back(Inbound { hdr, cc: c, source });
        self.cond.notify_all();
    }

    fn wait_cc(&self, tag: u32, timeout: Duration, what: &'static str) -> Result<Inbound, Error> {
        let deadline = Instant::now() + timeout;
        let mut st = self.lock();
        loop {
            while let Some(m) = st.queue.pop_front() {
                if m.cc.tag == tag {
                    return Ok(m);
                }
            }
            if let Some(end) = &st.end {
                return Err(Error::Ended(end.clone()));
            }
            let now = Instant::now();
            if now >= deadline {
                return Err(Error::Timeout(what));
            }
            st = self
                .cond
                .wait_timeout(st, deadline - now)
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
    }

    fn read_loop(&self) {
        let mut buf = vec![0u8; 4096];
        loop {
            if self.lock().closed {
                return;
            }
            match self.socket.recv_from(&mut buf) {
                Ok((n, source)) => self.on_wire(&buf[..n], source),
                Err(e)
                    if matches!(
                        e.kind(),
                        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                    ) => {}
                Err(_) => thread::sleep(POLL),
            }
        }
    }

    fn keepalive_loop(&self) {
        let mut st = self.lock();
        let mut next = None;
        loop {
            if st.closed {
                return;
            }
            let now = Instant::now();
            match (st.keepalive, next) {
                (Some(interval), None) => next = Some(now + interval),
                (Some(interval), Some(at)) if now >= at => {
                    let _ = self.send_keepalive(&mut st);
                    next = Some(now + interval);
                }
                _ => {}
            }
            let wait = next.map_or(POLL * 10, |at| {
                at.saturating_duration_since(now)
                    .max(Duration::from_millis(10))
            });
            st = self
                .cond
                .wait_timeout(st, wait)
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
    }
}

impl Transport {
    pub fn connect(route: &Route, identity: Identity, timeout: Duration) -> Result<Self, Error> {
        let relay = resolve(&route.host, route.port)?;
        let bind: SocketAddr = if relay.is_ipv6() {
            "[::]:0".parse().expect("addr")
        } else {
            "0.0.0.0:0".parse().expect("addr")
        };
        let socket = UdpSocket::bind(bind)?;
        socket.set_read_timeout(Some(POLL))?;
        let local = Keypair::generate();
        let seed: [u8; 16] = random_bytes();
        let send_label = random_u32() as u16;
        let secret = super::crypto::ecdh(&local.private_key, &route.peer_pub)?;
        let send_keys = stage2(
            &stage1(&secret, &route.peer_pub, &local.public_key),
            &seed,
            send_label,
        );
        let src_chan = random_bit_length(29, 30);
        let state = State {
            identity,
            route: route.clone(),
            local,
            seed,
            send_label,
            send_keys,
            recv_keys: None,
            next_seq: random_between(1, 1023) as u16,
            msg_id: 0x2000 | (random_u32() & 0x1fff),
            tran_seq: random_bit_length(26, 30) as u32,
            loc_nonce: random_bit_length(29, 30),
            rmt_nonce: 0,
            nonce_learned: false,
            sess_id: Vec::new(),
            cid: uuid::Uuid::new_v4().to_string(),
            src_chan,
            media_chan: src_chan,
            remote_cc_chan: 0,
            remote_media_chan: 0,
            target: None,
            setup_sent: false,
            incoming: None,
            local_offer: None,
            media: None,
            duplicates: false,
            queue: VecDeque::new(),
            audio: VecDeque::new(),
            end: None,
            keepalive: None,
            closed: false,
        };
        let inner = Arc::new(Inner {
            socket,
            relay,
            timeout,
            state: Mutex::new(state),
            cond: Condvar::new(),
        });
        let reader = {
            let inner = inner.clone();
            thread::spawn(move || inner.read_loop())
        };
        let keepalive = {
            let inner = inner.clone();
            thread::spawn(move || inner.keepalive_loop())
        };
        Ok(Self {
            inner,
            threads: Mutex::new(vec![reader, keepalive]),
        })
    }

    pub fn invite(&self, to: &str) -> Result<(), Error> {
        let inner = &self.inner;
        {
            let mut st = inner.lock();
            st.target = Some(to.to_string());
            let offer = LocalOffer::new(false);
            let ua = st.identity.ua.clone();
            let credential = crate::call::route::credential(
                &st.identity.local_mid,
                to,
                &st.route.from_token,
                &st.cid,
            );
            let body = schema::pack_setup_req(&schema::SetupReq {
                initiator: &st.identity.local_mid,
                responder: to,
                i_zone: st.route.from_zone.as_deref(),
                r_zone: st.route.to_zone.as_deref(),
                ua: &ua,
                dev_id: &st.identity.dev_id,
                offer: &offer.offer,
                credential: &credential,
                stid: st.route.stid.as_deref(),
            });
            st.local_offer = Some(offer);
            inner.send_cc(&mut st, 0, cc::SETUP_REQ, &body, MSG_SETUP, None)?;
            st.setup_sent = true;
        }
        let reply = inner.wait_cc(cc::SETUP_RSP, inner.timeout, "setup_rsp")?;
        let setup = schema::decode_setup_rsp(&reply.cc.body)?;
        let mut st = inner.lock();
        for _ in 0..PINHOLE_PROBES {
            inner.send_plain(&mut st, &pinhole_probe(), false, true)?;
        }
        inner.send_plain(&mut st, &pinhole_report(), false, true)?;
        inner.send_keepalive(&mut st)?;
        st.keepalive = setup
            .alive_rpt_interval
            .filter(|&s| s > 0)
            .map(Duration::from_secs);
        inner.cond.notify_all();
        Ok(())
    }

    pub fn wait_answer(&self, timeout: Duration) -> Result<bool, Error> {
        let inner = &self.inner;
        let reply = inner.wait_cc(cc::CONN_REQ, timeout, "the callee to answer")?;
        let req = schema::decode_conn_req(&reply.cc.body)?;
        let peer = req
            .answer
            .as_deref()
            .and_then(|b| schema::decode_offer(b).ok())
            .or_else(|| {
                req.offer
                    .as_deref()
                    .and_then(|b| schema::decode_offer(b).ok())
            });
        let mut st = inner.lock();
        let ready = match &peer {
            Some(p) => st.configure_media(
                p,
                [req.m_addr.as_ref(), req.ue_public_addr.as_ref()],
                None,
                inner.relay,
            )?,
            None => false,
        };
        st.remote_cc_chan = reply.cc.src_chan_id;
        if let Some(m) = req.m_chan_id {
            st.remote_media_chan = m;
        }
        inner.send_conn_rsp(&mut st, &reply.hdr, reply.cc.src_chan_id, &req)?;
        if let Some(target) = st.target.clone() {
            let body = schema::pack_exchange_info_req(&st.identity.local_mid, &target, &req.svc);
            let dst = st.remote_cc_chan;
            inner.send_cc(
                &mut st,
                dst,
                cc::INFO_REQ,
                &body,
                cc_msg_id(cc::INFO_REQ),
                None,
            )?;
        }
        st.duplicates = true;
        Ok(ready)
    }

    pub fn verify_incoming(&self, call: &IncomingCall) -> Result<(), Error> {
        let inner = &self.inner;
        {
            let mut st = inner.lock();
            let expected = crate::call::route::credential(
                &call.caller,
                &call.local_mid,
                &st.route.from_token,
                &call.call_id,
            );
            if call.local_mid != st.identity.local_mid
                || call.caller != st.route.to_mid
                || !tag_equals(&call.credential, &expected)
            {
                return Err(Error::Protocol("invalid incoming binding".into()));
            }
            st.cid = call.call_id.clone();
            st.target = Some(call.caller.clone());
            st.media_chan = random_bit_length(29, 30);
            if st.media_chan == st.src_chan {
                st.media_chan += 1;
            }
            st.incoming = Some(Incoming {
                phase: Phase::Verifying,
                expected: None,
                peer: None,
                endpoint: None,
            });
            let ua = st.identity.ua.clone();
            let body = schema::pack_verify_req(&schema::VerifyReq {
                initiator: &call.caller,
                responder: &call.local_mid,
                i_zone: call.route.from_zone.as_deref().unwrap_or_default(),
                r_zone: call.route.to_zone.as_deref().unwrap_or_default(),
                ua: &ua,
                dev_id: &st.identity.dev_id,
                credential: &call.credential,
            });
            inner.send_cc(&mut st, 0, cc::VERIFY_REQ, &body, MSG_VERIFY, None)?;
        }
        let reply = inner.wait_cc(cc::VERIFY_RSP, inner.timeout, "verify_rsp")?;
        let verified = schema::decode_verify_rsp(&reply.cc.body)?;
        if verified.result != Some(0) || verified.rel_code.is_some_and(|c| c != 0) {
            return Err(Error::Protocol("incoming VERIFY rejected".into()));
        }
        let peer = verified
            .offer
            .as_deref()
            .and_then(|b| schema::decode_offer(b).ok())
            .filter(|p| {
                p.media_pub_key.as_ref().is_some_and(|k| k.len() == 33)
                    && p.media_nonce.as_ref().is_some_and(|n| n.len() == 16)
                    && p.media_key_id.is_some()
                    && p.media.iter().any(|m| {
                        m.name.as_deref() == Some("A")
                            && m.enabled == Some(1)
                            && m.rtp_id == Some(96)
                    })
                    && !p
                        .media
                        .iter()
                        .any(|m| m.name.as_deref() == Some("V") && m.enabled != Some(0))
            })
            .ok_or_else(|| Error::Protocol("unsupported incoming media offer".into()))?;
        let mut st = inner.lock();
        st.remote_cc_chan = reply.cc.src_chan_id;
        st.setup_sent = true;
        if let Some(incoming) = st.incoming.as_mut() {
            incoming.phase = Phase::Verified;
            incoming.expected = None;
            incoming.peer = Some(peer);
            incoming.endpoint = Some(reply.source);
        }
        Ok(())
    }

    pub fn accept_incoming(&self) -> Result<(), Error> {
        let inner = &self.inner;
        {
            let mut st = inner.lock();
            match st.incoming.as_mut() {
                Some(i) if i.phase == Phase::Verified => i.phase = Phase::Answering,
                _ => return Err(Error::Protocol("incoming answer state invalid".into())),
            }
            let mut offer = LocalOffer::new(true);
            offer.offer = schema::pack_offer(&offer.material, true);
            let body = schema::pack_answer_conn_req(&offer.offer, st.media_chan, &st.identity.ua);
            st.local_offer = Some(offer);
            let dst = st.remote_cc_chan;
            inner.send_cc(&mut st, dst, cc::CONN_REQ, &body, MSG_CONN_REQ, None)?;
        }
        let deadline = Instant::now() + inner.timeout;
        let response = loop {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(Error::Timeout("conn_rsp"));
            }
            let reply = inner.wait_cc(cc::CONN_RSP, left, "conn_rsp")?;
            let rsp = schema::decode_conn_rsp(&reply.cc.body)?;
            if reply.hdr.msg_id == 0x2244 && rsp.result.is_some() {
                break rsp;
            }
        };
        if response.result != Some(0) || response.rel_code.is_some_and(|c| c != 0) {
            return Err(Error::Protocol("incoming CONN rejected".into()));
        }
        let m_chan = response
            .m_chan_id
            .filter(|&c| c != 0)
            .ok_or_else(|| Error::Protocol("incoming CONN rejected".into()))?;
        let mut st = inner.lock();
        st.remote_media_chan = m_chan;
        let (peer, session) = match st.incoming.as_mut() {
            Some(i) => {
                i.expected = None;
                i.phase = Phase::Answered;
                (i.peer.clone(), i.endpoint)
            }
            None => (None, None),
        };
        let endpoint = match response.m_addr.as_ref().and_then(schema::Addr::endpoint) {
            Some((host, port)) => Some(resolve(&host, port)?),
            None => session,
        }
        .ok_or_else(|| Error::Protocol("incoming media endpoint unresolved".into()))?;
        let peer = peer.ok_or_else(|| Error::Protocol("incoming media unavailable".into()))?;
        if !st.configure_media(&peer, [None, None], Some(endpoint), inner.relay)? {
            return Err(Error::Protocol("incoming media unavailable".into()));
        }
        st.keepalive = Some(INCOMING_KEEPALIVE);
        inner.cond.notify_all();
        Ok(())
    }

    pub fn send_audio(&self, payload: &[u8]) -> Result<(), Error> {
        let mut st = self.inner.lock();
        if let Some(end) = &st.end {
            return Err(Error::Ended(end.clone()));
        }
        let media = st
            .media
            .as_mut()
            .ok_or_else(|| Error::Protocol("media not established".into()))?;
        media.timestamp = media.timestamp.wrapping_add(TIMESTAMP_STEP);
        let seq = media.seq;
        media.seq = seq.wrapping_add(1);
        let rtp = build_rtp(
            &Rtp {
                payload_type: media.payload_type,
                marker: false,
                seq,
                timestamp: media.timestamp,
                ssrc: media.ssrc,
                payload,
            },
            Some(RTP_EXTENSION_PROFILE),
        );
        let wire = media.send.encrypt(&rtp)?;
        self.inner.socket.send_to(&wire, media.endpoint)?;
        Ok(())
    }

    pub fn recv_audio(&self, timeout: Duration) -> Option<Vec<u8>> {
        let deadline = Instant::now() + timeout;
        let mut st = self.inner.lock();
        loop {
            if let Some(p) = st.audio.pop_front() {
                return Some(p);
            }
            let now = Instant::now();
            if st.end.is_some() || now >= deadline {
                return None;
            }
            st = self
                .inner
                .cond
                .wait_timeout(st, deadline - now)
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
    }

    pub fn call_id(&self) -> String {
        self.inner.lock().cid.clone()
    }

    pub fn end(&self) -> Option<End> {
        self.inner.lock().end.clone()
    }

    pub fn wait_end(&self, timeout: Duration) -> Option<End> {
        let deadline = Instant::now() + timeout;
        let mut st = self.inner.lock();
        loop {
            let now = Instant::now();
            if st.end.is_some() || now >= deadline {
                return st.end.clone();
            }
            st = self
                .inner
                .cond
                .wait_timeout(st, deadline - now)
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
    }

    pub fn close(&self) {
        {
            let mut st = self.inner.lock();
            if st.closed {
                return;
            }
            let remote = matches!(st.end, Some(End::Remote { .. }));
            st.end.get_or_insert(End::Local);
            if !remote && st.setup_sent {
                let incoming = st.incoming.is_some();
                let body = schema::pack_rel_req(
                    if incoming { 1 } else { 2 },
                    if incoming { "responder" } else { "initiator" },
                );
                let dst = st.remote_cc_chan;
                let _ = self
                    .inner
                    .send_cc(&mut st, dst, cc::REL_REQ, &body, MSG_REL_REQ, None);
            }
            st.closed = true;
            self.inner.cond.notify_all();
        }
        let threads = std::mem::take(&mut *self.threads.lock().unwrap_or_else(|e| e.into_inner()));
        for t in threads {
            let _ = t.join();
        }
    }
}

impl Drop for Transport {
    fn drop(&mut self) {
        self.close();
    }
}
