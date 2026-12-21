mod common;

use std::sync::{Arc, Mutex};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use common::{fixture, isolate, mask_urls, FakeBackend, Recorder};
use line_mcp::protocol::{notification, Connection, Kind, Step};
use line_mcp::server::Server;
use line_mcp::watch::CHANNEL_METHOD;
use serde_json::{json, Value};

const FAKE_PID: u32 = 0x7fff_fff0;
const ADDED_TOOLS: &[&str] = &[
    "line_create_post",
    "line_update_post",
    "line_delete_post",
    "line_like_post",
    "line_share_post",
    "line_list_albums",
    "line_get_album_photos",
    "line_get_album_photo",
    "line_create_album",
    "line_rename_album",
    "line_delete_album",
    "line_add_album_photos",
    "line_send_location",
    "line_login_email",
];

fn normalize(line: &str) -> Value {
    let mut value: Value = serde_json::from_str(&mask_urls(line)).unwrap();
    if let Some(tools) = value
        .pointer_mut("/result/tools")
        .and_then(Value::as_array_mut)
    {
        tools.retain(|t| !ADDED_TOOLS.contains(&t["name"].as_str().unwrap_or_default()));
    }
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

fn run_tools(table: Value, calls: &[(&str, Value)]) -> (Vec<Value>, Vec<Value>) {
    let recorder = Recorder::new(Some(table));
    let server = Server::new(Arc::new(FakeBackend(recorder.clone())), FAKE_PID);
    let mut connection = Connection::new(server.clone(), Kind::Dual);
    let mut lines = vec![
        json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "agy", "version": "1"}}}),
        json!({"jsonrpc": "2.0", "method": "notifications/initialized"}),
    ];
    for (i, (name, args)) in calls.iter().enumerate() {
        lines.push(json!({"jsonrpc": "2.0", "id": 10 + i, "method": "tools/call", "params": {"name": name, "arguments": args}}));
    }
    let mut out = Vec::new();
    for line in lines {
        let reply = match connection.handle_line(&line.to_string()) {
            Some(Step::Reply(reply)) => Some(reply),
            Some(Step::Call(job)) => Some(job()),
            None => None,
        };
        if let Some(reply) = reply {
            out.push(serde_json::from_str(&reply).unwrap());
        }
    }
    server.stop();
    (out, recorder.calls())
}

#[test]
fn linejs_post_tools() {
    let _env = isolate();
    for name in [
        "line_create_post",
        "line_update_post",
        "line_delete_post",
        "line_share_post",
    ] {
        let description = line_mcp::tools::find(name).unwrap()["description"]
            .as_str()
            .unwrap()
            .to_lowercase();
        assert!(description.contains("confirm"), "{name}");
    }
    let ok = json!({"return": {"ok": true}});
    let table = json!({
        "create_post": ok, "update_post": ok, "delete_post": ok, "like_post": ok, "share_post": ok,
    });
    let (out, calls) = run_tools(
        table,
        &[
            ("line_create_post", json!({"text": "hi"})),
            ("line_create_post", json!({"chat_id": "c1", "text": "hi"})),
            (
                "line_update_post",
                json!({"chat_id": "c1", "post_id": "9", "text": "new"}),
            ),
            ("line_delete_post", json!({"post_id": "9"})),
            ("line_like_post", json!({"chat_id": "c1", "post_id": "9"})),
            (
                "line_share_post",
                json!({"post_id": "9", "to_chat_id": "u2"}),
            ),
        ],
    );
    assert_eq!(
        Value::Array(calls),
        json!([
            {"method": "create_post", "args": {"chat_id": null, "text": "hi"}},
            {"method": "create_post", "args": {"chat_id": "c1", "text": "hi"}},
            {"method": "update_post", "args": {"chat_id": "c1", "post_id": "9", "text": "new"}},
            {"method": "delete_post", "args": {"chat_id": null, "post_id": "9"}},
            {"method": "like_post", "args": {"chat_id": "c1", "post_id": "9", "like": "good"}},
            {"method": "share_post", "args": {"chat_id": null, "post_id": "9", "to_chat_id": "u2"}},
        ])
    );
    assert_eq!(out.len(), 7);
    assert!(out[1..].iter().all(|o| o["result"]["isError"] == false));
}

