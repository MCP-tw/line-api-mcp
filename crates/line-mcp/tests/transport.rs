mod common;

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::sync::Arc;

use common::{fixture, isolate, FakeBackend, Recorder};
use line_mcp::server::Server;
use line_mcp::transport::server::{start, Security, Transport};
use serde_json::{json, Map, Value};

const KEPT: [&str; 6] = [
    "content-type",
    "www-authenticate",
    "allow",
    "cache-control",
    "mcp-session-id",
    "x-accel-buffering",
];

struct Response {
    status: u16,
    headers: Map<String, Value>,
    reader: BufReader<TcpStream>,
}

impl Response {
    fn body(mut self) -> String {
        let mut body = String::new();
        self.reader.read_to_string(&mut body).unwrap();
        body
    }

    fn line(&mut self) -> String {
        let mut line = String::new();
        self.reader.read_line(&mut line).unwrap();
        line.trim_end_matches(['\r', '\n']).to_string()
    }

    fn expect(self, sid: bool) -> Value {
        let status = self.status;
        let headers = self.headers.clone();
        let body = if status == 200
            && headers.get("content-type").is_some_and(|c| {
                c.as_str()
                    .unwrap()
                    .starts_with("text/event-stream; charset")
            }) {
            "<stream>".to_string()
        } else {
            self.body()
        };
        let mut headers = headers;
        if sid && headers.contains_key("mcp-session-id") {
            headers.insert("mcp-session-id".into(), "<sid>".into());
        }
        json!({"status": status, "headers": headers, "body": body})
    }
}

fn send(
    port: u16,
    method: &str,
    path: &str,
    headers: &Value,
    body: Option<&[u8]>,
    json_body: bool,
) -> Response {
    let mut list: Vec<(String, String)> = vec![
        ("Host".into(), format!("127.0.0.1:{port}")),
        ("Accept".into(), "*/*".into()),
        ("Accept-Encoding".into(), "gzip, deflate".into()),
        ("Connection".into(), "keep-alive".into()),
        ("User-Agent".into(), "python-httpx/0.28.1".into()),
    ];
    if let Some(body) = body {
        list.push(("Content-Length".into(), body.len().to_string()));
        if json_body {
            list.push(("Content-Type".into(), "application/json".into()));
        }
    }
    for (k, v) in headers.as_object().into_iter().flatten() {
        let v = v.as_str().unwrap().to_string();
        match list
            .iter_mut()
            .find(|(name, _)| name.eq_ignore_ascii_case(k))
        {
            Some(slot) => slot.1 = v,
            None => list.push((k.clone(), v)),
        }
    }
    let mut stream = TcpStream::connect(("127.0.0.1", port)).unwrap();
    stream
        .set_read_timeout(Some(std::time::Duration::from_secs(5)))
        .unwrap();
    let mut head = format!("{method} {path} HTTP/1.1\r\n");
    for (k, v) in &list {
        head.push_str(&format!("{k}: {v}\r\n"));
    }
    head.push_str("\r\n");
    stream.write_all(head.as_bytes()).unwrap();
    if let Some(body) = body {
        stream.write_all(body).unwrap();
    }
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line).unwrap();
    let status = line.split(' ').nth(1).unwrap().parse().unwrap();
    let mut headers = Map::new();
    loop {
        line.clear();
        reader.read_line(&mut line).unwrap();
        let l = line.trim_end();
        if l.is_empty() {
            break;
        }
        let (k, v) = l.split_once(':').unwrap();
        let k = k.trim().to_lowercase();
        if KEPT.contains(&k.as_str()) {
            headers.insert(k, v.trim().into());
        }
    }
    Response {
        status,
        headers,
        reader,
    }
}

fn post(port: u16, path: &str, headers: &Value, body: &Value) -> Response {
    send(
        port,
        "POST",
        path,
        headers,
        Some(body.to_string().as_bytes()),
        true,
    )
}

fn with_port(headers: &Value, port: u16) -> Value {
    let mut out = Map::new();
    for (k, v) in headers.as_object().into_iter().flatten() {
        let v = v.as_str().unwrap();
        let v = match v.rsplit_once(':') {
            Some((head, tail)) if tail.len() == 5 && tail.bytes().all(|b| b.is_ascii_digit()) => {
                format!("{head}:{port}")
            }
            _ => v.to_string(),
        };
        out.insert(k.clone(), v.into());
    }
    Value::Object(out)
}

fn serve(transport: Transport, token: &str) -> u16 {
    let server = Server::new(Arc::new(FakeBackend(Recorder::new(None))), 0x7fff_fff1);
    start(server, transport, "127.0.0.1", 0, token)
        .unwrap()
        .addr
        .port()
}

fn http_session(port: u16) -> String {
    let fx = fixture("mcp_http.json");
    let accept = json!({"Accept": "application/json, text/event-stream", "Content-Type": "application/json"});
    let initialize = json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}});
    let r = post(port, "/mcp", &accept, &initialize);
    let sid = r.headers["mcp-session-id"].as_str().unwrap().to_string();
    assert_eq!(r.expect(true), fx["http_initialize"]);
    sid
}

