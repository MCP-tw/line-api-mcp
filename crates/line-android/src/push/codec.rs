use line_core::thrift::compact;
use line_core::thrift::{CompactType, ThriftValue};
use std::collections::{BTreeMap, BTreeSet};

pub const PUSH_PATH: &str = "/PUSH/1/subs";
pub const SERVICES: &[u8] = &[10, 8, 9, 3, 6];
pub const SERVICE_TALK: u8 = 8;
pub const SERVICE_SQUARE: u8 = 3;
pub const SERVICE_CONTROL: u8 = 6;
pub const SERVICE_LIVETALK: u8 = 9;
pub const SERVICE_OA: u8 = 10;

pub const PING_CYCLE_DEFAULT: u16 = 30;
pub const MAX_SIGN_ON: usize = 5;
pub const SYNC_COUNT: i32 = 100;

pub const T_STATUS: u8 = 0;
pub const T_PING: u8 = 1;
pub const T_SIGN_ON_REQUEST: u8 = 2;
pub const T_SIGN_ON_RESPONSE: u8 = 3;
pub const T_PUSH: u8 = 4;

pub const NONE: u8 = 0;
pub const ACK: u8 = 1;
pub const ACK_REQUIRED: u8 = 2;

pub fn subscription_mask(services: &[u8]) -> u32 {
    let mut m = 0u32;
    for &s in services {
        m |= 1u32 << (s - 1);
    }
    m
}

pub fn push_query() -> BTreeMap<String, String> {
    let mut m = BTreeMap::new();
    m.insert("m".to_string(), subscription_mask(SERVICES).to_string());
    m
}

pub fn encode_frame(ptype: u8, payload: &[u8]) -> Result<Vec<u8>, String> {
    if payload.len() > 65535 {
        return Err(format!("Too large payload! size = {}", payload.len()));
    }
    let mut out = Vec::with_capacity(3 + payload.len());
    out.extend_from_slice(&(payload.len() as u16).to_be_bytes());
    out.push(ptype);
    out.extend_from_slice(payload);
    Ok(out)
}

#[derive(Default)]
pub struct FrameReader {
    buf: Vec<u8>,
}

impl FrameReader {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn feed(&mut self, data: &[u8]) -> Vec<(u8, Vec<u8>)> {
        self.buf.extend_from_slice(data);
        let mut out = Vec::new();
        while self.buf.len() >= 3 {
            let length = u16::from_be_bytes([self.buf[0], self.buf[1]]) as usize;
            let ptype = self.buf[2];
            if self.buf.len() < 3 + length {
                break;
            }
            let payload = self.buf[3..3 + length].to_vec();
            self.buf.drain(0..3 + length);
            out.push((ptype, payload));
        }
        out
    }
}

pub fn status_frame(foreground: bool, ping_interval: u16) -> Vec<u8> {
    let mut payload = Vec::with_capacity(3);
    payload.push(if foreground { 0 } else { 1 });
    payload.extend_from_slice(&ping_interval.to_be_bytes());
    encode_frame(T_STATUS, &payload).unwrap()
}

pub fn ping_frame(ping_type: u8, ping_id: u16) -> Vec<u8> {
    let mut payload = Vec::with_capacity(3);
    payload.push(ping_type);
    payload.extend_from_slice(&ping_id.to_be_bytes());
    encode_frame(T_PING, &payload).unwrap()
}

pub fn sign_on_request(request_id: u16, service: u8, payload: &[u8]) -> Result<Vec<u8>, String> {
    if payload.len() > 65535 {
        return Err("SignOn payload too large".to_string());
    }
    let mut body = Vec::with_capacity(6 + payload.len());
    body.extend_from_slice(&request_id.to_be_bytes());
    body.push(service);
    body.push(0);
    body.extend_from_slice(&(payload.len() as u16).to_be_bytes());
    body.extend_from_slice(payload);
    encode_frame(T_SIGN_ON_REQUEST, &body)
}

pub fn push_ack(service: u8, push_id: i32) -> Vec<u8> {
    let mut body = Vec::with_capacity(6);
    body.push(ACK);
    body.push(service);
    body.extend_from_slice(&push_id.to_be_bytes());
    encode_frame(T_PUSH, &body).unwrap()
}

