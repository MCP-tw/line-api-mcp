use std::collections::{HashMap, HashSet};
use std::io::{self, ErrorKind, Read};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use flate2::read::MultiGzDecoder;

use super::hpack::{Decoder, Encoder, Header};
use super::wire::{TlsWire, Wire};
use super::{split_url, Response};

pub const INITIAL_WINDOW_SIZE: u32 = 16_777_216;
pub const DEFAULT_WINDOW: u32 = 65_535;
const PREFACE: &[u8] = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n";
const KEEP_ALIVE: Duration = Duration::from_secs(60);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
const DEFAULT_MAX_FRAME: usize = 16384;
const ORDER: [&str; 8] = [
    "user-agent",
    "x-line-access",
    "x-line-application",
    "x-lal",
    "x-lpv",
    "content-type",
    "content-length",
    "accept-encoding",
];
const CONNECTION_HEADERS: [&str; 5] = [
    "connection",
    "proxy-connection",
    "keep-alive",
    "transfer-encoding",
    "upgrade",
];

const DATA: u8 = 0;
const HEADERS: u8 = 1;
const RST_STREAM: u8 = 3;
const SETTINGS: u8 = 4;
const PUSH_PROMISE: u8 = 5;
const PING: u8 = 6;
const GOAWAY: u8 = 7;
const WINDOW_UPDATE: u8 = 8;
const CONTINUATION: u8 = 9;

const END_STREAM: u8 = 0x1;
const ACK: u8 = 0x1;
const END_HEADERS: u8 = 0x4;
const PADDED: u8 = 0x8;
const PRIORITY: u8 = 0x20;

const SETTINGS_HEADER_TABLE_SIZE: u16 = 1;
const SETTINGS_INITIAL_WINDOW_SIZE: u16 = 4;
const SETTINGS_MAX_FRAME_SIZE: u16 = 5;
const STREAM_CLOSED: u32 = 5;

fn frame(kind: u8, flags: u8, sid: u32, payload: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(9 + payload.len());
    out.extend_from_slice(&(payload.len() as u32).to_be_bytes()[1..]);
    out.extend_from_slice(&[kind, flags]);
    out.extend_from_slice(&sid.to_be_bytes());
    out.extend_from_slice(payload);
    out
}

pub fn preface_settings() -> Vec<u8> {
    let mut payload = SETTINGS_INITIAL_WINDOW_SIZE.to_be_bytes().to_vec();
    payload.extend_from_slice(&INITIAL_WINDOW_SIZE.to_be_bytes());
    [PREFACE, &frame(SETTINGS, 0, 0, &payload)].concat()
}

pub fn window_update() -> Vec<u8> {
    window_update_frame(0, INITIAL_WINDOW_SIZE - DEFAULT_WINDOW)
}

fn window_update_frame(sid: u32, increment: u32) -> Vec<u8> {
    frame(WINDOW_UPDATE, 0, sid, &increment.to_be_bytes())
}

fn rst_frame(sid: u32, code: u32) -> Vec<u8> {
    frame(RST_STREAM, 0, sid, &code.to_be_bytes())
}

pub fn ordered_headers(headers: &[(String, String)], own_first: &[&str]) -> Vec<(String, String)> {
    let mut low: Vec<(String, String)> = Vec::new();
    for (k, v) in headers {
        let k = k.to_ascii_lowercase();
        match low.iter_mut().find(|(n, _)| *n == k) {
            Some(entry) => entry.1 = v.clone(),
            None => low.push((k, v.clone())),
        }
    }
    let get = |name: &str| low.iter().find(|(n, _)| n == name).cloned();
    let first: Vec<(String, String)> = own_first.iter().filter_map(|k| get(k)).collect();
    let is_first = |k: &str| first.iter().any(|(n, _)| n == k);
    let mut out = first.clone();
    out.extend(
        low.iter()
            .filter(|(k, _)| !ORDER.contains(&k.as_str()) && !is_first(k))
            .cloned(),
    );
    out.extend(ORDER.iter().filter(|k| !is_first(k)).filter_map(|k| get(k)));
    out
}

fn closed_error() -> io::Error {
    io::Error::new(ErrorKind::ConnectionAborted, "connection closed")
}

fn stream_closed_error() -> io::Error {
    io::Error::new(ErrorKind::NotConnected, "StreamClosedError")
}

