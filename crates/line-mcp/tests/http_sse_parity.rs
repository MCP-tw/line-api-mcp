use line_android::{AndroidBackend, AndroidConfig, AndroidTabletDevice, InMemoryLocalDb};
use line_core::{Account, LineResult, Transport, TransportResponse};
use line_mcp::http::{
    check_auth, check_host_origin, handle_http_request, is_loopback, validate_config, HttpConfig,
    SseBroker, TransportMode,
};
use line_mcp::McpServer;
use std::collections::BTreeMap;
use std::sync::Arc;

struct Noop;
impl Transport for Noop {
    fn post(
        &self,
        _path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body: Vec::new(),
        })
    }
}

#[test]
fn security_guards_match_python_http() {
    assert!(is_loopback("127.0.0.1"));
    assert!(is_loopback("localhost"));
    assert!(is_loopback("::1"));
    assert!(is_loopback("[::1]"));
    assert!(!is_loopback("0.0.0.0"));

    let mut cfg = HttpConfig {
        mode: TransportMode::Sse,
        host: "0.0.0.0".to_string(),
        port: 8765,
        token: String::new(),
    };
    assert!(validate_config(&cfg).is_err());
    cfg.token = "secret".to_string();
    assert!(validate_config(&cfg).is_ok());

    let mut h = BTreeMap::new();
    assert!(!check_auth(&h, "secret"));
    h.insert("authorization".to_string(), "Bearer wrong".to_string());
    assert!(!check_auth(&h, "secret"));
    h.insert("authorization".to_string(), "Bearer secret".to_string());
    assert!(check_auth(&h, "secret"));

    let local_cfg = HttpConfig {
        mode: TransportMode::Http,
        host: "127.0.0.1".to_string(),
        port: 8765,
        token: String::new(),
    };
    let mut hh = BTreeMap::new();
    hh.insert("host".to_string(), "127.0.0.1:8765".to_string());
    assert!(check_host_origin(&hh, &local_cfg));
    hh.insert("host".to_string(), "evil.example:8765".to_string());
    assert!(!check_host_origin(&hh, &local_cfg));
}

#[test]
fn sse_and_streamable_http_dispatch() {
    let db = Arc::new(InMemoryLocalDb::new());
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new("uME", "tok", dev, db, Arc::new(Noop));
    let mut server = McpServer::new(Some(Account::new(backend)));

    let sse_cfg = HttpConfig {
        mode: TransportMode::Sse,
        host: "127.0.0.1".to_string(),
        port: 8765,
        token: String::new(),
    };
    let mut local_headers = BTreeMap::new();
    local_headers.insert("host".to_string(), "127.0.0.1:8765".to_string());

    let sse_resp = handle_http_request(&mut server, &sse_cfg, "GET", "/sse", &local_headers, b"", 7, None);
    assert_eq!(sse_resp.status, "200 OK");
    assert_eq!(sse_resp.content_type, "text/event-stream");
    let sse_body = String::from_utf8(sse_resp.body).unwrap();
    assert!(sse_body.contains("event: endpoint"));
    assert!(sse_body.contains("/messages/?session_id=7"));

    let broker = SseBroker::new();
    let rx = broker.register(7);
    let rpc = br#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"line_whoami","arguments":{}}}"#;
    let sse_post = handle_http_request(
        &mut server,
        &sse_cfg,
        "POST",
        "/messages/?session_id=7",
        &local_headers,
        rpc,
        7,
        Some(&broker),
    );
    assert_eq!(sse_post.status, "200 OK");
    assert!(String::from_utf8(sse_post.body).unwrap().contains("uME"));
    let pushed = rx.try_recv().unwrap();
    assert!(pushed.starts_with("event: message\ndata: "));
    assert!(pushed.contains("uME"));

    let mut evil_headers = BTreeMap::new();
    evil_headers.insert("host".to_string(), "evil.example:8765".to_string());
    let forbidden = handle_http_request(&mut server, &sse_cfg, "GET", "/sse", &evil_headers, b"", 8, None);
    assert_eq!(forbidden.status, "403 Forbidden");

    let http_cfg = HttpConfig {
        mode: TransportMode::Http,
        host: "127.0.0.1".to_string(),
        port: 8765,
        token: "t1".to_string(),
    };
    let unauth = handle_http_request(&mut server, &http_cfg, "POST", "/mcp", &local_headers, rpc, 1, None);
    assert_eq!(unauth.status, "401 Unauthorized");

    let mut auth_headers = local_headers.clone();
    auth_headers.insert("authorization".to_string(), "Bearer t1".to_string());
    let ok = handle_http_request(&mut server, &http_cfg, "POST", "/mcp", &auth_headers, rpc, 1, None);
    assert_eq!(ok.status, "200 OK");
    assert!(String::from_utf8(ok.body).unwrap().contains("uME"));

    let not_found = handle_http_request(&mut server, &http_cfg, "GET", "/other", &auth_headers, b"", 1, None);
    assert_eq!(not_found.status, "404 Not Found");
}