pub fn control_retry_after(payload: &[u8]) -> Option<i64> {
    let text = std::str::from_utf8(payload).ok()?;
    let val: serde_json::Value = serde_json::from_str(text).ok()?;
    let obj = val.as_object()?;
    let n = match obj.get("retry-after")? {
        serde_json::Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64))?,
        serde_json::Value::String(s) => {
            let f: f64 = s.trim().parse().ok()?;
            f.is_finite().then_some(f as i64)?
        }
        _ => return None,
    };
    (n >= 0).then_some(n)
}

pub fn sync_request(
    last_revision: i64,
    last_global_revision: i64,
    last_individual_revision: i64,
    full_sync_reason: Option<i32>,
    last_partial_full_syncs: &BTreeMap<i32, i64>,
) -> Vec<u8> {
    let mut req_fields = vec![
        (1, ThriftValue::I64(last_revision)),
        (2, ThriftValue::I32(SYNC_COUNT)),
        (3, ThriftValue::I64(last_global_revision)),
        (4, ThriftValue::I64(last_individual_revision)),
    ];
    if let Some(reason) = full_sync_reason {
        req_fields.push((5, ThriftValue::I32(reason)));
    }
    let map_entries = last_partial_full_syncs
        .iter()
        .map(|(&k, &v)| (ThriftValue::I32(k), ThriftValue::I64(v)))
        .collect();
    req_fields.push((
        6,
        ThriftValue::Map(CompactType::I32, CompactType::I64, map_entries),
    ));

    compact::write_request("sync", &[(1, ThriftValue::Struct(req_fields))], 1)
}

pub struct IdPool {
    lo: u16,
    hi: u16,
    limit: usize,
    next: u16,
    used: BTreeSet<u16>,
}

impl IdPool {
    pub fn new(lo: u16, hi: u16, limit: usize) -> Self {
        Self {
            lo,
            hi,
            limit,
            next: lo,
            used: BTreeSet::new(),
        }
    }

    pub fn take(&mut self) -> Result<u16, String> {
        if self.used.len() >= self.limit {
            return Err("Too many concurrent requests.".to_string());
        }
        let mut i = self.next;
        while self.used.contains(&i) {
            i = if i == self.hi { self.lo } else { i + 1 };
        }
        self.used.insert(i);
        self.next = if i == self.hi { self.lo } else { i + 1 };
        Ok(i)
    }