struct WindowManager {
    max: i64,
    current: i64,
    processed: i64,
}

impl WindowManager {
    fn new(size: u32) -> Self {
        Self {
            max: size as i64,
            current: size as i64,
            processed: 0,
        }
    }

    fn consumed(&mut self, n: usize) {
        self.current -= n as i64;
    }

    fn opened(&mut self, n: u32) {
        self.current += n as i64;
        self.max = self.max.max(self.current);
    }

    fn process(&mut self, n: usize) -> Option<u32> {
        self.processed += n as i64;
        if self.processed == 0 {
            return None;
        }
        let starving = self.current == 0 && self.processed > 1024.min(self.max / 4);
        if !starving && self.processed < self.max / 2 {
            return None;
        }
        let increment = self.processed.min(self.max - self.current);
        self.processed = 0;
        self.current += increment;
        (increment > 0).then_some(increment as u32)
    }
}

struct H2Stream {
    out_window: i64,
    inbound: WindowManager,
    local_closed: bool,
    remote_closed: bool,
    responded: bool,
}

#[derive(Default)]
pub struct Stream {
    pub status: Option<u16>,
    pub headers: Vec<(String, String)>,
    pub data: Vec<u8>,
    pub ended: bool,
    error: Option<(ErrorKind, String)>,
}

enum Event {
    Response(u32, Vec<Header>),
    Data(u32, Vec<u8>, usize),
    Ended(u32),
    Reset(u32, u32),
    Terminated,
}

struct Block {
    kind: u8,
    sid: u32,
    end_stream: bool,
    data: Vec<u8>,
}

struct State {
    streams: HashMap<u32, Stream>,
    h2: HashMap<u32, H2Stream>,
    reset_sent: HashSet<u32>,
    closed: bool,
    last_used: Instant,
    next_id: u32,
    encoder: Encoder,
    decoder: Decoder,
    conn_out: i64,
    conn_in: WindowManager,
    remote_window: i64,
    max_frame: usize,
    inbox: Vec<u8>,
    block: Option<Block>,
    out: Vec<u8>,
}

impl State {
    fn new() -> Self {
        let mut conn_in = WindowManager::new(DEFAULT_WINDOW);
        conn_in.opened(INITIAL_WINDOW_SIZE - DEFAULT_WINDOW);
        Self {
            streams: HashMap::new(),
            h2: HashMap::new(),
            reset_sent: HashSet::new(),
            closed: false,
            last_used: Instant::now(),
            next_id: 1,
            encoder: Encoder::default(),
            decoder: Decoder::default(),
            conn_out: DEFAULT_WINDOW as i64,
            conn_in,
            remote_window: DEFAULT_WINDOW as i64,
            max_frame: DEFAULT_MAX_FRAME,
            inbox: Vec::new(),
            block: None,
            out: Vec::new(),
        }
    }

    fn receive(&mut self, data: &[u8]) -> io::Result<Vec<Event>> {
        self.inbox.extend_from_slice(data);
        let mut events = Vec::new();
        let mut pos = 0;
        while self.inbox.len() - pos >= 9 {
            let h = &self.inbox[pos..pos + 9];
            let len = u32::from_be_bytes([0, h[0], h[1], h[2]]) as usize;
            if self.inbox.len() - pos - 9 < len {
                break;
            }
            let (kind, flags) = (h[3], h[4]);
            let sid = u32::from_be_bytes([h[5], h[6], h[7], h[8]]) & 0x7fff_ffff;
            let payload = self.inbox[pos + 9..pos + 9 + len].to_vec();
            pos += 9 + len;
            self.frame(kind, flags, sid, payload, &mut events)?;
        }
        self.inbox.drain(..pos);
        Ok(events)
    }