#[test]
fn album_tools() {
    let _env = isolate();
    for name in [
        "line_create_album",
        "line_rename_album",
        "line_delete_album",
        "line_add_album_photos",
    ] {
        let description = line_mcp::tools::find(name).unwrap()["description"]
            .as_str()
            .unwrap()
            .to_lowercase();
        assert!(description.contains("confirm"), "{name}");
    }
    let ok = json!({"return": {"ok": true}});
    let table = json!({
        "list_albums": ok, "get_album_photos": ok, "create_album": ok, "rename_album": ok,
        "delete_album": ok, "add_album_photos": ok,
        "get_album_photo": {"return": {"oid": "o1", "inline_image": true, "data_b64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="}},
    });
    let (out, calls) = run_tools(
        table,
        &[
            ("line_list_albums", json!({"chat_id": "c1"})),
            (
                "line_get_album_photos",
                json!({"chat_id": "c1", "album_id": "7", "cursor": "n"}),
            ),
            (
                "line_get_album_photo",
                json!({"chat_id": "c1", "album_id": "7", "oid": "o1"}),
            ),
            (
                "line_create_album",
                json!({"chat_id": "c1", "title": "trip"}),
            ),
            (
                "line_rename_album",
                json!({"chat_id": "c1", "album_id": "7", "title": "trip 2"}),
            ),
            (
                "line_delete_album",
                json!({"chat_id": "c1", "album_id": "7"}),
            ),
            (
                "line_add_album_photos",
                json!({"chat_id": "c1", "album_id": "7", "file_paths": ["/a.jpg"]}),
            ),
        ],
    );
    assert_eq!(
        Value::Array(calls),
        json!([
            {"method": "list_albums", "args": {"chat_id": "c1", "cursor": null}},
            {"method": "get_album_photos", "args": {"chat_id": "c1", "album_id": "7", "cursor": "n"}},
            {"method": "get_album_photo", "args": {"chat_id": "c1", "album_id": "7", "oid": "o1", "save": false}},
            {"method": "create_album", "args": {"chat_id": "c1", "title": "trip"}},
            {"method": "rename_album", "args": {"chat_id": "c1", "album_id": "7", "title": "trip 2"}},
            {"method": "delete_album", "args": {"chat_id": "c1", "album_id": "7"}},
            {"method": "add_album_photos", "args": {"chat_id": "c1", "album_id": "7", "file_paths": ["/a.jpg"]}},
        ])
    );
    let photo = &out[3]["result"]["content"];
    assert_eq!(photo[1]["type"], "image");
    assert!(out[1..].iter().all(|o| o["result"]["isError"] == false));
}

#[test]
fn location_tool() {
    let _env = isolate();
    let tool = line_mcp::tools::find("line_send_location").unwrap();
    assert!(tool["description"].as_str().unwrap().contains("confirm"));
    let table = json!({"send_location": {"return": {"sent": true}}});
    let (out, calls) = run_tools(
        table,
        &[(
            "line_send_location",
            json!({"chat_id": "u1", "latitude": 25.033964, "longitude": 121.564468, "title": "Taipei 101"}),
        )],
    );
    assert_eq!(
        Value::Array(calls),
        json!([{"method": "send_location", "args": {
            "chat_id": "u1", "latitude": 25.033964, "longitude": 121.564468, "title": "Taipei 101", "address": null,
        }}])
    );
    assert_eq!(out[1]["result"]["isError"], false);
}

#[test]
fn email_login_tool_hides_the_password() {
    let _env = isolate();
    let password = "Hunter2!pass";
    let (out, calls) = run_tools(
        json!({}),
        &[
            ("line_login_email", json!({"password": password})),
            (
                "line_login_email",
                json!({"email": "a@example.com", "password": 12345678}),
            ),
            (
                "line_login_email",
                json!({"email": "a@example.com", "password": password}),
            ),
        ],
    );
    let text = serde_json::to_string(&out).unwrap();
    assert!(!text.contains(password));
    assert!(!text.contains("12345678"));
    assert!(out[1]["result"]["content"][0]["text"]
        .as_str()
        .unwrap()
        .contains("email\n  Field required"));
    assert_eq!(out[3]["result"]["isError"], false);
    assert!(!Value::Array(calls).to_string().contains(password));
    let started: Value =
        serde_json::from_str(out[3]["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
    assert!(started["instructions"].as_str().unwrap().contains("PIN"));
}
