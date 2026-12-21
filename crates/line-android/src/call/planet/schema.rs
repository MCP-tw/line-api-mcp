use super::proto::{decode, Fields, Pb, ProtoError};

pub mod cc {
    pub const SETUP_REQ: u32 = 1;
    pub const SETUP_RSP: u32 = 2;
    pub const VERIFY_REQ: u32 = 3;
    pub const VERIFY_RSP: u32 = 4;
    pub const CONN_REQ: u32 = 5;
    pub const CONN_RSP: u32 = 6;
    pub const REL_REQ: u32 = 7;
    pub const REL_RSP: u32 = 8;
    pub const INFO_REQ: u32 = 17;
    pub const INFO_RSP: u32 = 18;
}

pub mod mc {
    pub const JOIN_REQ: u32 = 9;
    pub const JOIN_RSP: u32 = 10;
    pub const CHANGE_REQ: u32 = 11;
    pub const CHANGE_RSP: u32 = 12;
    pub const CHECK_RPT: u32 = 13;
    pub const DATA_REQ: u32 = 16;
    pub const DATA_RSP: u32 = 17;
}

pub const KIND_SC: u32 = 2;
pub const KIND_CC: u32 = 3;
pub const KIND_MC: u32 = 4;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct MsgHdr {
    pub user_id: String,
    pub msg_id: u32,
    pub sess_id: Vec<u8>,
    pub tran_id: Vec<u8>,
    pub tran_seq: u32,
    pub loc_nonce: u64,
    pub rmt_nonce: u64,
}

pub fn pack_msg_hdr(h: &MsgHdr) -> Vec<u8> {
    let mut b = Pb::new();
    b.str(1, &h.user_id).uint(2, h.msg_id.into());
    if !h.sess_id.is_empty() {
        b.bytes(3, &h.sess_id);
    }
    b.bytes(4, &h.tran_id)
        .uint(5, h.tran_seq.into())
        .uint(6, h.loc_nonce);
    if h.rmt_nonce != 0 {
        b.uint(7, h.rmt_nonce);
    }
    b.build()
}

pub fn decode_msg_hdr(bytes: &[u8]) -> Result<MsgHdr, ProtoError> {
    let f = decode(bytes)?;
    Ok(MsgHdr {
        user_id: f.str(1).unwrap_or_default(),
        msg_id: f.uint(2).unwrap_or_default() as u32,
        sess_id: f.bytes(3).unwrap_or_default().to_vec(),
        tran_id: f.bytes(4).unwrap_or_default().to_vec(),
        tran_seq: f.uint(5).unwrap_or_default() as u32,
        loc_nonce: f.uint(6).unwrap_or_default(),
        rmt_nonce: f.uint(7).unwrap_or_default(),
    })
}

