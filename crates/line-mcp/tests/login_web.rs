mod common;

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use common::fixture;
use line_android::login::{LoginEvents, LoginResult, LoginState};
use line_mcp::backend;
use line_mcp::login_web::{LoginSession, PAGE};
use serde_json::{json, Map, Value};

const ME: &str = "u00000000000000000000000000000000";

struct Page {
    status: u16,
    headers: Map<String, Value>,
    body: String,
}

fn get(url: &str) -> Page {
    let rest = url.strip_prefix("http://").unwrap();
    let (host, path) = rest.split_at(rest.find('/').unwrap());
    let mut stream = TcpStream::connect(host).unwrap();
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept: */*\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut raw = String::new();
    stream.read_to_string(&mut raw).unwrap();
    let (head, body) = raw.split_once("\r\n\r\n").unwrap();
    let mut lines = head.lines();
    let status = lines
        .next()
        .unwrap()
        .split(' ')
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    let headers = lines
        .filter_map(|l| l.split_once(':'))
        .map(|(k, v)| (k.trim().to_lowercase(), Value::from(v.trim())))
        .collect();
    Page {
        status,
        headers,
        body: body.to_string(),
    }
}

fn pixels(b64: &str) -> Vec<u8> {
    image::load_from_memory(&STANDARD.decode(b64).unwrap())
        .unwrap()
        .to_luma8()
        .into_raw()
}

fn snapshot(url: &str) -> Value {
    let page = get(&format!("{url}status"));
    let mut st: Value = serde_json::from_str(&page.body).unwrap();
    if let Some(u) = st["url"].as_str() {
        st["url"] = u.replace(url, "<url>").into();
    }
    let qr_png = st["qr"].as_str().is_some_and(|q| !q.is_empty());
    json!({"status": page.status, "content-type": page.headers["content-type"],
           "cache": page.headers["cache-control"], "referrer": page.headers["referrer-policy"],
           "json": st, "qr_png": qr_png})
}

fn compare_qr(got: &mut Value, want: &Value) {
    if let (Some(g), Some(w)) = (got["json"]["qr"].as_str(), want["json"]["qr"].as_str()) {
        assert_eq!(pixels(g), pixels(w));
        got["json"]["qr"] = want["json"]["qr"].clone();
    }
}

#[test]
fn page_and_flow() {
    let fx = fixture("mcp.json")["login_web"].clone();
    assert_eq!(PAGE, fx["page"]);
    let (gate, wait) = mpsc::channel::<()>();
    let flow = Box::new(move |events: &mut dyn LoginEvents| {
        events.qr(&format!("https://line.me/R/au/lgn/sq/SQ{}", "a".repeat(30)));
        wait.recv().unwrap();
        events.status("QR code scanned");
        wait.recv().unwrap();
        events.pin("123456");
        wait.recv().unwrap();
        events.status("PIN confirmed");
        wait.recv().unwrap();
        Ok(Some(LoginResult {
            mid: ME.into(),
            access_token: String::new(),
            refresh_token: None,
            token_v3: Map::new(),
            certificate: None,
            e2ee_key_ids: vec![1, 2],
            e2ee_error: None,
            post_login: None,
        }))
    });
    let session =
        LoginSession::with_flow(flow, Box::new(|| {}), false, Duration::from_secs(60)).unwrap();
    let url = session.url().unwrap();
    for _ in 0..50 {
        if session.state() == LoginState::WaitingScan {
            break;
        }
        thread::sleep(Duration::from_millis(50));
    }
    let steps = fx["steps"].as_array().unwrap();
    for (i, want) in steps.iter().enumerate() {
        if i > 0 {
            gate.send(()).unwrap();
            thread::sleep(Duration::from_millis(300));
        }
        let mut got = snapshot(&url);
        compare_qr(&mut got, want);
        assert_eq!(&got, want, "step {i}");
    }
    let page = get(&url);
    assert_eq!(page.status, fx["page_status"]);
    assert_eq!(page.headers["content-type"], fx["page_type"]);
    assert_eq!(page.body, PAGE);
    let missing = get(&url.replace(session.token(), "nope"));
    assert_eq!(
        json!({"status": missing.status, "body": missing.body, "type": missing.headers["content-type"]}),
        fx["missing"]
    );
    session.shutdown();
}

#[test]
fn failures() {
    let fx = fixture("mcp.json")["login_web"].clone();
    for (label, outcome) in [
        ("expired", Ok(None)),
        ("error", Err(backend::Error::new("boom"))),
    ] {
        let session = LoginSession::with_flow(
            Box::new(move |_| outcome),
            Box::new(|| {}),
            false,
            Duration::from_secs(60),
        )
        .unwrap();
        for _ in 0..50 {
            if !session.active() {
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
        let mut st = session.status();
        st["url"] = "<url>".into();
        assert_eq!(st, fx[label], "{label}");
        session.shutdown();
    }
}

#[test]
fn unstarted_session_reports_starting_without_url() {
    let session = LoginSession::unstarted();
    assert!(session.active());
    assert_eq!(session.url(), None);
    let st = session.status();
    assert_eq!(st["state"], "starting");
    assert_eq!(st["url"], Value::Null);
}