    pub fn release(&mut self, id: u16) -> bool {
        self.used.remove(&id)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DecodedPacket {
    Status {
        foreground: bool,
        ping_interval: u16,
    },
    Ping {
        ping_type: u8,
        id: u16,
    },
    SignOnRequest {
        id: u16,
        service: u8,
        payload: Vec<u8>,
    },
    SignOnResponse {
        id: u16,
        fin: bool,
        payload: Vec<u8>,
    },
    Push {
        push_type: u8,
        service: u8,
        id: i32,
        payload: Vec<u8>,
    },
}

pub fn decode_packet(ptype: u8, payload: &[u8]) -> Option<DecodedPacket> {
    let known = |v: u8| {
        if matches!(v, NONE | ACK | ACK_REQUIRED) {
            v
        } else {
            NONE
        }
    };
    match ptype {
        T_STATUS if payload.len() >= 3 => Some(DecodedPacket::Status {
            foreground: payload[0] == 0,
            ping_interval: u16::from_be_bytes([payload[1], payload[2]]),
        }),
        T_PING if payload.len() >= 3 => Some(DecodedPacket::Ping {
            ping_type: known(payload[0]),
            id: u16::from_be_bytes([payload[1], payload[2]]),
        }),
        T_SIGN_ON_REQUEST if payload.len() >= 6 => {
            let id = u16::from_be_bytes([payload[0], payload[1]]);
            let service = payload[2];
            let n = u16::from_be_bytes([payload[4], payload[5]]) as usize;
            let end = (6 + n).min(payload.len());
            Some(DecodedPacket::SignOnRequest {
                id,
                service,
                payload: payload[6..end].to_vec(),
            })
        }
        T_SIGN_ON_RESPONSE if payload.len() >= 2 => {
            let v = u16::from_be_bytes([payload[0], payload[1]]);
            Some(DecodedPacket::SignOnResponse {
                id: v & 0x7FFF,
                fin: (v & 0x8000) != 0,
                payload: payload[2..].to_vec(),
            })
        }
        T_PUSH if payload.len() >= 6 => {
            let push_type = known(payload[0]);
            let service = payload[1];
            let id = i32::from_be_bytes([payload[2], payload[3], payload[4], payload[5]]);
            Some(DecodedPacket::Push {
                push_type,
                service,
                id,
                payload: payload[6..].to_vec(),
            })
        }
        _ => None,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SessionEvent {
    SignOn(u16, Vec<u8>),
    Push(u8, Vec<u8>),
    PingAck(u16),
    RetryAfter(i64),
}

pub struct SessionState {
    services: BTreeSet<u8>,
    pub sign_on: IdPool,
    pub pings: IdPool,
    parts: BTreeMap<u16, Vec<u8>>,
    pub ping_activity: u64,
}

impl SessionState {
    pub fn new(services: &[u8]) -> Self {
        Self {
            services: services.iter().copied().collect(),
            sign_on: IdPool::new(1, 32767, MAX_SIGN_ON),
            pings: IdPool::new(1, 65535, MAX_SIGN_ON),
            parts: BTreeMap::new(),
            ping_activity: 0,
        }
    }

    pub fn request(&mut self, service: u8, payload: &[u8]) -> Result<(u16, Vec<u8>), String> {
        let rid = self.sign_on.take()?;
        let frame = sign_on_request(rid, service, payload)?;
        Ok((rid, frame))
    }

    pub fn client_ping(&mut self) -> Result<(u16, Vec<u8>), String> {
        let pid = self.pings.take()?;
        Ok((pid, ping_frame(ACK_REQUIRED, pid)))
    }

    pub fn handle(&mut self, ptype: u8, payload: &[u8]) -> (Vec<Vec<u8>>, Vec<SessionEvent>) {
        let mut out = Vec::new();
        let mut events = Vec::new();
        let Some(p) = decode_packet(ptype, payload) else {
            return (out, events);
        };
        match p {
            DecodedPacket::Status { .. } | DecodedPacket::SignOnRequest { .. } => {}
            DecodedPacket::Ping { ping_type, id } => {
                self.ping_activity += 1;
                if ping_type == ACK {
                    if self.pings.release(id) {
                        events.push(SessionEvent::PingAck(id));
                    }
                } else if ping_type == ACK_REQUIRED {
                    out.push(ping_frame(ACK, id));
                }
            }
            DecodedPacket::SignOnResponse { id, fin, payload } => {
                if fin {
                    let mut data = self.parts.remove(&id).unwrap_or_default();
                    data.extend_from_slice(&payload);
                    if self.sign_on.release(id) {
                        events.push(SessionEvent::SignOn(id, data));
                    }
                } else {
                    self.parts
                        .entry(id)
                        .or_default()
                        .extend_from_slice(&payload);
                }
            }
            DecodedPacket::Push {
                push_type,
                service,
                id,
                payload,
            } => {
                if !self.services.contains(&service) {
                    return (out, events);
                }
                let retry_after = (service == SERVICE_CONTROL)
                    .then(|| control_retry_after(&payload))
                    .flatten();
                events.push(SessionEvent::Push(service, payload));
                events.extend(retry_after.map(SessionEvent::RetryAfter));
                if push_type == ACK_REQUIRED {
                    out.push(push_ack(service, id));
                }
            }
        }
        (out, events)
    }
}

pub const XK_PROTOCOL_ID: u8 = 0x92;

const fn build_leaf_table() -> [u8; 512] {
    let mut leaf = [0u8; 512];
    macro_rules! put {
        ($t:expr, [$($b:expr),+]) => {{
            let mut n: usize = 0;
            $(n = n * 2 + if $b == 0 { 1 } else { 2 };)+
            leaf[n] = $t;
        }};
    }
    put!(2, [1, 0, 1, 1]);
    put!(3, [1, 0, 1, 0, 1, 0, 0, 1]);
    put!(4, [1, 0, 1, 0, 1, 0, 0, 0]);
    put!(6, [1, 0, 1, 0, 1, 1, 1]);
    put!(8, [0, 1]);
    put!(10, [0, 0]);
    put!(11, [1, 0, 1, 0, 0]);
    put!(12, [1, 1, 0, 1]);
    put!(13, [1, 0, 1, 0, 1, 1, 0]);
    put!(14, [1, 0, 1, 0, 1, 0, 1]);
    put!(15, [1, 1, 0, 0]);
    put!(16, [1, 1, 1]);
    put!(17, [1, 0, 0]);
    leaf
}

static XK_LEAF: [u8; 512] = build_leaf_table();
const COMPACT_TO_TTYPE: [u8; 13] = [0, 2, 2, 3, 6, 8, 10, 4, 11, 15, 14, 13, 12];
const HEX_LOWER: &[u8; 16] = b"0123456789abcdef";

#[derive(Debug, Clone, PartialEq)]
pub enum XkValue {
    Bool(bool),
    Byte(i8),
    Double(f64),
    I16(i16),
    I32(i32),
    I64(i64),
    Bytes(Vec<u8>),
    Str(String),
    Struct(BTreeMap<i32, XkValue>),
    Map(Vec<(XkValue, XkValue)>),
    List(Vec<XkValue>),
}

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
#[error("{0}")]
pub struct XkDecodeError(pub String);

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
#[error("{}", format!("sync {kind}: code={} {message}", code.map_or_else(|| "None".into(), |c| c.to_string())).trim())]
pub struct SyncError {
    pub kind: String,
    pub code: Option<i32>,
    pub message: String,
}

fn jbit(s: u32) -> u64 {
    let v = 1u32 << (s & 31);
    (v as i32) as i64 as u64
}

pub struct XkReader<'a> {
    d: &'a [u8],
    pos: usize,
    c: i32,
    e: u64,
    cs: Vec<i32>,
    es: Vec<u64>,
    f: u8,
    g: Vec<u8>,
    h: usize,
    k: Vec<String>,
    m: i64,
}

impl<'a> XkReader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self {
            d: data,
            pos: 0,
            c: 0,
            e: 0,
            cs: Vec::new(),
            es: Vec::new(),
            f: 0,
            g: Vec::new(),
            h: 0,
            k: Vec::new(),
            m: 0,
        }
    }

