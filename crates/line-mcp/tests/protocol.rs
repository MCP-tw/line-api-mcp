mod common;

use std::sync::{Arc, Mutex};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use common::{fixture, isolate, mask_urls, FakeBackend, Recorder};
use line_mcp::protocol::{notification, Connection, Kind, Step};
use line_mcp::server::Server;
use line_mcp::watch::CHANNEL_METHOD;
use serde_json::Value;

const FAKE_PID: u32 = 0x7fff_fff0;

fn normalize(line: &str) -> Value {
    let mut value: Value = serde_json::from_str(&mask_urls(line)).unwrap();
    if let Some(blocks) = value
        .pointer_mut("/result/content")
        .and_then(Value::as_array_mut)
    {
        for block in blocks.iter_mut().filter(|b| b["mimeType"] == "image/jpeg") {
            let data = STANDARD.decode(block["data"].as_str().unwrap()).unwrap();
            let img = image::load_from_memory(&data).unwrap();
            block["data"] = format!("{}x{}", img.width(), img.height()).into();
        }
    }
    value
}

fn replay(name: &str, steps: &Value, fake: Option<&Value>, kind: Kind) {
    let recorder = Recorder::new(fake.cloned());
    let server = Server::new(Arc::new(FakeBackend(recorder.clone())), FAKE_PID);
    let pushed = Arc::new(Mutex::new(Vec::new()));
    if kind == Kind::Channel {
        let sink = pushed.clone();
        server.set_channel(Some(Arc::new(move |params| {
            sink.lock()
                .unwrap()
                .push(notification(CHANNEL_METHOD, params));
            Ok(())
        })));
    }
    let mut connection = Connection::new(server.clone(), kind);
    for (i, step) in steps.as_array().unwrap().iter().enumerate() {
        let before = recorder.calls().len();
        let mut out: Vec<String> = match connection.handle_line(step["in"].as_str().unwrap()) {
            Some(Step::Reply(reply)) => vec![reply],
            Some(Step::Call(job)) => vec![job()],
            None => vec![],
        };
        out.splice(0..0, pushed.lock().unwrap().drain(..));
        let want: Vec<Value> = step["out"]
            .as_array()
            .unwrap()
            .iter()
            .map(|o| normalize(o.as_str().unwrap()))
            .collect();
        let got: Vec<Value> = out.iter().map(|o| normalize(o)).collect();
        assert_eq!(got, want, "{name} step {i}: {}", step["in"]);
        let calls = recorder.calls()[before..].to_vec();
        let want_calls = step.get("calls").cloned().unwrap_or(Value::Array(vec![]));
        assert_eq!(
            Value::Array(calls),
            want_calls,
            "{name} step {i} calls: {}",
            step["in"]
        );
    }
    server.stop();
}

fn stdio() -> Value {
    fixture("mcp.json")["stdio"].clone()
}

#[test]
fn handshake_era() {
    let _env = isolate();
    let s = stdio();
    replay("handshake", &s["handshake"], Some(&s["fake"]), Kind::Dual);
    for (i, steps) in s["versions"].as_array().unwrap().iter().enumerate() {
        replay(&format!("versions {i}"), steps, None, Kind::Dual);
    }
    replay("matrix legacy", &s["matrix"]["legacy"], None, Kind::Dual);
}

#[test]
fn modern_era() {
    let _env = isolate();
    let s = stdio();
    replay("modern", &s["modern"], Some(&s["fake"]), Kind::Dual);
    replay(
        "modern_unknown_first",
        &s["modern_unknown_first"],
        None,
        Kind::Dual,
    );
    replay("matrix modern", &s["matrix"]["modern"], None, Kind::Dual);
}

#[test]
fn channel_mode() {
    let _env = isolate();
    let s = stdio();
    replay(
        "matrix channel",
        &s["matrix"]["channel"],
        None,
        Kind::Channel,
    );
    replay("channel", &s["channel"], None, Kind::Channel);
}

#[test]
fn tool_calls() {
    let _env = isolate();
    let s = stdio();
    replay("tools", &s["tools"], Some(&s["fake"]), Kind::Dual);
}

#[test]
fn not_logged_in() {
    let _env = isolate();
    let s = stdio();
    replay("not_logged_in", &s["not_logged_in"], None, Kind::Dual);
    std::env::set_var("LINE_WATCH_DELIVERY", "bogus");
    replay("bad_delivery", &s["bad_delivery"], None, Kind::Dual);
    std::env::remove_var("LINE_WATCH_DELIVERY");
}
