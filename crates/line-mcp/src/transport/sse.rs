use std::collections::HashMap;
use std::io::Write;
use std::net::TcpStream;
use std::sync::mpsc::{channel, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use serde_json::Value;

use super::http::{respond, write_head, Request};
use super::server::{refuse, Security};
use super::session_id;
use crate::protocol::{Connection, Kind, Step};
use crate::server::Server;

const PING: Duration = Duration::from_secs(15);

struct Session {
    replies: Sender<String>,
    connection: Mutex<Connection>,
}

pub struct Sessions {
    server: Arc<Server>,
    security: Security,
    sessions: Mutex<HashMap<String, Arc<Session>>>,
}

fn normalize(sid: &str) -> Option<String> {
    let hex: String = sid
        .trim_start_matches("urn:uuid:")
        .chars()
        .filter(|c| !matches!(c, '-' | '{' | '}'))
        .collect();
    (hex.len() == 32 && hex.chars().all(|c| c.is_ascii_hexdigit())).then(|| hex.to_lowercase())
}

impl Sessions {
    pub fn new(server: Arc<Server>, security: Security) -> Self {
        Self {
            server,
            security,
            sessions: Mutex::default(),
        }
    }

    fn sessions(&self) -> std::sync::MutexGuard<'_, HashMap<String, Arc<Session>>> {
        self.sessions.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn open(&self, req: &Request, mut stream: TcpStream) {
        if let Some(refusal) = self.security.check(req) {
            return refuse(&mut stream, refusal);
        }
        if req.method != "GET" {
            let _ = respond(
                &mut stream,
                405,
                &[("content-type", "text/plain; charset=utf-8")],
                b"Method Not Allowed",
            );
            return;
        }
        let sid = session_id();
        let (tx, rx) = channel();
        let session = Arc::new(Session {
            replies: tx,
            connection: Mutex::new(Connection::new(self.server.clone(), Kind::Dual)),
        });
        self.sessions().insert(sid.clone(), session);
        let headers = [
            ("cache-control", "no-store"),
            ("x-accel-buffering", "no"),
            ("content-type", "text/event-stream; charset=utf-8"),
        ];
        let mut ok = write_head(&mut stream, 200, &headers, None).is_ok()
            && write!(
                stream,
                "event: endpoint\r\ndata: /messages/?session_id={sid}\r\n\r\n"
            )
            .is_ok()
            && stream.flush().is_ok();
        while ok {
            let frame = match rx.recv_timeout(PING) {
                Ok(reply) => format!("event: message\r\ndata: {reply}\r\n\r\n"),
                Err(RecvTimeoutError::Timeout) => ": ping\r\n\r\n".to_string(),
                Err(RecvTimeoutError::Disconnected) => break,
            };
            ok = stream.write_all(frame.as_bytes()).is_ok() && stream.flush().is_ok();
        }
        self.sessions().remove(&sid);
    }

    pub fn post(&self, req: &Request, mut stream: TcpStream) {
        if let Some(refusal) = self.security.check(req) {
            return refuse(&mut stream, refusal);
        }
        let Some(raw) = req.query("session_id") else {
            return refuse(&mut stream, (400, "session_id is required"));
        };
        let Some(sid) = normalize(&raw) else {
            return refuse(&mut stream, (400, "Invalid session ID"));
        };
        let Some(session) = self.sessions().get(&sid).cloned() else {
            return refuse(&mut stream, (404, "Could not find session"));
        };
        let Ok(message) = serde_json::from_slice::<Value>(&req.body) else {
            return refuse(&mut stream, (400, "Could not parse message"));
        };
        if !message.is_object() {
            return refuse(&mut stream, (400, "Could not parse message"));
        }
        refuse(&mut stream, (202, "Accepted"));
        drop(stream);
        let step = session
            .connection
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .handle(&message);
        match step {
            Some(Step::Reply(reply)) => {
                let _ = session.replies.send(reply);
            }
            Some(Step::Call(job)) => {
                thread::spawn(move || {
                    let _ = session.replies.send(job());
                });
            }
            None => {}
        }
    }
}