#[test]
fn refusals() {
    let _env = isolate();
    let fx = fixture("mcp_http.json");
    let sse = serve(Transport::Sse, "");
    let http = serve(Transport::Http, "");
    for case in fx["refusals"].as_array().unwrap() {
        let port = if case["transport"] == "sse" {
            sse
        } else {
            http
        };
        let headers = with_port(&case["headers"], port);
        let path = case["path"].as_str().unwrap();
        let method = case["method"].as_str().unwrap();
        let r = if let Some(raw) = case["raw"].as_str() {
            send(port, method, path, &headers, Some(raw.as_bytes()), false)
        } else if case.get("body").is_some() {
            post(port, path, &headers, &case["body"])
        } else {
            send(port, method, path, &headers, None, false)
        };
        assert_eq!(r.expect(true), case["expect"], "{case}");
    }
}

#[test]
fn sse_session() {
    let _env = isolate();
    let fx = fixture("mcp_http.json");
    let port = serve(Transport::Sse, "");
    let mut stream = send(port, "GET", "/sse", &json!({}), None, false);
    let lines: Vec<String> = (0..3).map(|_| stream.line()).collect();
    let sid = lines[1].split("session_id=").nth(1).unwrap().to_string();
    let masked: Vec<String> = lines.iter().map(|l| l.replace(&sid, "<sid>")).collect();
    assert_eq!(
        json!({"status": stream.status, "headers": stream.headers, "lines": masked}),
        fx["sse_open"]
    );
    let initialize = json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}});
    let path = format!("/messages/?session_id={sid}");
    assert_eq!(
        post(port, &path, &json!({}), &initialize).expect(true),
        fx["sse_post"]
    );
    let mut got = Vec::new();
    loop {
        got.push(stream.line());
        if got.len() > 2 && got[got.len() - 1].is_empty() {
            break;
        }
    }
    assert_eq!(json!(got), fx["sse_reply"]);
    let bad = send(
        port,
        "POST",
        &path,
        &json!({"Content-Type": "application/json"}),
        Some(b"nope"),
        false,
    );
    assert_eq!(bad.expect(true), fx["sse_bad_body"]);
}

#[test]
fn streamable_session() {
    let _env = isolate();
    let fx = fixture("mcp_http.json");
    let port = serve(Transport::Http, "");
    let sid = http_session(port);
    let accept = json!({"Accept": "application/json, text/event-stream", "Content-Type": "application/json"});
    let mut s = accept.clone();
    s["mcp-session-id"] = sid.clone().into();
    s["mcp-protocol-version"] = "2025-06-18".into();
    let r = post(
        port,
        "/mcp",
        &s,
        &json!({"jsonrpc": "2.0", "method": "notifications/initialized"}),
    );
    assert_eq!(r.expect(true), fx["http_notification"]);
    let call = json!({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "line_whoami", "arguments": {}}});
    assert_eq!(post(port, "/mcp", &s, &call).expect(true), fx["http_call"]);
    let mut no_version = accept.clone();
    no_version["mcp-session-id"] = sid.into();
    let ping = json!({"jsonrpc": "2.0", "id": 1, "method": "ping"});
    assert_eq!(
        post(port, "/mcp", &no_version, &ping).expect(true),
        fx["http_no_version"]
    );
    assert_eq!(
        send(port, "DELETE", "/mcp", &s, None, false).expect(true),
        fx["http_delete"]
    );
    assert_eq!(
        post(port, "/mcp", &s, &ping).expect(true),
        fx["http_after_delete"]
    );
}

#[test]
fn streamable_modern() {
    let _env = isolate();
    let fx = fixture("mcp_http.json");
    let port = serve(Transport::Http, "");
    let modern = json!({"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "claude-code", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {}});
    let mh = json!({"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                    "mcp-protocol-version": "2026-07-28", "mcp-method": "tools/list"});
    let body =
        json!({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {"_meta": modern}});
    let mut got = post(port, "/mcp", &mh, &body).expect(true);
    let text = got["body"].as_str().unwrap().to_string();
    let (start, end) = (
        text.find("\"tools\":[").unwrap(),
        text.rfind("],\"ttlMs\"").unwrap(),
    );
    got["body"] = format!(
        "{}\"tools\":\"<tools>\"{}",
        &text[..start],
        &text[end + 1..]
    )
    .into();
    assert_eq!(got, fx["http_modern"]);
    for name in [
        "method_mismatch",
        "version_mismatch",
        "no_meta",
        "unknown",
        "notification",
        "call",
        "name_mismatch",
    ] {
        let case = &fx[format!("http_modern_{name}")];
        let r = post(
            port,
            "/mcp",
            &case["request"]["headers"],
            &case["request"]["body"],
        );
        let mut want = case.clone();
        want.as_object_mut().unwrap().remove("request");
        assert_eq!(r.expect(true), want, "{name}");
    }
    let get = send(
        port,
        "GET",
        "/mcp",
        &json!({"mcp-protocol-version": "2026-07-28"}),
        None,
        false,
    );
    assert_eq!(get.expect(true), fx["http_modern_get"]);
}

#[test]
fn token() {
    let _env = isolate();
    let fx = fixture("mcp_http.json");
    let port = serve(Transport::Sse, "s3cret");
    for case in fx["token"].as_array().unwrap() {
        let path = case["path"].as_str().unwrap();
        let r = if case["method"] == "POST" {
            post(port, path, &case["headers"], &json!({}))
        } else {
            send(port, "GET", path, &case["headers"], None, false)
        };
        assert_eq!(r.expect(true), case["expect"], "{case}");
    }
    let open = &fx["open_without_token"];
    assert_eq!(
        Security::new("0.0.0.0", 8765, "").err().unwrap(),
        open["stderr"]
    );
}