    fn frame(
        &mut self,
        kind: u8,
        flags: u8,
        sid: u32,
        payload: Vec<u8>,
        events: &mut Vec<Event>,
    ) -> io::Result<()> {
        if let Some(mut block) = self.block.take() {
            if kind != CONTINUATION || sid != block.sid {
                return Err(io::Error::other("expected CONTINUATION frame"));
            }
            block.data.extend_from_slice(&payload);
            if flags & END_HEADERS != 0 {
                return self.header_block(block, events);
            }
            self.block = Some(block);
            return Ok(());
        }
        match kind {
            DATA => self.data(flags, sid, payload, events),
            HEADERS | PUSH_PROMISE => {
                let mut body = unpad(flags, &payload)?;
                if kind == HEADERS && flags & PRIORITY != 0 {
                    body = body
                        .get(5..)
                        .ok_or_else(|| io::Error::other("short HEADERS frame"))?;
                }
                if kind == PUSH_PROMISE {
                    body = body
                        .get(4..)
                        .ok_or_else(|| io::Error::other("short PUSH_PROMISE frame"))?;
                }
                let block = Block {
                    kind,
                    sid,
                    end_stream: flags & END_STREAM != 0,
                    data: body.to_vec(),
                };
                if flags & END_HEADERS != 0 {
                    self.header_block(block, events)
                } else {
                    self.block = Some(block);
                    Ok(())
                }
            }
            RST_STREAM => {
                if self.h2.remove(&sid).is_some() {
                    let code = payload
                        .get(..4)
                        .map_or(0, |b| u32::from_be_bytes([b[0], b[1], b[2], b[3]]));
                    events.push(Event::Reset(sid, code));
                }
                Ok(())
            }
            SETTINGS if flags & ACK == 0 => {
                self.settings(&payload)?;
                self.out.extend(frame(SETTINGS, ACK, 0, &[]));
                Ok(())
            }
            PING if flags & ACK == 0 => {
                self.out.extend(frame(PING, ACK, 0, &payload));
                Ok(())
            }
            GOAWAY => {
                self.out.clear();
                events.push(Event::Terminated);
                Ok(())
            }
            WINDOW_UPDATE => {
                let increment = payload.get(..4).map_or(0, |b| {
                    u32::from_be_bytes([b[0], b[1], b[2], b[3]]) & 0x7fff_ffff
                });
                if sid == 0 {
                    self.conn_out += increment as i64;
                } else if let Some(s) = self.h2.get_mut(&sid) {
                    s.out_window += increment as i64;
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }

    fn data(
        &mut self,
        flags: u8,
        sid: u32,
        payload: Vec<u8>,
        events: &mut Vec<Event>,
    ) -> io::Result<()> {
        let flow = payload.len();
        self.conn_in.consumed(flow);
        let data = unpad(flags, &payload)?.to_vec();
        let end = flags & END_STREAM != 0;
        match self.h2.get_mut(&sid).filter(|s| !s.remote_closed) {
            Some(s) => {
                s.inbound.consumed(flow);
                events.push(Event::Data(sid, data, flow));
                if end {
                    s.remote_closed = true;
                    events.push(Event::Ended(sid));
                    self.drop_if_closed(sid);
                }
            }
            None => {
                if let Some(increment) = self.conn_in.process(flow) {
                    self.out.extend(window_update_frame(0, increment));
                }
                self.out.extend(rst_frame(sid, STREAM_CLOSED));
            }
        }
        Ok(())
    }

    fn header_block(&mut self, block: Block, events: &mut Vec<Event>) -> io::Result<()> {
        let headers = self.decoder.decode(&block.data)?;
        if block.kind == PUSH_PROMISE {
            return Ok(());
        }
        let sid = block.sid;
        let Some(s) = self.h2.get_mut(&sid).filter(|s| !s.remote_closed) else {
            if self.reset_sent.contains(&sid) {
                self.out.extend(rst_frame(sid, STREAM_CLOSED));
            }
            return Ok(());
        };
        if !s.responded {
            let informational = headers
                .iter()
                .find(|(n, _)| n == b":status")
                .is_some_and(|(_, v)| v.first() == Some(&b'1'));
            if !informational {
                s.responded = true;
                events.push(Event::Response(sid, headers));
            }
        }
        if block.end_stream {
            s.remote_closed = true;
            events.push(Event::Ended(sid));
            self.drop_if_closed(sid);
        }
        Ok(())
    }

    fn settings(&mut self, payload: &[u8]) -> io::Result<()> {
        let mut values: Vec<(u16, u32)> = Vec::new();
        for chunk in payload.as_chunks::<6>().0 {
            let id = u16::from_be_bytes([chunk[0], chunk[1]]);
            let value = u32::from_be_bytes([chunk[2], chunk[3], chunk[4], chunk[5]]);
            match values.iter_mut().find(|(k, _)| *k == id) {
                Some(entry) => entry.1 = value,
                None => values.push((id, value)),
            }
        }
        let get = |id: u16| values.iter().find(|(k, _)| *k == id).map(|(_, v)| *v);
        if get(SETTINGS_INITIAL_WINDOW_SIZE).is_some_and(|w| w > 0x7fff_ffff)
            || get(SETTINGS_MAX_FRAME_SIZE).is_some_and(|f| !(0x4000..=0xff_ffff).contains(&f))
        {
            return Err(io::Error::new(
                ErrorKind::InvalidData,
                "invalid SETTINGS value",
            ));
        }
        if let Some(window) = get(SETTINGS_INITIAL_WINDOW_SIZE) {
            let delta = window as i64 - self.remote_window;
            self.remote_window = window as i64;
            for s in self.h2.values_mut() {
                s.out_window += delta;
            }
        }
        if let Some(size) = get(SETTINGS_HEADER_TABLE_SIZE) {
            self.encoder.set_header_table_size(size as usize);
        }
        if let Some(size) = get(SETTINGS_MAX_FRAME_SIZE) {
            self.max_frame = size as usize;
        }
        Ok(())
    }

    fn drop_if_closed(&mut self, sid: u32) {
        if self
            .h2
            .get(&sid)
            .is_some_and(|s| s.local_closed && s.remote_closed)
        {
            self.h2.remove(&sid);
        }
    }

    fn handle(&mut self, event: Event) {
        match event {
            Event::Response(sid, headers) => {
                if let Some(s) = self.streams.get_mut(&sid) {
                    s.headers = headers
                        .into_iter()
                        .map(|(k, v)| {
                            (
                                String::from_utf8_lossy(&k).into_owned(),
                                String::from_utf8_lossy(&v).into_owned(),
                            )
                        })
                        .collect();
                    let status = s
                        .headers
                        .iter()
                        .rev()
                        .find(|(k, _)| k == ":status")
                        .map(|(_, v)| v.as_str());
                    s.status = Some(status.unwrap_or("0").parse().unwrap_or(0));
                }
            }
            Event::Data(sid, data, flow) => {
                if let Some(s) = self.streams.get_mut(&sid) {
                    s.data.extend_from_slice(&data);
                    self.acknowledge(sid, flow);
                }
            }
            Event::Ended(sid) => {
                if let Some(s) = self.streams.get_mut(&sid) {
                    s.ended = true;
                }
            }
            Event::Reset(sid, code) => {
                if let Some(s) = self.streams.get_mut(&sid) {
                    s.error = Some((ErrorKind::ConnectionReset, format!("stream reset ({code})")));
                }
            }
            Event::Terminated => {
                self.closed = true;
                self.fail_all(ErrorKind::ConnectionAborted, "GOAWAY");
            }
        }
    }

    fn acknowledge(&mut self, sid: u32, flow: usize) {
        if let Some(increment) = self.conn_in.process(flow) {
            self.out.extend(window_update_frame(0, increment));
        }
        let open = self
            .h2
            .get_mut(&sid)
            .filter(|s| !(s.local_closed && s.remote_closed));
        if let Some(increment) = open.and_then(|s| s.inbound.process(flow)) {
            self.out.extend(window_update_frame(sid, increment));
        }
    }

    fn fail_all(&mut self, kind: ErrorKind, message: &str) {
        for s in self.streams.values_mut() {
            if !s.ended && s.error.is_none() {
                s.error = Some((kind, message.to_string()));
            }
        }
    }
}

fn unpad(flags: u8, payload: &[u8]) -> io::Result<&[u8]> {
    if flags & PADDED == 0 {
        return Ok(payload);
    }
    let pad = *payload
        .first()
        .ok_or_else(|| io::Error::other("short padded frame"))? as usize;
    payload
        .get(1..payload.len().saturating_sub(pad))
        .ok_or_else(|| io::Error::other("bad padding"))
}

fn normalize(headers: Vec<(String, String)>) -> Vec<(String, String)> {
    headers
        .into_iter()
        .map(|(k, v)| {
            (
                k.to_ascii_lowercase().trim_ascii().to_string(),
                v.trim_ascii().to_string(),
            )
        })
        .filter(|(k, _)| !CONNECTION_HEADERS.contains(&k.as_str()))
        .collect()
}

struct Shared {
    host: String,
    wire: Box<dyn Wire>,
    state: Mutex<State>,
    cond: Condvar,
}

#[derive(Clone)]
pub struct H2Conn {
    shared: Arc<Shared>,
}

impl H2Conn {
    pub fn connect(host: &str, port: u16) -> io::Result<Self> {
        let wire = TlsWire::connect(host, port, b"h2", CONNECT_TIMEOUT)?;
        if wire.alpn().as_deref() != Some(b"h2") {
            wire.close();
            return Err(io::Error::other("server did not negotiate HTTP/2"));
        }
        wire.set_timeout(None)?;
        Self::with_wire(host, Box::new(wire))
    }

    pub fn with_wire(host: &str, wire: Box<dyn Wire>) -> io::Result<Self> {
        wire.send(&[preface_settings(), window_update()].concat())?;
        let shared = Arc::new(Shared {
            host: host.to_string(),
            wire,
            state: Mutex::new(State::new()),
            cond: Condvar::new(),
        });
        let reader = shared.clone();
        thread::spawn(move || read_loop(&reader));
        Ok(Self { shared })
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.shared.state.lock().unwrap()
    }

    fn busy_or_fresh(&self) -> bool {
        let st = self.lock();
        !st.closed && (!st.streams.is_empty() || st.last_used.elapsed() <= KEEP_ALIVE)
    }

    pub fn open(
        &self,
        path: &str,
        method: &str,
        regular: Vec<(String, String)>,
        end_stream: bool,
    ) -> io::Result<u32> {
        let mut st = self.lock();
        if st.closed {
            return Err(closed_error());
        }
        let sid = st.next_id;
        st.next_id += 2;
        st.streams.insert(sid, Stream::default());
        let mut headers = vec![
            (":method".to_string(), method.to_string()),
            (":path".to_string(), path.to_string()),
            (":authority".to_string(), self.shared.host.clone()),
            (":scheme".to_string(), "https".to_string()),
        ];
        headers.extend(regular);
        let block = st.encoder.encode(&normalize(headers));
        let mut out = Vec::new();
        let chunks: Vec<&[u8]> = block.chunks(st.max_frame).collect();
        for (i, chunk) in chunks.iter().enumerate() {
            let mut flags = if i + 1 == chunks.len() {
                END_HEADERS
            } else {
                0
            };
            let kind = if i == 0 {
                if end_stream {
                    flags |= END_STREAM;
                }
                HEADERS
            } else {
                CONTINUATION
            };
            out.extend(frame(kind, flags, sid, chunk));
        }
        let window = st.remote_window;
        st.h2.insert(
            sid,
            H2Stream {
                out_window: window,
                inbound: WindowManager::new(INITIAL_WINDOW_SIZE),
                local_closed: end_stream,
                remote_closed: false,
                responded: false,
            },
        );
        self.shared.wire.send(&out)?;
        st.last_used = Instant::now();
        Ok(sid)
    }

    pub fn send(
        &self,
        sid: u32,
        data: &[u8],
        end_stream: bool,
        timeout: Option<Duration>,
    ) -> io::Result<()> {
        let deadline = timeout.map(|t| Instant::now() + t);
        let mut view = data;
        let mut st = self.lock();
        loop {
            if st.closed {
                return Err(closed_error());
            }
            let max_frame = st.max_frame as i64;
            let conn_out = st.conn_out;
            let s = st
                .h2
                .get(&sid)
                .filter(|s| !s.local_closed)
                .ok_or_else(stream_closed_error)?;
            let window = conn_out.min(s.out_window).min(max_frame);
            if !view.is_empty() && window <= 0 {
                let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
                if left == Some(Duration::ZERO) {
                    return Err(io::Error::other("write timeout"));
                }
                st = match left {
                    Some(left) => self.shared.cond.wait_timeout(st, left).unwrap().0,
                    None => self.shared.cond.wait(st).unwrap(),
                };
                continue;
            }
            let n = (window.max(0) as usize).min(view.len());
            let last = n == view.len();
            let fin = end_stream && last;
            st.conn_out -= n as i64;
            let s = st.h2.get_mut(&sid).expect("stream checked above");
            s.out_window -= n as i64;
            if fin {
                s.local_closed = true;
                st.drop_if_closed(sid);
            }
            self.shared.wire.send(&frame(
                DATA,
                if fin { END_STREAM } else { 0 },
                sid,
                &view[..n],
            ))?;
            view = &view[n..];
            if last {
                break;
            }
        }
        st.last_used = Instant::now();
        Ok(())
    }

    pub fn wait<T>(
        &self,
        sid: u32,
        timeout: Option<Duration>,
        mut pred: impl FnMut(&mut Stream) -> Option<T>,
    ) -> io::Result<T> {
        let deadline = timeout.map(|t| Instant::now() + t);
        let mut st = self.lock();
        loop {
            let s = st.streams.get_mut(&sid).ok_or_else(closed_error)?;
            if let Some(v) = pred(s) {
                return Ok(v);
            }
            if let Some((kind, message)) = &s.error {
                return Err(io::Error::new(*kind, message.clone()));
            }
            let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
            if left == Some(Duration::ZERO) {
                return Err(io::Error::new(ErrorKind::TimedOut, "read timeout"));
            }
            st = match left {
                Some(left) => self.shared.cond.wait_timeout(st, left).unwrap().0,
                None => self.shared.cond.wait(st).unwrap(),
            };
        }
    }

    pub fn finish(&self, sid: u32, reset: bool) {
        let mut st = self.lock();
        let stream = st.streams.remove(&sid);
        if reset && stream.is_some_and(|s| !s.ended) && !st.closed && st.h2.remove(&sid).is_some() {
            st.reset_sent.insert(sid);
            let _ = self.shared.wire.send(&rst_frame(sid, 0));
        }
        st.last_used = Instant::now();
    }

    pub fn close(&self) {
        {
            let mut st = self.lock();
            if !st.closed {
                let _ = self.shared.wire.send(&frame(GOAWAY, 0, 0, &[0; 8]));
            }
            st.closed = true;
            self.shared.cond.notify_all();
        }
        self.shared.wire.close();
    }

    fn response(&self, sid: u32, timeout: Option<Duration>, gunzip: bool) -> io::Result<Response> {
        let (status, headers, body) = self.wait(sid, timeout, |s| {
            s.ended
                .then(|| (s.status, s.headers.clone(), std::mem::take(&mut s.data)))
        })?;
        let mut response = Response::from_h2(status.unwrap_or(0), headers, body);
        let gzipped = response
            .header("content-encoding")
            .is_some_and(|v| v.eq_ignore_ascii_case("gzip"));
        if gunzip && gzipped && !response.content.is_empty() {
            let mut out = Vec::new();
            MultiGzDecoder::new(response.content.as_slice()).read_to_end(&mut out)?;
            response.content = out;
        }
        Ok(response)
    }
}

fn read_loop(shared: &Shared) {
    let mut buf = vec![0u8; 65535];
    let err = loop {
        let n = match shared.wire.recv(&mut buf) {
            Ok(0) => {
                break (
                    ErrorKind::ConnectionAborted,
                    "connection closed".to_string(),
                )
            }
            Ok(n) => n,
            Err(e) => break (e.kind(), e.to_string()),
        };
        let mut st = shared.state.lock().unwrap();
        let result = st.receive(&buf[..n]).and_then(|events| {
            for event in events {
                st.handle(event);
            }
            let out = std::mem::take(&mut st.out);
            if out.is_empty() {
                Ok(())
            } else {
                shared.wire.send(&out)
            }
        });
        shared.cond.notify_all();
        if let Err(e) = result {
            break (e.kind(), e.to_string());
        }
    };
    let mut st = shared.state.lock().unwrap();
    st.closed = true;
    st.fail_all(err.0, &err.1);
    shared.cond.notify_all();
}

pub struct DuplexStream {
    conn: H2Conn,
    sid: u32,
    pub status: u16,
}

impl DuplexStream {
    pub fn send(&self, data: &[u8]) -> io::Result<()> {
        self.conn.send(self.sid, data, false, None).map_err(|e| {
            if e.kind() == ErrorKind::NotConnected {
                io::Error::new(ErrorKind::NotConnected, format!("push stream closed ({e})"))
            } else {
                e
            }
        })
    }

    pub fn recv(&self, timeout: Option<Duration>) -> Option<Vec<u8>> {
        match self.conn.wait(self.sid, timeout, |s| {
            (!s.data.is_empty() || s.ended).then(|| (std::mem::take(&mut s.data), s.ended))
        }) {
            Ok((data, ended)) if data.is_empty() => ended.then(Vec::new),
            Ok((data, _)) => Some(data),
            Err(e) if e.kind() == ErrorKind::TimedOut => None,
            Err(_) => Some(Vec::new()),
        }
    }

    pub fn close(&self) {
        self.conn.finish(self.sid, true);
    }
}

pub type Connector = Box<dyn Fn(&str, u16) -> io::Result<H2Conn> + Send + Sync>;

pub struct H2Client {
    headers: Vec<(String, String)>,
    connect: Connector,
    pool: Mutex<HashMap<(String, u16), H2Conn>>,
}

impl H2Client {
    pub fn new(headers: Vec<(String, String)>) -> Self {
        Self::with_connector(headers, Box::new(H2Conn::connect))
    }

    pub fn with_connector(headers: Vec<(String, String)>, connect: Connector) -> Self {
        Self {
            headers,
            connect,
            pool: Mutex::new(HashMap::new()),
        }
    }

    pub fn connection(&self, host: &str, port: u16) -> io::Result<H2Conn> {
        let mut pool = self.pool.lock().unwrap();
        let key = (host.to_string(), port);
        if let Some(c) = pool.get(&key) {
            if c.busy_or_fresh() {
                return Ok(c.clone());
            }
            c.close();
            pool.remove(&key);
        }
        let c = (self.connect)(host, port)?;
        pool.insert(key, c.clone());
        Ok(c)
    }

    fn target(&self, url: &str) -> io::Result<(H2Conn, String)> {
        let u = split_url(url)?;
        let conn = self.connection(&u.host, u.port.unwrap_or(443))?;
        Ok((conn, u.target))
    }

    pub fn post(
        &self,
        url: &str,
        content: &[u8],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> io::Result<Response> {
        let mut h = self.headers.clone();
        h.extend(headers.iter().map(|(k, v)| (k.to_string(), v.to_string())));
        h.push(("content-length".into(), content.len().to_string()));
        if !h.iter().any(|(k, _)| k == "accept-encoding") {
            h.push(("accept-encoding".into(), "gzip".into()));
        }
        let (conn, path) = self.target(url)?;
        self.exchange(
            &conn,
            &path,
            "POST",
            ordered_headers(&h, &[]),
            content,
            timeout,
        )
    }

    pub fn post_exact(
        &self,
        url: &str,
        content: &[u8],
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> io::Result<Response> {
        let (conn, path) = self.target(url)?;
        self.exchange(&conn, &path, "POST", exact(headers), content, timeout)
    }

    pub fn get(
        &self,
        url: &str,
        headers: &[(&str, &str)],
        timeout: Option<Duration>,
    ) -> io::Result<Response> {
        let (conn, path) = self.target(url)?;
        self.exchange(&conn, &path, "GET", exact(headers), &[], timeout)
    }

    fn exchange(
        &self,
        conn: &H2Conn,
        path: &str,
        method: &str,
        headers: Vec<(String, String)>,
        content: &[u8],
        timeout: Option<Duration>,
    ) -> io::Result<Response> {
        let sid = conn.open(path, method, headers, content.is_empty())?;
        let result = (|| {
            if !content.is_empty() {
                conn.send(sid, content, true, timeout)?;
            }
            conn.response(sid, timeout, method != "GET")
        })();
        conn.finish(sid, false);
        result
    }

    pub fn open_duplex(
        &self,
        url: &str,
        headers: &[(&str, &str)],
        header_timeout: Duration,
    ) -> io::Result<DuplexStream> {
        let (conn, path) = self.target(url)?;
        let h: Vec<(String, String)> = headers
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect();
        let sid = conn.open(
            &path,
            "POST",
            ordered_headers(&h, &["x-line-access"]),
            false,
        )?;
        match conn.wait(sid, Some(header_timeout), |s| s.status) {
            Ok(status) => Ok(DuplexStream { conn, sid, status }),
            Err(e) => {
                conn.finish(sid, true);
                Err(e)
            }
        }
    }

    pub fn close(&self) {
        for (_, c) in self.pool.lock().unwrap().drain() {
            c.close();
        }
    }
}

fn exact(headers: &[(&str, &str)]) -> Vec<(String, String)> {
    headers
        .iter()
        .map(|(k, v)| (k.to_ascii_lowercase(), v.to_string()))
        .collect()
}
