use std::collections::HashMap;
use std::io::Write;
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::sleep;
use std::time::Duration;

use serde_json::{json, Value};

use super::http::{respond, write_head, Request};
use super::server::{refuse, Security};
use super::session_id;
use crate::protocol::{
    parse, Connection, Kind, Message, Step, HANDSHAKE_VERSIONS, INVALID_PARAMS, INVALID_REQUEST,
    MODERN_VERSION, PARSE_ERROR, UNSUPPORTED_VERSION,
};
use crate::pyjson;
use crate::server::Server;

const JSON: &str = "application/json";
const PING: Duration = Duration::from_secs(15);
const INVALID_BODY: &str = "Body must be a single JSON-RPC request or notification object";

struct Session {
    connection: Mutex<Connection>,
    terminated: AtomicBool,
    listening: AtomicBool,
}

pub struct Sessions {
    server: Arc<Server>,
    security: Security,
    sessions: Mutex<HashMap<String, Arc<Session>>>,
}

fn accepts(req: &Request) -> (bool, bool) {
    let types: Vec<String> = req
        .header("accept")
        .unwrap_or_default()
        .split(',')
        .map(|t| {
            t.split(';')
                .next()
                .unwrap_or_default()
                .trim()
                .to_lowercase()
        })
        .collect();
    let any = types.iter().any(|t| t == "*/*");
    let json = any || types.iter().any(|t| t == JSON || t == "application/*");
    let sse = any
        || types
            .iter()
            .any(|t| t == "text/event-stream" || t == "text/*");
    (json, sse)
}

fn error_body(id: Value, code: i64, message: &str) -> String {
    serde_json::to_string(
        &json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}),
    )
    .expect("json")
}

impl Sessions {
    pub fn new(server: Arc<Server>, security: Security) -> Self {
        Self {
            server,
            security,
            sessions: Mutex::default(),
        }
    }

    fn sessions(&self) -> MutexGuard<'_, HashMap<String, Arc<Session>>> {
        self.sessions.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn session(&self, sid: &str) -> Option<Arc<Session>> {
        self.sessions().get(sid).cloned()
    }

    pub fn handle(&self, req: &Request, mut stream: TcpStream) {
        if let Some(version) = req.header("mcp-protocol-version") {
            if !HANDSHAKE_VERSIONS.contains(&version) {
                return self.modern(req, stream);
            }
        }
        match req.header("mcp-session-id") {
            Some(sid) => match self.session(sid) {
                Some(session) => self.serve(req, stream, sid.to_string(), Some(session)),
                None => {
                    let body = error_body(Value::Null, INVALID_REQUEST, "Session not found");
                    let _ = respond(&mut stream, 404, &[("content-type", JSON)], body.as_bytes());
                }
            },
            None => self.serve(req, stream, session_id(), None),
        }
    }

