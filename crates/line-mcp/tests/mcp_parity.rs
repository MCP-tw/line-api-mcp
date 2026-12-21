use line_android::{AndroidBackend, AndroidConfig, AndroidTabletDevice, InMemoryLocalDb};
use line_core::{Account, LineResult, Transport, TransportResponse};
use line_mcp::McpServer;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::Cursor;
use std::sync::Arc;

struct MockServer;

impl Transport for MockServer {
    fn post(
        &self,
        path: &str,
        _body: &[u8],
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        let mut headers = BTreeMap::new();
        let body = if path == "/CA5" {
            vec![1, 2, 10, 20]
        } else if path.starts_with("/r/talk/") {
            headers.insert("x-obs-oid".to_string(), "oid-mcp-1".to_string());
            Vec::new()
        } else if path == "/S4" {
            b"[]".to_vec()
        } else if path.contains("/ext/note/nt/") {
            br#"{"code":0,"result":{"ok":true}}"#.to_vec()
        } else {
            Vec::new()
        };
        Ok(TransportResponse {
            status: 200,
            headers,
            body,
        })
    }

    fn get(
        &self,
        path: &str,
        _extra_headers: &BTreeMap<String, String>,
        _access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        let body = if path.contains("/ext/note/nt/") {
            br#"{"code":0,"result":{"feeds":[{"postId":"p9"}]}}"#.to_vec()
        } else {
            Vec::new()
        };
        Ok(TransportResponse {
            status: 200,
            headers: BTreeMap::new(),
            body,
        })
    }
}

fn call_tool(server: &mut McpServer<AndroidBackend<MockServer>>, id: i64, name: &str, args: Value) -> Value {
    let resp = server
        .handle_value(&json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": { "name": name, "arguments": args }
        }))
        .unwrap();
    assert_eq!(resp["result"]["isError"], false, "tool {name} failed: {resp}");
    serde_json::from_str(resp["result"]["content"][0]["text"].as_str().unwrap()).unwrap()
}