pub fn pack_msg(hdr: &MsgHdr, kind: u32, data: &[u8]) -> Vec<u8> {
    Pb::new()
        .bytes(1, &pack_msg_hdr(hdr))
        .bytes(kind, data)
        .build()
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ChanMsg {
    pub cid: String,
    pub src_chan_id: u64,
    pub dst_chan_id: u64,
    pub tag: u32,
    pub body: Vec<u8>,
}

pub fn pack_chan_msg(cid: &str, src: u64, dst: u64, tag: u32, body: &[u8]) -> Vec<u8> {
    let mut hdr = Pb::new();
    hdr.str(1, cid).uint(2, src);
    if dst != 0 {
        hdr.uint(3, dst);
    }
    Pb::new()
        .bytes(1, &hdr.build())
        .bytes(2, &Pb::new().bytes(tag, body).build())
        .build()
}

fn decode_chan_msg(bytes: &[u8]) -> Result<ChanMsg, ProtoError> {
    let f = decode(bytes)?;
    let mut out = ChanMsg::default();
    if let Some(h) = f.bytes(1) {
        let h = decode(h)?;
        out.cid = h.str(1).unwrap_or_default();
        out.src_chan_id = h.uint(2).unwrap_or_default();
        out.dst_chan_id = h.uint(3).unwrap_or_default();
    }
    if let Some(body) = f.bytes(2) {
        if let Some((tag, super::proto::Value::Bytes(b))) = decode(body)?.0.first() {
            out.tag = *tag;
            out.body = b.to_vec();
        }
    }
    Ok(out)
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PlanetMsg {
    pub hdr: Option<MsgHdr>,
    pub sc: Option<Vec<u8>>,
    pub cc: Option<ChanMsg>,
    pub mc: Option<ChanMsg>,
}

pub fn decode_msg(bytes: &[u8]) -> Result<PlanetMsg, ProtoError> {
    let f = decode(bytes)?;
    Ok(PlanetMsg {
        hdr: f.bytes(1).map(decode_msg_hdr).transpose()?,
        sc: f.bytes(KIND_SC).map(<[u8]>::to_vec),
        cc: f.bytes(KIND_CC).map(decode_chan_msg).transpose()?,
        mc: f.bytes(KIND_MC).map(decode_chan_msg).transpose()?,
    })
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct UserAgent {
    pub os_name: String,
    pub os_version: String,
    pub device_name: String,
    pub app_version: Option<String>,
    pub engine_version: Option<String>,
    pub app_release_info: Option<String>,
    pub manufacturer: Option<String>,
}

pub fn pack_user_agent(ua: &UserAgent) -> Vec<u8> {
    Pb::new()
        .str(1, &ua.os_name)
        .str(2, &ua.os_version)
        .str(3, &ua.device_name)
        .opt_str(5, ua.app_version.as_deref())
        .opt_str(6, ua.engine_version.as_deref())
        .opt_str(7, ua.app_release_info.as_deref())
        .opt_str(8, ua.manufacturer.as_deref())
        .build()
}

pub fn pack_feature(feature: u64, enabled: bool, state: u64) -> Vec<u8> {
    Pb::new()
        .uint(1, feature)
        .bool(2, enabled)
        .uint(3, state)
        .build()
}

pub fn default_features() -> Vec<Vec<u8>> {
    vec![
        pack_feature(16, true, 0),
        pack_feature(17, false, 0),
        pack_feature(0, false, 0),
    ]
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OfferMaterial {
    pub media_pub_key: [u8; 33],
    pub media_key_id: u32,
    pub media_nonce: [u8; 16],
    pub media_secret: [u8; 30],
}

fn pair(a: u64, b: u64) -> Vec<u8> {
    Pb::new().uint(1, a).uint(2, b).build()
}

fn offer_path(rtp_id: u64, rtp_port: u64, rtcp_id: u64, rtp_pair: u64, rtcp_pair: u64) -> Vec<u8> {
    Pb::new()
        .uint(1, rtp_id)
        .uint(11, rtp_port)
        .bytes(12, &pair(67, rtp_pair))
        .uint(61, rtcp_id)
        .bytes(62, &pair(67, rtcp_pair))
        .build()
}

fn offer_codec(
    name: &str,
    enabled: u64,
    bitrate: u64,
    video: Option<(u64, u64)>,
    kind: u64,
) -> Vec<u8> {
    let mut b = Pb::new();
    b.str(1, name).uint(2, 3).uint(3, enabled).uint(4, bitrate);
    if let Some((fps, profile)) = video {
        b.uint(5, fps).uint(6, profile);
    }
    b.uint(50, kind).build()
}

fn av_offer(codec: &[u8], path: &[u8], rtp_port: u64, rtcp_id: u64) -> Vec<u8> {
    let nested = Pb::new()
        .uint(1, 127)
        .bytes(2, path)
        .uint(11, rtp_port)
        .uint(61, rtcp_id)
        .build();
    Pb::new()
        .bytes(1, codec)
        .bytes(2, path)
        .bytes(3, &nested)
        .build()
}

pub fn pack_offer(m: &OfferMaterial, answer: bool) -> Vec<u8> {
    let d = u64::from(answer);
    let path = |rtp_id, base| offer_path(rtp_id, base + d, base + 100 + d, 6801 + d, 13601 + d);
    let audio = av_offer(
        &offer_codec("A", 1, 32, None, 1),
        &path(96, 101),
        101 + d,
        201 + d,
    );
    let video_mode = if answer { (10, 1) } else { (24, 2) };
    let video = av_offer(
        &offer_codec("V", 0, 800, Some(video_mode), 2),
        &path(97, 111),
        111 + d,
        211 + d,
    );
    let data = Pb::new()
        .bytes(1, &offer_codec("D", 1, 2000, None, 6))
        .bytes(2, &path(98, 121))
        .bytes(51, &pair(0, 2))
        .build();
    let sec_a = Pb::new()
        .bytes(1, &m.media_pub_key)
        .uint(2, m.media_key_id.into())
        .bytes(3, &m.media_nonce)
        .build();
    let mut out = Pb::new();
    out.bytes(1, &audio)
        .bytes(1, &video)
        .bytes(1, &data)
        .bytes(2, &Pb::new().bytes(3, &sec_a).build());
    if !answer {
        let sec_b = Pb::new().bytes(1, &m.media_secret).build();
        out.bytes(2, &Pb::new().bytes(2, &sec_b).build());
    }
    out.bytes(3, &pair(0, 3)).build()
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct MediaRecord {
    pub name: Option<String>,
    pub enabled: Option<u64>,
    pub kind: Option<u64>,
    pub rtp_id: Option<u64>,
    pub rtp_port: Option<u64>,
    pub rtcp_id: Option<u64>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Offer {
    pub media: Vec<MediaRecord>,
    pub media_pub_key: Option<Vec<u8>>,
    pub media_key_id: Option<u32>,
    pub media_nonce: Option<Vec<u8>>,
    pub media_secret: Option<Vec<u8>>,
    pub version: Option<(u64, u64)>,
}

impl Offer {
    pub fn audio(&self) -> Option<&MediaRecord> {
        let usable = |m: &&MediaRecord| m.enabled != Some(0) && m.rtp_id.is_some();
        self.media
            .iter()
            .filter(usable)
            .find(|m| m.name.as_deref() == Some("A"))
            .or_else(|| self.media.iter().filter(usable).find(|m| m.kind == Some(1)))
    }
}

pub fn decode_offer(bytes: &[u8]) -> Result<Offer, ProtoError> {
    let mut out = Offer::default();
    for (tag, v) in decode(bytes)?.0 {
        let super::proto::Value::Bytes(v) = v else {
            continue;
        };
        if !(1..=3).contains(&tag) {
            continue;
        }
        let f = decode(v)?;
        match tag {
            1 => {
                let codec = f.bytes(1).map(decode).transpose()?.unwrap_or_default();
                let path = f.bytes(2).map(decode).transpose()?.unwrap_or_default();
                out.media.push(MediaRecord {
                    name: codec.str(1),
                    enabled: codec.uint(3),
                    kind: codec.uint(50),
                    rtp_id: path.uint(1),
                    rtp_port: path.uint(11),
                    rtcp_id: path.uint(61),
                });
            }
            2 => {
                if let Some(a) = f.bytes(3) {
                    let a = decode(a)?;
                    out.media_pub_key = a.bytes(1).map(<[u8]>::to_vec);
                    out.media_key_id = a.uint(2).map(|v| v as u32);
                    out.media_nonce = a.bytes(3).map(<[u8]>::to_vec);
                }
                if let Some(b) = f.bytes(2) {
                    out.media_secret = decode(b)?.bytes(1).map(<[u8]>::to_vec);
                }
            }
            3 => out.version = Some((f.uint(1).unwrap_or(0), f.uint(2).unwrap_or(0))),
            _ => {}
        }
    }
    Ok(out)
}

pub struct SetupReq<'a> {
    pub initiator: &'a str,
    pub responder: &'a str,
    pub i_zone: Option<&'a str>,
    pub r_zone: Option<&'a str>,
    pub ua: &'a [u8],
    pub dev_id: &'a str,
    pub offer: &'a [u8],
    pub credential: &'a [u8],
    pub stid: Option<&'a str>,
}

pub const AUDIO_SERVICE_KEY: &str = "freecall.audio";

pub fn pack_setup_req(r: &SetupReq) -> Vec<u8> {
    let mut b = Pb::new();
    b.str(1, r.initiator)
        .str(2, r.responder)
        .opt_str(3, r.i_zone)
        .opt_str(4, r.r_zone)
        .bytes(5, r.ua)
        .str(6, r.dev_id)
        .uint(7, 1);
    for c in [1, 2, 3, 6, 7] {
        b.uint(8, c);
    }
    b.bytes(9, r.offer)
        .bytes(10, r.credential)
        .bool(11, false)
        .str(12, AUDIO_SERVICE_KEY)
        .uint(14, 1)
        .opt_str(21, r.stid);
    for f in default_features() {
        b.bytes(25, &f);
    }
    b.bool(53, false).bool(105, false).build()
}

pub struct VerifyReq<'a> {
    pub initiator: &'a str,
    pub responder: &'a str,
    pub i_zone: &'a str,
    pub r_zone: &'a str,
    pub ua: &'a [u8],
    pub dev_id: &'a str,
    pub credential: &'a [u8],
}

pub fn pack_verify_req(r: &VerifyReq) -> Vec<u8> {
    let mut b = Pb::new();
    b.str(1, r.initiator)
        .str(2, r.responder)
        .str(3, r.i_zone)
        .str(4, r.r_zone)
        .bytes(5, r.ua)
        .str(6, r.dev_id)
        .uint(7, 1);
    for c in [1, 2, 3, 6, 7] {
        b.uint(8, c);
    }
    b.bytes(9, r.credential)
        .str(10, AUDIO_SERVICE_KEY)
        .uint(12, 1)
        .bool(105, false)
        .build()
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Reply {
    pub result: Option<u64>,
    pub rel_code: Option<u64>,
    pub alive_rpt_interval: Option<u64>,
    pub offer: Option<Vec<u8>>,
    pub m_chan_id: Option<u64>,
    pub m_addr: Option<Addr>,
}

pub fn decode_setup_rsp(bytes: &[u8]) -> Result<Reply, ProtoError> {
    let f = decode(bytes)?;
    Ok(Reply {
        result: f.uint(1),
        rel_code: f.uint(2),
        alive_rpt_interval: f.uint(101),
        ..Reply::default()
    })
}

pub fn decode_verify_rsp(bytes: &[u8]) -> Result<Reply, ProtoError> {
    let f = decode(bytes)?;
    Ok(Reply {
        result: f.uint(1),
        rel_code: f.uint(2),
        offer: f.bytes(6).map(<[u8]>::to_vec),
        ..Reply::default()
    })
}

pub fn decode_conn_rsp(bytes: &[u8]) -> Result<Reply, ProtoError> {
    let f = decode(bytes)?;
    Ok(Reply {
        result: f.uint(1),
        rel_code: f.uint(2),
        m_chan_id: f.uint(4),
        m_addr: f.bytes(101).map(decode_addr).transpose()?,
        ..Reply::default()
    })
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Addr {
    pub ver: Option<u64>,
    pub trpt: Option<u64>,
    pub ip: Option<String>,
    pub ports: Option<String>,
    pub port: Option<u64>,
}

pub fn decode_addr(bytes: &[u8]) -> Result<Addr, ProtoError> {
    let f = decode(bytes)?;
    Ok(Addr {
        ver: f.uint(1),
        trpt: f.uint(2),
        ip: f.str(3),
        ports: f.str(4),
        port: f.uint(5),
    })
}

impl Addr {
    pub fn endpoint(&self) -> Option<(String, u16)> {
        let ip = self.ip.clone().filter(|ip| !ip.is_empty())?;
        if !matches!(self.trpt, None | Some(0) | Some(1)) {
            return None;
        }
        let port = match self.port {
            Some(p) => p,
            None => {
                let ports = self.ports.as_deref()?;
                let digits: String = ports
                    .chars()
                    .skip_while(|c| !c.is_ascii_digit())
                    .take_while(char::is_ascii_digit)
                    .collect();
                digits.parse().ok()?
            }
        };
        let port = u16::try_from(port).ok().filter(|&p| p > 0)?;
        Some((ip, port))
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ConnReq {
    pub answer: Option<Vec<u8>>,
    pub m_chan_id: Option<u64>,
    pub net_type: Option<u64>,
    pub unavail_to_sec: Option<u64>,
    pub m_addr: Option<Addr>,
    pub ue_public_addr: Option<Addr>,
    pub offer: Option<Vec<u8>>,
    pub svc: Svc,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Svc {
    pub svc_id: Option<String>,
    pub tgt_svc_id: Option<String>,
    pub inter_domain: Option<bool>,
}

impl Svc {
    fn read(f: &Fields) -> Self {
        Self {
            svc_id: f.str(151),
            tgt_svc_id: f.str(152),
            inter_domain: f.bool(153),
        }
    }

    fn write(&self, b: &mut Pb) {
        b.opt_str(151, self.svc_id.as_deref())
            .opt_str(152, self.tgt_svc_id.as_deref())
            .opt_bool(153, self.inter_domain);
    }
}

pub fn decode_conn_req(bytes: &[u8]) -> Result<ConnReq, ProtoError> {
    let f = decode(bytes)?;
    Ok(ConnReq {
        answer: f.bytes(1).map(<[u8]>::to_vec),
        m_chan_id: f.uint(2),
        net_type: f.uint(3),
        unavail_to_sec: f.uint(4),
        m_addr: f.bytes(101).map(decode_addr).transpose()?,
        ue_public_addr: f.bytes(103).map(decode_addr).transpose()?,
        offer: f.bytes(104).map(<[u8]>::to_vec),
        svc: Svc::read(&f),
    })
}

pub fn pack_answer_conn_req(answer: &[u8], m_chan_id: u64, ua: &[u8]) -> Vec<u8> {
    let mut b = Pb::new();
    b.bytes(1, answer)
        .uint(2, m_chan_id)
        .uint(3, 1)
        .uint(4, 120);
    for f in default_features() {
        b.bytes(8, &f);
    }
    b.bytes(9, ua).bool(51, false).build()
}

pub fn pack_conn_rsp(m_chan_id: u64, req: &ConnReq, ua: &[u8]) -> Vec<u8> {
    let mut b = Pb::new();
    b.uint(1, 0)
        .uint(4, m_chan_id)
        .uint(5, req.net_type.unwrap_or(1))
        .uint(6, req.unavail_to_sec.unwrap_or(120))
        .bytes(7, ua);
    req.svc.write(&mut b);
    b.build()
}

pub fn pack_exchange_info_req(source: &str, target: &str, svc: &Svc) -> Vec<u8> {
    let mut b = Pb::new();
    b.str(1, "exchange_app_str_data")
        .bytes(2, b"{\"csv\":1}\0")
        .str(4, source)
        .bytes(6, &Pb::new().str(1, target).build());
    svc.write(&mut b);
    b.build()
}

pub fn pack_info_rsp(req: &[u8]) -> Result<Vec<u8>, ProtoError> {
    let f = decode(req)?;
    let mut b = Pb::new();
    b.uint(1, 0).opt_str(4, f.str(1).as_deref());
    if let Some(body) = f.bytes(2) {
        b.bytes(5, body);
    }
    Svc::read(&f).write(&mut b);
    Ok(b.build())
}

pub fn pack_rel_req(rel_code: u64, releaser: &str) -> Vec<u8> {
    Pb::new()
        .uint(1, rel_code)
        .str(3, releaser)
        .uint(4, 1)
        .build()
}

pub fn decode_rel_req(bytes: &[u8]) -> Result<(Option<u64>, Option<String>), ProtoError> {
    let f = decode(bytes)?;
    Ok((f.uint(1), f.str(3)))
}

pub fn rel_rsp() -> Vec<u8> {
    Pb::new().uint(1, 0).build()
}

pub fn keepalive(ts_ms: u64) -> Vec<u8> {
    let inner = Pb::new().fixed64(1, ts_ms).bool(2, false).build();
    Pb::new().bytes(1, &inner).build()
}

pub fn bepi_channel_open(token: u64) -> Vec<u8> {
    let inner = Pb::new().fixed64(1, token).build();
    let mid = Pb::new().bytes(3, &inner).build();
    Pb::new().bytes(2, &mid).build()
}

pub fn strm_spec() -> Vec<u8> {
    let state = Pb::new().bool(1, false).uint(2, 0).build();
    let strm = |ssrc, bitrate: &[u8], retx: &[u8], fec: &[u64], ptime| {
        let mut b = Pb::new();
        b.uint(1, ssrc).bytes(2, bitrate).bytes(3, &state);
        if let Some(p) = ptime {
            b.uint(5, p);
        }
        let mut f = Pb::new();
        for t in fec {
            f.uint(1, *t);
        }
        b.bytes(6, retx).bytes(7, &f.build()).build()
    };
    let tx = |ssrc, retx: &[u8]| {
        Pb::new()
            .uint(1, ssrc)
            .bytes(2, &state)
            .bytes(3, retx)
            .build()
    };
    let retx_off = Pb::new().bool(1, false).build();
    let link = Pb::new()
        .uint(1, 886)
        .uint(2, 3000)
        .float(3, 0.2)
        .uint(4, 200)
        .build();
    Pb::new()
        .bytes(
            1,
            &strm(
                102,
                &Pb::new().uint(3, 32).build(),
                &Pb::new()
                    .bool(1, true)
                    .uint(2, 40)
                    .uint(3, 0)
                    .uint(3, 0)
                    .uint(3, 20)
                    .build(),
                &[],
                Some(40),
            ),
        )
        .bytes(
            1,
            &strm(
                112,
                &Pb::new().uint(1, 100).uint(2, 1200).uint(3, 800).build(),
                &retx_off,
                &[0, 1, 10],
                None,
            ),
        )
        .bytes(
            1,
            &strm(122, &Pb::new().uint(2, 2000).build(), &retx_off, &[], None),
        )
        .uint(2, 200)
        .uint(3, 1)
        .bool(5, true)
        .bytes(6, &tx(202, &Pb::new().bool(1, true).uint(2, 300).build()))
        .bytes(6, &tx(212, &Pb::new().bool(1, false).build()))
        .bytes(7, &link)
        .build()
}

pub fn data_session_payload(body: &[u8]) -> Vec<u8> {
    let len = body.len() as u16;
    let mut out = vec![0, 2, 0, 0, (len >> 8) as u8, len as u8, 0, 0];
    out.extend_from_slice(body);
    out.resize(out.len() + (4 - body.len() % 4) % 4, 0);
    out
}

pub fn pack_mc_data_rsp(dispatch_id: u64) -> Vec<u8> {
    Pb::new()
        .uint(1, 0)
        .uint(2, 0)
        .uint(4, dispatch_id)
        .bytes(5, &data_session_payload(&strm_spec()))
        .build()
}

pub fn decode_mc_dispatch_id(bytes: &[u8]) -> Result<u64, ProtoError> {
    Ok(decode(bytes)?.uint(3).unwrap_or(0))
}

pub fn pack_mc_session_rsp() -> Vec<u8> {
    Pb::new().uint(1, 0).bytes(17, &strm_spec()).build()
}

pub fn pack_mc_check_rpt() -> Vec<u8> {
    Pb::new().bytes(17, &strm_spec()).build()
}
