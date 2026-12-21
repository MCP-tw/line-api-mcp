use std::io;
use std::net::{IpAddr, SocketAddr, TcpListener, TcpStream};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use super::http::{read_request, respond, Request};
use super::{sse, streamable};
use crate::server::Server;

pub const DEFAULT_PORT: u16 = 8765;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Transport {
    Sse,
    Http,
}

impl Transport {
    pub fn path(self) -> &'static str {
        match self {
            Transport::Sse => "/sse",
            Transport::Http => "/mcp",
        }
    }
}

pub fn is_loopback(host: &str) -> bool {
    host == "localhost" || host.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

#[derive(Debug, Clone)]
pub struct Security {
    allowed: Option<(Vec<String>, Vec<String>)>,
}

impl Security {
    pub fn new(host: &str, port: u16, token: &str) -> Result<Self, String> {
        if is_loopback(host) {
            let names = ["127.0.0.1", "localhost", "[::1]"];
            let hosts = names.iter().map(|n| format!("{n}:{port}")).collect();
            let origins = names.iter().map(|n| format!("http://{n}:{port}")).collect();
            Ok(Self {
                allowed: Some((hosts, origins)),
            })
        } else if token.is_empty() {
            Err(format!("LINE MCP: {host} can be reached from other computers, so LINE_MCP_TOKEN must be set"))
        } else {
            Ok(Self { allowed: None })
        }
    }

    pub fn check(&self, req: &Request) -> Option<(u16, &'static str)> {
        if req.method == "POST"
            && !req
                .header("content-type")
                .is_some_and(|c| c.to_lowercase().starts_with("application/json"))
        {
            return Some((400, "Invalid Content-Type header"));
        }
        let (hosts, origins) = self.allowed.as_ref()?;
        if !req
            .header("host")
            .is_some_and(|h| hosts.iter().any(|a| a == h))
        {
            return Some((421, "Invalid Host header"));
        }
        if let Some(origin) = req.header("origin").filter(|o| !o.is_empty()) {
            if !origins.iter().any(|a| a == origin) {
                return Some((403, "Invalid Origin header"));
            }
        }
        None
    }
}

pub fn refuse(stream: &mut TcpStream, (status, body): (u16, &str)) {
    let _ = respond(stream, status, &[], body.as_bytes());
}

fn authorized(expected: &str, req: &Request) -> bool {
    let given = req.header("authorization").unwrap_or_default().as_bytes();
    let expected = expected.as_bytes();
    given.len() == expected.len()
        && given
            .iter()
            .zip(expected)
            .fold(0u8, |acc, (a, b)| acc | (a ^ b))
            == 0
}

pub struct Http {
    pub addr: SocketAddr,
    pub handle: thread::JoinHandle<()>,
}

pub fn start(
    server: Arc<Server>,
    transport: Transport,
    host: &str,
    port: u16,
    token: &str,
) -> io::Result<Http> {
    let refused = |e| io::Error::new(io::ErrorKind::PermissionDenied, e);
    Security::new(host, port, token).map_err(refused)?;
    let listener = TcpListener::bind((host, port))?;
    let addr = listener.local_addr()?;
    let security = Security::new(host, addr.port(), token).map_err(refused)?;
    let expected = (!token.is_empty()).then(|| format!("Bearer {token}"));
    let sse = Arc::new(sse::Sessions::new(server.clone(), security.clone()));
    let streamable = Arc::new(streamable::Sessions::new(server, security));
    let handle = thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let (sse, streamable, expected) = (sse.clone(), streamable.clone(), expected.clone());
            thread::spawn(move || {
                let mut stream = stream;
                let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
                let Ok(Some(req)) = read_request(&stream) else {
                    return;
                };
                if let Some(expected) = &expected {
                    if !authorized(expected, &req) {
                        let headers = [
                            ("content-type", "text/plain"),
                            ("www-authenticate", "Bearer"),
                        ];
                        let _ = respond(&mut stream, 401, &headers, b"LINE_MCP_TOKEN required\n");
                        return;
                    }
                }
                let _ = stream.set_read_timeout(None);
                match (transport, req.path_only()) {
                    (Transport::Sse, "/sse") => sse.open(&req, stream),
                    (Transport::Sse, "/messages/") => sse.post(&req, stream),
                    (Transport::Http, "/mcp") => streamable.handle(&req, stream),
                    _ => {
                        let _ = respond(
                            &mut stream,
                            404,
                            &[("content-type", "text/plain; charset=utf-8")],
                            b"Not Found",
                        );
                    }
                }
            });
        }
    });
    Ok(Http { addr, handle })
}
