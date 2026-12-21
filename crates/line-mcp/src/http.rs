use crate::McpServer;
use line_core::Backend;
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{IpAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread;

pub const DEFAULT_PORT: u16 = 8765;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TransportMode {
    Stdio,
    Sse,
    Http,
}

#[derive(Debug, Clone)]
pub struct HttpConfig {
    pub mode: TransportMode,
    pub host: String,
    pub port: u16,
    pub token: String,
}

impl Default for HttpConfig {
    fn default() -> Self {
        Self {
            mode: TransportMode::Sse,
            host: "127.0.0.1".to_string(),
            port: DEFAULT_PORT,
            token: String::new(),
        }
    }
}

#[derive(Default)]
pub struct SseBroker {
    sessions: Mutex<BTreeMap<u64, Sender<String>>>,
}

impl SseBroker {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register(&self, session_id: u64) -> Receiver<String> {
        let (tx, rx) = mpsc::channel();
        self.sessions.lock().unwrap().insert(session_id, tx);
        rx
    }

    pub fn unregister(&self, session_id: u64) {
        self.sessions.lock().unwrap().remove(&session_id);
    }

    pub fn push(&self, session_id: u64, data: &str) -> bool {
        let guard = self.sessions.lock().unwrap();
        let Some(tx) = guard.get(&session_id) else {
            return false;
        };
        tx.send(format!("event: message\ndata: {data}\n\n")).is_ok()
    }

    pub fn broadcast(&self, data: &str) {
        let evt = format!("event: message\ndata: {data}\n\n");
        let mut guard = self.sessions.lock().unwrap();
        guard.retain(|_, tx| tx.send(evt.clone()).is_ok());
    }
}

pub fn is_loopback(host: &str) -> bool {
    if host.eq_ignore_ascii_case("localhost") {
        return true;
    }
    let clean = host.trim_start_matches('[').trim_end_matches(']');
    clean.parse::<IpAddr>().map(|ip| ip.is_loopback()).unwrap_or(false)
}

pub fn validate_config(cfg: &HttpConfig) -> Result<(), String> {
    if !is_loopback(&cfg.host) && cfg.token.is_empty() {
        return Err(format!(
            "LINE MCP: {} can be reached from other computers, so LINE_MCP_TOKEN must be set",
            cfg.host
        ));
    }
    Ok(())
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn check_auth(headers: &BTreeMap<String, String>, token: &str) -> bool {
    if token.is_empty() {
        return true;
    }
    let expected = format!("Bearer {token}");
    let given = headers.get("authorization").map(String::as_str).unwrap_or("");
    constant_time_eq(given.as_bytes(), expected.as_bytes())
}

pub fn check_host_origin(headers: &BTreeMap<String, String>, cfg: &HttpConfig) -> bool {
    if !is_loopback(&cfg.host) {
        return true;
    }
    let port = cfg.port;
    let allowed_hosts = [
        format!("127.0.0.1:{port}"),
        format!("localhost:{port}"),
        format!("[::1]:{port}"),
    ];
    if let Some(host) = headers.get("host") {
        if !allowed_hosts.iter().any(|h| h.eq_ignore_ascii_case(host)) {
            return false;
        }
    }
    if let Some(origin) = headers.get("origin") {
        let allowed_origins = [
            format!("http://127.0.0.1:{port}"),
            format!("http://localhost:{port}"),
            format!("http://[::1]:{port}"),
        ];
        if !allowed_origins.iter().any(|o| o.eq_ignore_ascii_case(origin)) {
            return false;
        }
    }
    true
}

fn parse_session_id(target: &str) -> Option<u64> {
    let (_, query) = target.split_once('?')?;
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == "session_id" {
                return v.parse().ok();
            }
        }
    }
    None
}

fn read_http_request(stream: &mut TcpStream) -> Option<(String, String, BTreeMap<String, String>, Vec<u8>)> {
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut request_line = String::new();
    if reader.read_line(&mut request_line).ok()? == 0 {
        return None;
    }
    let mut parts = request_line.split_whitespace();
    let method = parts.next()?.to_string();
    let target = parts.next()?.to_string();

    let mut headers = BTreeMap::new();
    let mut content_length = 0usize;
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).ok()? == 0 {
            break;
        }
        let trimmed = line.trim_end_matches(&['\r', '\n'][..]);
        if trimmed.is_empty() {
            break;
        }
        if let Some((k, v)) = trimmed.split_once(':') {
            let key = k.trim().to_ascii_lowercase();
            let val = v.trim().to_string();
            if key == "content-length" {
                content_length = val.parse().unwrap_or(0);
            }
            headers.insert(key, val);
        }
    }
    let mut body = vec![0u8; content_length];
    if content_length > 0 {
        reader.read_exact(&mut body).ok()?;
    }
    Some((method, target, headers, body))
}

fn write_response(stream: &mut TcpStream, status: &str, content_type: &str, extra: &str, body: &[u8]) {
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n{extra}\r\n",
        body.len()
    );
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

pub struct HttpResponse {
    pub status: &'static str,
    pub content_type: &'static str,
    pub extra_headers: &'static str,
    pub body: Vec<u8>,
}