    fn byte(&mut self) -> Result<u8, XkDecodeError> {
        if self.pos >= self.d.len() {
            return Err(XkDecodeError("unexpected end of data".to_string()));
        }
        let b = self.d[self.pos];
        self.pos += 1;
        Ok(b)
    }

    fn take(&mut self, n: usize) -> Result<&'a [u8], XkDecodeError> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| XkDecodeError("unexpected end of data".to_string()))?;
        if end > self.d.len() {
            return Err(XkDecodeError("unexpected end of data".to_string()));
        }
        let out = &self.d[self.pos..end];
        self.pos = end;
        Ok(out)
    }

    fn varint32(&mut self) -> Result<u32, XkDecodeError> {
        let mut v = 0u32;
        let mut shift = 0u32;
        loop {
            let b = self.byte()?;
            v |= ((b & 0x7F) as u32) << (shift & 31);
            if (b & 0x80) == 0 {
                return Ok(v);
            }
            shift = shift.wrapping_add(7);
        }
    }

    fn varint64(&mut self) -> Result<u64, XkDecodeError> {
        let mut v = 0u64;
        let mut shift = 0u32;
        loop {
            let b = self.byte()?;
            v |= ((b & 0x7F) as u64) << (shift & 63);
            if (b & 0x80) == 0 {
                return Ok(v);
            }
            shift = shift.wrapping_add(7);
        }
    }

    pub fn read_message_begin(&mut self) -> Result<(u8, i32), XkDecodeError> {
        if self.byte()? != XK_PROTOCOL_ID {
            return Err(XkDecodeError("Expected protocol id 92".to_string()));
        }
        let b = self.byte()?;
        if (b & 31) != 1 {
            return Err(XkDecodeError(format!(
                "Expected version 1 but got {}",
                b & 31
            )));
        }
        let mtype = (b >> 5) & 3;
        let seqid = self.varint32()? as i32;
        self.m = 0;
        self.h = 0;
        let n = self.varint32()? as i32;
        let bits = if n > 0 { self.take(n as usize)? } else { &[] };
        self.g.clear();
        let mut node = 0usize;
        for &byte in bits {
            let mut mask = 0x80u8;
            for _ in 0..8 {
                node = node * 2 + if (byte & mask) != 0 { 2 } else { 1 };
                if node >= XK_LEAF.len() {
                    return Err(XkDecodeError("bad type stream".to_string()));
                }
                if XK_LEAF[node] != 0 {
                    self.g.push(XK_LEAF[node]);
                    node = 0;
                }
                mask >>= 1;
            }
        }
        let count = self.varint32()? as i32;
        self.k.clear();
        for _ in 0..count.max(0) {
            let raw = self.take(17)?;
            let mut s = String::with_capacity(33);
            s.push(raw[0] as char);
            for &x in &raw[1..] {
                s.push(HEX_LOWER[((x >> 4) & 15) as usize] as char);
                s.push(HEX_LOWER[(x & 15) as usize] as char);
            }
            self.k.push(s);
        }
        Ok((mtype, seqid))
    }

    fn read_struct_begin(&mut self) -> Result<(), XkDecodeError> {
        self.cs.push(self.c);
        self.c = 0;
        self.es.push(self.e);
        self.e = self.varint64()?;
        Ok(())
    }

    fn read_struct_end(&mut self) {
        self.c = self.cs.pop().unwrap_or(0);
        self.e = self.es.pop().unwrap_or(0);
    }

    fn read_field_begin(&mut self) -> Result<(u8, i32), XkDecodeError> {
        let mut s = self.c;
        if s > 63 || (self.e >> (s as u32)) == 0 {
            return Ok((0, 0));
        }
        while s <= 63 {
            if (self.e & jbit(s as u32)) != 0 {
                self.c = s;
                break;
            }
            s += 1;
        }
        if self.h >= self.g.len() {
            return Err(XkDecodeError("type stream exhausted".to_string()));
        }
        let t = self.g[self.h];
        self.h += 1;
        self.f = t;
        let fid = self.c;
        self.c = fid + 1;
        Ok((if t == 16 || t == 17 { 11 } else { t }, fid))
    }

    fn read_i16(&mut self) -> Result<i16, XkDecodeError> {
        let v = self.varint32()?;
        let r = (((v & 1) as i32).wrapping_neg() ^ ((v >> 1) as i32)) as i16;
        Ok(r)
    }

    fn read_i32(&mut self) -> Result<i32, XkDecodeError> {
        let v = self.varint32()?;
        Ok(((v & 1) as i32).wrapping_neg() ^ ((v >> 1) as i32))
    }

    fn read_i64(&mut self) -> Result<i64, XkDecodeError> {
        let v = self.varint64()?;
        Ok(((v & 1) as i64).wrapping_neg() ^ ((v >> 1) as i64))
    }

    fn etype(code: u8) -> Result<u8, XkDecodeError> {
        COMPACT_TO_TTYPE
            .get(code as usize)
            .copied()
            .ok_or_else(|| XkDecodeError(format!("don't know what type: {code}")))
    }

    fn read_value(&mut self, t: u8) -> Result<XkValue, XkDecodeError> {
        match t {
            2 => Ok(XkValue::Bool(self.byte()? == 1)),
            3 => Ok(XkValue::Byte(self.byte()? as i8)),
            4 => {
                let b: [u8; 8] = self.take(8)?.try_into().unwrap();
                Ok(XkValue::Double(f64::from_le_bytes(b)))
            }
            6 => Ok(XkValue::I16(self.read_i16()?)),
            8 => Ok(XkValue::I32(self.read_i32()?)),
            10 => Ok(XkValue::I64(self.read_i64()?)),
            11 => {
                if self.f == 16 {
                    let delta = self.read_i64()?;
                    self.m = self.m.wrapping_add(delta);
                    Ok(XkValue::Str(self.m.to_string()))
                } else if self.f == 17 {
                    let idx = self.varint32()? as i32;
                    if idx < 0 || (idx as usize) >= self.k.len() {
                        return Err(XkDecodeError("dictionary index out of range".to_string()));
                    }
                    Ok(XkValue::Str(self.k[idx as usize].clone()))
                } else {
                    let n = self.varint32()? as i32;
                    let bytes = if n > 0 {
                        self.take(n as usize)?.to_vec()
                    } else {
                        Vec::new()
                    };
                    Ok(XkValue::Bytes(bytes))
                }
            }
            12 => Ok(XkValue::Struct(self.read_struct()?)),
            13 => {
                let size = self.varint32()? as i32;
                let b = if size != 0 { self.byte()? } else { 0 };
                let kt = Self::etype((b >> 4) & 15)?;
                let vt = Self::etype(b & 15)?;
                let mut entries = Vec::with_capacity(size.max(0) as usize);
                for _ in 0..size.max(0) {
                    let k = self.read_value(kt)?;
                    let v = self.read_value(vt)?;
                    entries.push((k, v));
                }
                Ok(XkValue::Map(entries))
            }
            14 | 15 => {
                let b = self.byte()?;
                let mut size = ((b >> 4) & 15) as i32;
                if size == 15 {
                    size = self.varint32()? as i32;
                }
                let et = Self::etype(b & 15)?;
                let mut items = Vec::with_capacity(size.max(0) as usize);
                for _ in 0..size.max(0) {
                    items.push(self.read_value(et)?);
                }
                Ok(XkValue::List(items))
            }
            _ => Err(XkDecodeError(format!("cannot read type {t}"))),
        }
    }

    pub fn read_struct(&mut self) -> Result<BTreeMap<i32, XkValue>, XkDecodeError> {
        self.read_struct_begin()?;
        let mut out = BTreeMap::new();
        loop {
            let (t, fid) = self.read_field_begin()?;
            if t == 0 {
                break;
            }
            out.insert(fid, self.read_value(t)?);
        }
        self.read_struct_end();
        Ok(out)
    }
}