    fn serve(
        &self,
        req: &Request,
        mut stream: TcpStream,
        sid: String,
        session: Option<Arc<Session>>,
    ) {
        if let Some(refusal) = self.security.check(req) {
            return refuse(&mut stream, refusal);
        }
        let fail = |stream: &mut TcpStream, status: u16, code: i64, message: &str| {
            let body = error_body(Value::Null, code, message);
            let _ = respond(
                stream,
                status,
                &[("content-type", JSON), ("mcp-session-id", &sid)],
                body.as_bytes(),
            );
        };
        let missing = |stream: &mut TcpStream| {
            fail(
                stream,
                400,
                INVALID_REQUEST,
                "Bad Request: Missing session ID",
            )
        };
        match req.method.as_str() {
            "POST" => {}
            "GET" => {
                if !accepts(req).1 {
                    return fail(
                        &mut stream,
                        406,
                        INVALID_REQUEST,
                        "Not Acceptable: Client must accept text/event-stream",
                    );
                }
                let Some(session) = session else {
                    return missing(&mut stream);
                };
                if session.listening.swap(true, Ordering::SeqCst) {
                    return fail(
                        &mut stream,
                        409,
                        INVALID_REQUEST,
                        "Conflict: Only one SSE stream is allowed per session",
                    );
                }
                let headers = [
                    ("cache-control", "no-cache, no-transform"),
                    ("content-type", "text/event-stream"),
                    ("mcp-session-id", sid.as_str()),
                    ("x-accel-buffering", "no"),
                ];
                let mut ok = write_head(&mut stream, 200, &headers, None).is_ok();
                while ok && !session.terminated.load(Ordering::SeqCst) {
                    sleep(PING);
                    ok = stream.write_all(b": ping\r\n\r\n").is_ok() && stream.flush().is_ok();
                }
                session.listening.store(false, Ordering::SeqCst);
                return;
            }
            "DELETE" => {
                let Some(session) = session else {
                    return missing(&mut stream);
                };
                session.terminated.store(true, Ordering::SeqCst);
                self.sessions().remove(&sid);
                let _ = respond(
                    &mut stream,
                    200,
                    &[("content-type", JSON), ("mcp-session-id", &sid)],
                    b"",
                );
                return;
            }
            _ => {
                let body = error_body(Value::Null, INVALID_REQUEST, "Method Not Allowed");
                let headers = [
                    ("content-type", JSON),
                    ("allow", "GET, POST, DELETE"),
                    ("mcp-session-id", sid.as_str()),
                ];
                let _ = respond(&mut stream, 405, &headers, body.as_bytes());
                return;
            }
        }
        let (json, sse) = accepts(req);
        if !(json && sse) {
            return fail(
                &mut stream,
                406,
                INVALID_REQUEST,
                "Not Acceptable: Client must accept both application/json and text/event-stream",
            );
        }
        let value: Value = match serde_json::from_slice(&req.body) {
            Ok(v) => v,
            Err(e) => return fail(&mut stream, 400, PARSE_ERROR, &format!("Parse error: {e}")),
        };
        let message = parse(&value);
        let is_response = value
            .as_object()
            .is_some_and(|o| o.contains_key("id") && !o.contains_key("method"));
        if message.is_none() && !is_response {
            return fail(
                &mut stream,
                400,
                INVALID_PARAMS,
                "Validation error: not a JSON-RPC message",
            );
        }
        let initialize =
            matches!(&message, Some(Message::Request { method, .. }) if method == "initialize");
        if !initialize && session.is_none() {
            return missing(&mut stream);
        }
        let session = session.unwrap_or_else(|| {
            let mut connection = Connection::new(self.server.clone(), Kind::Session);
            connection.set_session(Some(sid.clone()));
            Arc::new(Session {
                connection: Mutex::new(connection),
                terminated: AtomicBool::new(false),
                listening: AtomicBool::new(false),
            })
        });
        let step = session
            .connection
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .handle(&value);
        let reply = match step {
            Some(Step::Reply(reply)) => reply,
            Some(Step::Call(job)) => job(),
            None => {
                let _ = respond(
                    &mut stream,
                    202,
                    &[("content-type", JSON), ("mcp-session-id", &sid)],
                    b"",
                );
                return;
            }
        };
        if initialize {
            self.sessions().entry(sid.clone()).or_insert(session);
        }
        let headers = [
            ("cache-control", "no-cache, no-transform"),
            ("content-type", "text/event-stream"),
            ("mcp-session-id", sid.as_str()),
            ("x-accel-buffering", "no"),
        ];
        let body = format!("event: message\r\ndata: {reply}\r\n\r\n");
        let _ = respond(&mut stream, 200, &headers, body.as_bytes());
    }

    fn modern(&self, req: &Request, mut stream: TcpStream) {
        if let Some(refusal) = self.security.check(req) {
            return refuse(&mut stream, refusal);
        }
        if req.method != "POST" {
            let _ = respond(&mut stream, 405, &[("allow", "POST")], b"");
            return;
        }
        let (json, sse) = accepts(req);
        if !(json && sse) {
            let _ = respond(&mut stream, 406, &[], b"");
            return;
        }
        let write = |stream: &mut TcpStream, status: u16, body: Value| {
            let _ = respond(
                stream,
                status,
                &[("content-type", JSON)],
                pyjson::compact(&body, true).as_bytes(),
            );
        };
        let invalid = |stream: &mut TcpStream, code: i64, message: &str| {
            write(
                stream,
                400,
                json!({"jsonrpc": "2.0", "id": null, "error": {"code": code, "message": message}}),
            );
        };
        let Ok(value) = serde_json::from_slice::<Value>(&req.body) else {
            return invalid(&mut stream, PARSE_ERROR, "Parse error");
        };
        if value.as_object().is_some_and(|o| !o.contains_key("id")) {
            if !matches!(parse(&value), Some(Message::Notification)) {
                return invalid(&mut stream, INVALID_REQUEST, INVALID_BODY);
            }
            let requested = req.header("mcp-protocol-version").unwrap_or_default();
            if requested != MODERN_VERSION {
                let error = json!({"code": UNSUPPORTED_VERSION, "message": "Unsupported protocol version",
                                   "data": {"supported": [MODERN_VERSION], "requested": requested}});
                return write(
                    &mut stream,
                    400,
                    json!({"jsonrpc": "2.0", "id": null, "error": error}),
                );
            }
            let _ = respond(&mut stream, 202, &[], b"");
            return;
        }
        let header = |name: &str| req.header(name).map(str::to_string);
        let mut connection = Connection::modern(self.server.clone());
        let Some((id, outcome)) = connection.handle_http_modern(&value, &header) else {
            return invalid(&mut stream, INVALID_REQUEST, INVALID_BODY);
        };
        let status = outcome.as_ref().err().map_or(200, |e| e.http_status());
        let body = match outcome {
            Ok(result) => json!({"jsonrpc": "2.0", "id": id, "result": result}),
            Err(e) => json!({"jsonrpc": "2.0", "id": id, "error": e.to_value()}),
        };
        write(&mut stream, status, body);
    }
}