pub fn handle_http_request<B: Backend>(
    server: &mut McpServer<B>,
    cfg: &HttpConfig,
    method: &str,
    target: &str,
    headers: &BTreeMap<String, String>,
    body: &[u8],
    session_id: u64,
    broker: Option<&SseBroker>,
) -> HttpResponse {
    if !check_auth(headers, &cfg.token) {
        return HttpResponse {
            status: "401 Unauthorized",
            content_type: "text/plain",
            extra_headers: "WWW-Authenticate: Bearer\r\n",
            body: b"LINE_MCP_TOKEN required\n".to_vec(),
        };
    }
    if !check_host_origin(headers, cfg) {
        return HttpResponse {
            status: "403 Forbidden",
            content_type: "text/plain",
            extra_headers: "",
            body: b"invalid Host or Origin\n".to_vec(),
        };
    }

    let path = target.split('?').next().unwrap_or(target);
    match (cfg.mode, method, path) {
        (TransportMode::Sse, "GET", "/sse") => HttpResponse {
            status: "200 OK",
            content_type: "text/event-stream",
            extra_headers: "Cache-Control: no-cache\r\n",
            body: format!("event: endpoint\ndata: /messages/?session_id={session_id}\n\n").into_bytes(),
        },
        (TransportMode::Sse, "POST", "/messages")
        | (TransportMode::Sse, "POST", "/messages/")
        | (TransportMode::Http, "POST", "/mcp") => {
            let Ok(raw) = std::str::from_utf8(body) else {
                return HttpResponse {
                    status: "400 Bad Request",
                    content_type: "text/plain",
                    extra_headers: "",
                    body: b"invalid utf-8".to_vec(),
                };
            };
            match server.handle_raw(raw) {
                Some(v) => {
                    let bytes = serde_json::to_vec(&v).unwrap_or_default();
                    if cfg.mode == TransportMode::Sse {
                        if let (Some(b), Some(sid)) = (broker, parse_session_id(target)) {
                            if let Ok(text) = std::str::from_utf8(&bytes) {
                                b.push(sid, text);
                            }
                        }
                    }
                    HttpResponse {
                        status: "200 OK",
                        content_type: "application/json",
                        extra_headers: "",
                        body: bytes,
                    }
                }
                None => HttpResponse {
                    status: "202 Accepted",
                    content_type: "application/json",
                    extra_headers: "",
                    body: Vec::new(),
                },
            }
        }
        _ => HttpResponse {
            status: "404 Not Found",
            content_type: "text/plain",
            extra_headers: "",
            body: b"not found\n".to_vec(),
        },
    }
}

pub fn serve_http<B: Backend + 'static>(server: Arc<Mutex<McpServer<B>>>, cfg: HttpConfig) -> std::io::Result<()> {
    validate_config(&cfg).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e))?;
    let addr = format!("{}:{}", cfg.host, cfg.port);
    let listener = TcpListener::bind(&addr)?;
    let cfg = Arc::new(cfg);
    let next_session = Arc::new(AtomicU64::new(1));
    let broker = Arc::new(SseBroker::new());

    for incoming in listener.incoming() {
        let Ok(mut stream) = incoming else {
            continue;
        };
        let srv = Arc::clone(&server);
        let cfg = Arc::clone(&cfg);
        let next_session = Arc::clone(&next_session);
        let broker = Arc::clone(&broker);
        thread::spawn(move || {
            let Some((method, target, headers, body)) = read_http_request(&mut stream) else {
                return;
            };
            let path = target.split('?').next().unwrap_or(&target);
            if cfg.mode == TransportMode::Sse && method == "GET" && path == "/sse" {
                if !check_auth(&headers, &cfg.token) {
                    write_response(
                        &mut stream,
                        "401 Unauthorized",
                        "text/plain",
                        "WWW-Authenticate: Bearer\r\n",
                        b"LINE_MCP_TOKEN required\n",
                    );
                    return;
                }
                if !check_host_origin(&headers, &cfg) {
                    write_response(
                        &mut stream,
                        "403 Forbidden",
                        "text/plain",
                        "",
                        b"invalid Host or Origin\n",
                    );
                    return;
                }
                let sid = next_session.fetch_add(1, Ordering::SeqCst);
                let rx = broker.register(sid);
                let head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: keep-alive\r\n\r\n";
                let evt = format!("event: endpoint\ndata: /messages/?session_id={sid}\n\n");
                if stream.write_all(head.as_bytes()).is_err()
                    || stream.write_all(evt.as_bytes()).is_err()
                    || stream.flush().is_err()
                {
                    broker.unregister(sid);
                    return;
                }
                while let Ok(msg) = rx.recv() {
                    if stream.write_all(msg.as_bytes()).is_err() || stream.flush().is_err() {
                        break;
                    }
                }
                broker.unregister(sid);
                return;
            }
            let sid = next_session.fetch_add(1, Ordering::SeqCst);
            let resp = {
                let mut guard = srv.lock().unwrap();
                handle_http_request(&mut guard, &cfg, &method, &target, &headers, &body, sid, Some(&broker))
            };
            write_response(&mut stream, resp.status, resp.content_type, resp.extra_headers, &resp.body);
        });
    }
    Ok(())
}