pub fn decode_message(data: &[u8]) -> Result<(u8, i32, BTreeMap<i32, XkValue>), XkDecodeError> {
    let mut r = XkReader::new(data);
    let (mtype, seqid) = r.read_message_begin()?;
    Ok((mtype, seqid, r.read_struct()?))
}

pub fn decode_sync_result(data: &[u8]) -> Result<BTreeMap<i32, XkValue>, SyncError> {
    let (mtype, seqid, res) = decode_message(data).map_err(|e| SyncError {
        kind: "decode_error".to_string(),
        code: None,
        message: e.0,
    })?;
    if mtype == 3 {
        let code = match res.get(&2) {
            Some(XkValue::I32(c)) => Some(*c),
            _ => None,
        };
        let msg = match res.get(&1) {
            Some(XkValue::Bytes(b)) => String::from_utf8_lossy(b).into_owned(),
            Some(XkValue::Str(s)) => s.clone(),
            _ => String::new(),
        };
        return Err(SyncError {
            kind: "TApplicationException".to_string(),
            code,
            message: msg,
        });
    }
    if seqid != 1 {
        return Err(SyncError {
            kind: "out of sequence".to_string(),
            code: None,
            message: format!("expected 1 but got {seqid}"),
        });
    }
    if let Some(XkValue::Struct(s)) = res.get(&0) {
        return Ok(s.clone());
    }
    if let Some(XkValue::Struct(exc)) = res.get(&1) {
        let code = match exc.get(&1) {
            Some(XkValue::I32(c)) => Some(*c),
            _ => None,
        };
        let reason = match exc.get(&2) {
            Some(XkValue::Bytes(b)) => String::from_utf8_lossy(b).into_owned(),
            Some(XkValue::Str(s)) => s.clone(),
            _ => String::new(),
        };
        return Err(SyncError {
            kind: "TalkException".to_string(),
            code,
            message: reason,
        });
    }
    Err(SyncError {
        kind: "unknown result".to_string(),
        code: None,
        message: "sync failed: unknown result".to_string(),
    })
}

impl From<&XkValue> for ThriftValue {
    fn from(v: &XkValue) -> Self {
        match v {
            XkValue::Bool(b) => ThriftValue::Bool(*b),
            XkValue::Byte(n) => ThriftValue::Byte(*n),
            XkValue::Double(d) => ThriftValue::Double(*d),
            XkValue::I16(n) => ThriftValue::I16(*n),
            XkValue::I32(n) => ThriftValue::I32(*n),
            XkValue::I64(n) => ThriftValue::I64(*n),
            XkValue::Bytes(b) => ThriftValue::Binary(b.clone()),
            XkValue::Str(s) => ThriftValue::String(s.clone()),
            XkValue::Struct(fields) => ThriftValue::Struct(
                fields
                    .iter()
                    .map(|(id, v)| (*id as i16, v.into()))
                    .collect(),
            ),
            XkValue::Map(entries) => ThriftValue::Map(
                CompactType::Binary,
                CompactType::Binary,
                entries.iter().map(|(k, v)| (k.into(), v.into())).collect(),
            ),
            XkValue::List(items) => {
                ThriftValue::List(CompactType::Binary, items.iter().map(Into::into).collect())
            }
        }
    }
}