#[test]
fn mcp_stdio_and_all_android_tools() {
    let db = Arc::new(InMemoryLocalDb::new());
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new("uME", "tok", dev, db, Arc::new(MockServer));
    backend.set_note_channel_token("ctok");
    let mut server = McpServer::new(Some(Account::new(backend)));

    let input = concat!(
        r#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}"#, "\n",
        r#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#, "\n",
        r#"{"jsonrpc":"2.0","id":2,"method":"tools/list"}"#, "\n"
    );
    let mut output = Vec::new();
    server.run_stdio(Cursor::new(input), &mut output).unwrap();
    let lines: Vec<&str> = std::str::from_utf8(&output).unwrap().lines().collect();
    assert_eq!(lines.len(), 2);

    let init: Value = serde_json::from_str(lines[0]).unwrap();
    assert_eq!(init["result"]["protocolVersion"], "2024-11-05");
    let tools: Value = serde_json::from_str(lines[1]).unwrap();
    let names: Vec<&str> = tools["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect();
    for expected in [
        "line_whoami",
        "line_send_message",
        "line_get_messages",
        "line_react",
        "line_forward_message",
        "line_get_announcements",
        "line_get_notes",
        "line_get_note_comments",
        "line_comment_note",
        "line_send_media",
        "line_send_images",
        "line_subscribe",
    ] {
        assert!(names.contains(&expected), "missing tool {expected}");
    }

    assert_eq!(call_tool(&mut server, 3, "line_whoami", json!({}))["mid"], "uME");
    assert_eq!(
        call_tool(&mut server, 4, "line_login_status", json!({}))["logged_in"],
        true
    );

    let chat = "cdeadbeef00112233445566778899aabb";
    let sent = call_tool(
        &mut server,
        5,
        "line_send_message",
        json!({ "chat_id": chat, "text": "hello mcp" }),
    );
    assert!(sent["message"]["id"].as_str().is_some());

    let msgs = call_tool(&mut server, 6, "line_get_messages", json!({ "chat_id": chat }));
    assert_eq!(msgs["messages"].as_array().unwrap().len(), 1);

    call_tool(
        &mut server,
        7,
        "line_react",
        json!({ "chat_id": chat, "message_id": "1001", "reaction": "love" }),
    );
    call_tool(
        &mut server,
        8,
        "line_forward_message",
        json!({
            "from_chat_id": chat,
            "message_id": "1001",
            "to_chat_id": chat,
            "text": "fwd"
        }),
    );

    let notes = call_tool(&mut server, 9, "line_get_notes", json!({ "chat_id": chat }));
    assert_eq!(notes["feeds"][0]["postId"], "p9");
    call_tool(
        &mut server,
        10,
        "line_get_note_comments",
        json!({ "chat_id": chat, "post_id": "p9" }),
    );
    call_tool(
        &mut server,
        11,
        "line_comment_note",
        json!({ "chat_id": chat, "post_id": "p9", "text": "ok" }),
    );

    let tmp_img = std::env::temp_dir().join("line_mcp_test.jpg");
    std::fs::write(&tmp_img, b"fakejpg").unwrap();
    let media = call_tool(
        &mut server,
        12,
        "line_send_media",
        json!({ "chat_id": chat, "file_path": tmp_img.to_str().unwrap() }),
    );
    assert_eq!(media["id"], "oid-mcp-1");
    let group = call_tool(
        &mut server,
        13,
        "line_send_images",
        json!({ "chat_id": chat, "file_paths": [tmp_img.to_str().unwrap()] }),
    );
    assert_eq!(group["results"].as_array().unwrap().len(), 1);
    let _ = std::fs::remove_file(&tmp_img);

    call_tool(&mut server, 14, "line_subscribe", json!({ "chat_id": chat }));
    let subs = call_tool(&mut server, 15, "line_list_subscriptions", json!({}));
    assert_eq!(subs["subscriptions"][0], chat);
    let rem = call_tool(&mut server, 16, "line_unsubscribe", json!({ "chat_id": chat }));
    assert!(rem["remaining"].as_array().unwrap().is_empty());

    let bad = server
        .handle_value(&json!({
            "jsonrpc": "2.0",
            "id": 17,
            "method": "tools/call",
            "params": { "name": "line_unknown", "arguments": {} }
        }))
        .unwrap();
    assert_eq!(bad["result"]["isError"], true);
}

#[test]
fn mcp_has_all_35_tools_and_new_handlers() {
    let tools = line_mcp::tool_definitions();
    assert_eq!(tools.len(), 35);
    let send_msg = tools.iter().find(|t| t["name"] == "line_send_message").unwrap();
    assert!(send_msg["inputSchema"]["properties"].get("chat_id").is_some());
    assert!(send_msg["inputSchema"]["properties"].get("text").is_some());

    let db = Arc::new(InMemoryLocalDb::new());
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let backend = AndroidBackend::new("uME", "tok", dev, db, Arc::new(MockServer));
    backend.local_store().upsert_contact(line_core::Contact {
        mid: "u1".to_string(),
        display_name: "Amy".to_string(),
        ..Default::default()
    });
    let mut member_mids = BTreeMap::new();
    member_mids.insert("u1".to_string(), 1);
    backend.local_store().upsert_group(line_core::Group {
        chat_mid: "c1".to_string(),
        chat_name: "Team".to_string(),
        extra: line_core::ChatExtra {
            group_extra: Some(line_core::GroupExtra {
                member_mids,
                invitee_mids: BTreeMap::new(),
            }),
        },
    });
    let mut server = McpServer::new(Some(Account::new(backend)));
    server.stickers().set_owned_package("pkg1", vec!["s1".to_string()]);
    server.push_event(json!({ "chat_id": "c1", "text": "ping" }));

    assert_eq!(
        call_tool(&mut server, 1, "line_search_contacts", json!({ "query": "amy" }))["contacts"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        call_tool(&mut server, 2, "line_search_groups", json!({ "query": "team" }))["groups"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        call_tool(&mut server, 3, "line_get_group_members", json!({ "chat_id": "c1" }))["members"][0]["displayName"],
        "Amy"
    );
    call_tool(
        &mut server,
        4,
        "line_describe_sticker",
        json!({ "package_id": "pkg1", "sticker_id": "s1", "description": "wave" }),
    );
    assert_eq!(
        call_tool(&mut server, 5, "line_list_owned_stickers", json!({}))["packages"][0],
        "pkg1"
    );
    assert_eq!(
        call_tool(&mut server, 6, "line_list_package_stickers", json!({ "package_id": "pkg1" }))["stickers"][0]["description"],
        "wave"
    );
    assert!(
        call_tool(&mut server, 7, "line_get_sticker_image", json!({ "sticker_id": "s1", "animated": true }))["url"]
            .as_str()
            .unwrap()
            .contains("sticker_animation@2x.png")
    );
    call_tool(
        &mut server,
        8,
        "line_send_sticker",
        json!({ "chat_id": "cdeadbeef00112233445566778899aabb", "package_id": "pkg1", "sticker_id": "s1" }),
    );
    assert_eq!(
        call_tool(&mut server, 9, "line_list_frequent_stickers", json!({}))["stickers"].as_array().unwrap().len(),
        1
    );
    assert_eq!(
        call_tool(&mut server, 10, "line_wait_events", json!({}))["events"].as_array().unwrap().len(),
        1
    );
    assert_eq!(
        call_tool(&mut server, 11, "line_confirm_channel", json!({ "code": "abc" }))["confirmed"],
        true
    );
    assert_eq!(
        call_tool(&mut server, 12, "line_auto_reply", json!({ "chat_id": "cdeadbeef00112233445566778899aabb", "text": "ok" }))["count"],
        1
    );
    assert_eq!(
        call_tool(&mut server, 13, "line_search_messages", json!({ "chat_id": "cdeadbeef00112233445566778899aabb", "query": "ok" }))["messages"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        call_tool(&mut server, 14, "line_get_media", json!({ "chat_id": "c1", "message_id": "m1", "original": true }))["preview"],
        false
    );
    assert_eq!(
        call_tool(&mut server, 15, "line_logout", json!({}))["logged_in"],
        false
    );
    assert_eq!(
        call_tool(&mut server, 16, "line_login", json!({}))["status"],
        "qr_required"
    );
}
