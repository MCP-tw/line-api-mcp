pub mod http;

use line_android::stickers::{sticker_cdn_url, StickerStore};
use line_core::{Account, Backend, Message};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{BufRead, Write};

pub const PROTOCOL_VERSION: &str = "2024-11-05";

pub struct McpServer<B: Backend> {
    account: Option<Account<B>>,
    subscriptions: BTreeSet<String>,
    stickers: StickerStore,
    pending_events: Vec<Value>,
    auto_reply_counts: BTreeMap<String, u64>,
    confirmed_channels: BTreeSet<String>,
}

impl<B: Backend> McpServer<B> {
    pub fn new(account: Option<Account<B>>) -> Self {
        Self {
            account,
            subscriptions: BTreeSet::new(),
            stickers: StickerStore::new(),
            pending_events: Vec::new(),
            auto_reply_counts: BTreeMap::new(),
            confirmed_channels: BTreeSet::new(),
        }
    }

    pub fn push_event(&mut self, event: Value) {
        self.pending_events.push(event);
    }

    pub fn stickers(&self) -> &StickerStore {
        &self.stickers
    }

    pub fn run_stdio<R: BufRead, W: Write>(&mut self, reader: R, mut writer: W) -> std::io::Result<()> {
        for line in reader.lines() {
            let line = line?;
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            if let Some(resp) = self.handle_raw(trimmed) {
                let text = serde_json::to_string(&resp)?;
                writeln!(writer, "{text}")?;
                writer.flush()?;
            }
        }
        Ok(())
    }

    pub fn handle_raw(&mut self, raw: &str) -> Option<Value> {
        let req: Value = match serde_json::from_str(raw) {
            Ok(v) => v,
            Err(e) => {
                return Some(json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32700, "message": format!("parse error: {e}") }
                }));
            }
        };
        self.handle_value(&req)
    }

    pub fn handle_value(&mut self, req: &Value) -> Option<Value> {
        let id = req.get("id").cloned();
        let method = req.get("method").and_then(|v| v.as_str()).unwrap_or("");
        let params = req.get("params").cloned().unwrap_or_else(|| json!({}));

        if id.is_none() || method.starts_with("notifications/") {
            return None;
        }
        let id = id.unwrap();

        match method {
            "initialize" => Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": { "tools": {} },
                    "serverInfo": {
                        "name": "line-api-mcp-rust",
                        "version": env!("CARGO_PKG_VERSION")
                    }
                }
            })),
            "ping" => Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {}
            })),
            "tools/list" => Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": { "tools": tool_definitions() }
            })),
            "tools/call" => {
                let name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
                let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
                let result = self.call_tool(name, &args);
                Some(json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": result
                }))
            }
            _ => Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": { "code": -32601, "message": format!("method not found: {method}") }
            })),
        }
    }

    fn text_result(val: Value, is_error: bool) -> Value {
        json!({
            "content": [{ "type": "text", "text": val.to_string() }],
            "isError": is_error
        })
    }

    fn err_result(msg: impl Into<String>) -> Value {
        Self::text_result(json!({ "error": msg.into() }), true)
    }

    fn call_tool(&mut self, name: &str, args: &Value) -> Value {
        match name {
            "line_login" => {
                let mode = args.get("mode").and_then(|v| v.as_str()).unwrap_or("web");
                return Self::text_result(
                    json!({
                        "status": if self.account.is_some() { "already_logged_in" } else { "qr_required" },
                        "mode": mode,
                        "platform": "android"
                    }),
                    false,
                );
            }
            "line_logout" => {
                let forget_cert = args
                    .get("forget_certificate")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                let _ = self.account.take();
                self.subscriptions.clear();
                self.pending_events.clear();
                return Self::text_result(
                    json!({
                        "ok": true,
                        "logged_in": false,
                        "forget_certificate": forget_cert
                    }),
                    false,
                );
            }
            "line_login_status" => {
                let logged_in = self.account.is_some();
                let platform = self
                    .account
                    .as_ref()
                    .map(|a| a.platform())
                    .unwrap_or("android");
                let mid = self.account.as_ref().map(|a| a.mid()).unwrap_or("");
                return Self::text_result(
                    json!({
                        "logged_in": logged_in,
                        "platform": platform,
                        "mid": mid
                    }),
                    false,
                );
            }
            "line_subscribe" => {
                let mut added = Vec::new();
                if let Some(cid) = args.get("chat_id").and_then(|v| v.as_str()) {
                    self.subscriptions.insert(cid.to_string());
                    added.push(cid.to_string());
                } else if let Some(arr) = args.get("chat_id").and_then(|v| v.as_array()) {
                    for item in arr {
                        if let Some(cid) = item.as_str() {
                            self.subscriptions.insert(cid.to_string());
                            added.push(cid.to_string());
                        }
                    }
                }
                let from_mids = args.get("from_mids").cloned().unwrap_or_else(|| json!([]));
                let only_mentions = args
                    .get("only_mentions")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                return Self::text_result(
                    json!({
                        "subscribed": added,
                        "from_mids": from_mids,
                        "only_mentions": only_mentions
                    }),
                    false,
                );
            }
            "line_unsubscribe" => {
                let cid = args.get("chat_id").and_then(|v| v.as_str()).unwrap_or("");
                if cid.is_empty() {
                    self.subscriptions.clear();
                } else {
                    self.subscriptions.remove(cid);
                }
                let list: Vec<&String> = self.subscriptions.iter().collect();
                return Self::text_result(json!({ "remaining": list }), false);
            }
            "line_list_subscriptions" => {
                let list: Vec<&String> = self.subscriptions.iter().collect();
                return Self::text_result(json!({ "subscriptions": list }), false);
            }
            "line_wait_events" => {
                let wait_secs = args
                    .get("wait_seconds")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(0)
                    .min(60);
                if self.pending_events.is_empty() && wait_secs > 0 {
                    std::thread::sleep(std::time::Duration::from_millis(50));
                }
                let events = std::mem::take(&mut self.pending_events);
                return Self::text_result(
                    json!({ "events": events, "waited_seconds": wait_secs }),
                    false,
                );
            }
            "line_confirm_channel" => {
                let Some(code) = args.get("code").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing code");
                };
                self.confirmed_channels.insert(code.to_string());
                return Self::text_result(json!({ "confirmed": true, "code": code }), false);
            }
            "line_get_sticker_image" => {
                let Some(sticker_id) = args.get("sticker_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing sticker_id");
                };
                let animated = args.get("animated").and_then(|v| v.as_bool()).unwrap_or(false);
                return Self::text_result(
                    json!({
                        "sticker_id": sticker_id,
                        "url": sticker_cdn_url(sticker_id, animated)
                    }),
                    false,
                );
            }
            "line_list_frequent_stickers" => {
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                let items = self.stickers.list_frequent(limit, None);
                return Self::text_result(json!({ "stickers": items }), false);
            }
            "line_list_owned_stickers" => {
                let packages = self.stickers.list_owned_packages();
                return Self::text_result(json!({ "packages": packages }), false);
            }
            "line_list_package_stickers" => {
                let Some(package_id) = args.get("package_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing package_id");
                };
                let stickers = self.stickers.list_package_stickers(package_id);
                return Self::text_result(json!({ "package_id": package_id, "stickers": stickers }), false);
            }
            "line_describe_sticker" => {
                let Some(package_id) = args.get("package_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing package_id");
                };
                let Some(sticker_id) = args.get("sticker_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing sticker_id");
                };
                let Some(description) = args.get("description").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing description");
                };
                return Self::text_result(
                    self.stickers.describe(package_id, sticker_id, description),
                    false,
                );
            }
            _ => {}
        }

        let Some(ref acct) = self.account else {
            return Self::err_result("Not logged in");
        };

        let res = match name {
            "line_whoami" => Ok(json!({
                "platform": acct.platform(),
                "mid": acct.mid(),
                "profile": acct.backend().profile()
            })),
            "line_search_contacts" => {
                let query = args.get("query").and_then(|v| v.as_str()).unwrap_or("");
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                acct.search_contacts(query, limit)
                    .map(|contacts| json!({ "contacts": contacts }))
            }
            "line_search_groups" => {
                let query = args.get("query").and_then(|v| v.as_str()).unwrap_or("");
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                let include_invited = args
                    .get("include_invited")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                acct.search_groups(query, limit, include_invited)
                    .map(|groups| json!({ "groups": groups }))
            }
            "line_get_group_members" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let include_invitees = args
                    .get("include_invitees")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                acct.get_group_members(chat_id, include_invitees)
                    .map(|members| json!({ "members": members }))
            }
            "line_search_messages" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(query) = args.get("query").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing query");
                };
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                acct.search_messages(chat_id, query, limit)
                    .map(|messages| json!({ "messages": messages }))
            }
            "line_list_recent_chats" => {
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                let exclude_official = args
                    .get("exclude_official")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false);
                acct.list_recent_chats().map(|boxes| {
                    let mut out: Vec<_> = boxes
                        .into_iter()
                        .filter(|b| !exclude_official || !b.id.starts_with('v'))
                        .collect();
                    out.truncate(limit);
                    json!({ "chats": out })
                })
            }
            "line_list_unread" => {
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                let exclude_official = args
                    .get("exclude_official")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
                acct.list_unread().map(|boxes| {
                    let mut out: Vec<_> = boxes
                        .into_iter()
                        .filter(|b| !exclude_official || !b.id.starts_with('v'))
                        .collect();
                    out.truncate(limit);
                    json!({ "unread": out })
                })
            }
            "line_get_messages" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let count = args.get("count").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                acct.get_messages(chat_id, count)
                    .map(|msgs| json!({ "messages": msgs }))
            }
            "line_send_message" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(text) = args.get("text").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing text");
                };
                let reply_to = args.get("reply_to_message_id").and_then(|v| v.as_str());
                acct.send_message(chat_id, text, None, reply_to)
                    .map(|m| json!({ "message": m }))
            }
            "line_auto_reply" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let text = args.get("text").and_then(|v| v.as_str()).unwrap_or("");
                let reply_to = args.get("reply_to_message_id").and_then(|v| v.as_str());
                let out = acct.send_message(chat_id, text, None, reply_to);
                if out.is_ok() {
                    *self.auto_reply_counts.entry(chat_id.to_string()).or_insert(0) += 1;
                }
                out.map(|m| {
                    json!({
                        "message": m,
                        "count": self.auto_reply_counts.get(chat_id).copied().unwrap_or(0)
                    })
                })
            }
            "line_send_sticker" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(package_id) = args.get("package_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing package_id");
                };
                let Some(sticker_id) = args.get("sticker_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing sticker_id");
                };
                let version = args.get("version").and_then(|v| v.as_str()).unwrap_or("1");
                self.stickers.record_use(package_id, sticker_id, 0);
                acct.backend()
                    .send_sticker(chat_id, package_id, sticker_id, version)
                    .map(|m| json!({ "message": m }))
            }
            "line_unsend_message" => {
                let Some(message_id) = args.get("message_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing message_id");
                };
                let msg = Message {
                    id: message_id.to_string(),
                    ..Default::default()
                };
                acct.unsend_message(&msg, 0)
                    .map(|_| json!({ "ok": true, "message_id": message_id }))
            }
            "line_get_read_status" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                acct.get_read_status(chat_id)
                    .map(|r| json!({ "ranges": r }))
            }
            "line_react" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(message_id) = args.get("message_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing message_id");
                };
                let reaction = args
                    .get("reaction")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty());
                acct.react(chat_id, message_id, reaction)
                    .map(|_| json!({ "ok": true }))
            }
            "line_forward_message" => {
                let Some(from_chat_id) = args.get("from_chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing from_chat_id");
                };
                let Some(message_id) = args.get("message_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing message_id");
                };
                let Some(to_chat_id) = args.get("to_chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing to_chat_id");
                };
                let text = args.get("text").and_then(|v| v.as_str()).map(String::from);
                let ct = args.get("content_type").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                let msg = Message {
                    id: message_id.to_string(),
                    content_type: ct,
                    text,
                    ..Default::default()
                };
                acct.forward_message(from_chat_id, &msg, to_chat_id)
                    .map(|m| json!({ "message": m }))
            }
            "line_get_announcements" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                acct.get_announcements(chat_id)
                    .map(|items| json!({ "announcements": items }))
            }
            "line_get_notes" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(10) as usize;
                acct.get_notes(chat_id, limit)
            }
            "line_get_note_comments" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(post_id) = args.get("post_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing post_id");
                };
                let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
                acct.get_note_comments(chat_id, post_id, limit)
            }
            "line_comment_note" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(post_id) = args.get("post_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing post_id");
                };
                let Some(text) = args.get("text").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing text");
                };
                acct.comment_note(chat_id, post_id, text)
            }
            "line_get_media" => {
                let Some(_chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(message_id) = args.get("message_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing message_id");
                };
                let original = args.get("original").and_then(|v| v.as_bool()).unwrap_or(false);
                let ct = args.get("content_type").and_then(|v| v.as_i64()).unwrap_or(1) as i32;
                let msg = Message {
                    id: message_id.to_string(),
                    content_type: ct,
                    ..Default::default()
                };
                acct.backend().download_media(&msg, !original).map(|d| {
                    use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
                    json!({
                        "size": d.data.len(),
                        "mime": d.mime,
                        "preview": !original,
                        "data_base64": BASE64.encode(&d.data)
                    })
                })
            }
            "line_send_media" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(file_path) = args.get("file_path").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing file_path");
                };
                let as_file = args.get("as_file").and_then(|v| v.as_bool()).unwrap_or(false);
                let data = match std::fs::read(file_path) {
                    Ok(d) => d,
                    Err(e) => return Self::err_result(format!("cannot read file: {e}")),
                };
                let name = std::path::Path::new(file_path)
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or("file");
                acct.send_media(chat_id, &data, name, as_file)
            }
            "line_send_images" => {
                let Some(chat_id) = args.get("chat_id").and_then(|v| v.as_str()) else {
                    return Self::err_result("missing chat_id");
                };
                let Some(paths) = args.get("file_paths").and_then(|v| v.as_array()) else {
                    return Self::err_result("missing file_paths");
                };
                let mut items = Vec::with_capacity(paths.len());
                for p in paths {
                    let Some(ps) = p.as_str() else {
                        return Self::err_result("file_paths entries must be strings");
                    };
                    match std::fs::read(ps) {
                        Ok(d) => items.push(d),
                        Err(e) => return Self::err_result(format!("cannot read {ps}: {e}")),
                    }
                }
                acct.send_image_group(chat_id, &items)
                    .map(|r| json!({ "results": r }))
            }
            _ => return Self::err_result(format!("unknown tool: {name}")),
        };

        match res {
            Ok(v) => Self::text_result(v, false),
            Err(e) => Self::err_result(e.to_string()),
        }
    }
}

pub fn tool_definitions() -> Vec<Value> {
    vec![
        json!({"name": "line_login", "description": "Start QR login flow.", "inputSchema": {"type": "object", "properties": {"mode": {"type": "string"}, "theme": {"type": "string"}, "open_browser": {"type": "boolean"}}}}),
        json!({"name": "line_logout", "description": "Log out and clear session state.", "inputSchema": {"type": "object", "properties": {"forget_certificate": {"type": "boolean"}}}}),
        json!({"name": "line_login_status", "description": "Check login status.", "inputSchema": {"type": "object", "properties": {"include_qr": {"type": "boolean"}, "theme": {"type": "string"}}}}),
        json!({"name": "line_whoami", "description": "Return logged-in account mid and profile.", "inputSchema": {"type": "object", "properties": {}}}),
        json!({"name": "line_search_contacts", "description": "Search local contacts.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}, "refresh": {"type": "boolean"}}}}),
        json!({"name": "line_search_groups", "description": "Search local groups.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}, "include_invited": {"type": "boolean"}}}}),
        json!({"name": "line_get_group_members", "description": "List members of a group chat.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "include_invitees": {"type": "boolean"}}, "required": ["chat_id"]}}),
        json!({"name": "line_list_recent_chats", "description": "List recent chats.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "refresh": {"type": "boolean"}, "exclude_official": {"type": "boolean"}}}}),
        json!({"name": "line_list_unread", "description": "List unread chats.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "messages_per_chat": {"type": "integer"}, "exclude_official": {"type": "boolean"}}}}),
        json!({"name": "line_get_messages", "description": "Get recent messages from a chat.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "count": {"type": "integer"}, "before_message_id": {"type": "string"}}, "required": ["chat_id"]}}),
        json!({"name": "line_search_messages", "description": "Search messages in a chat.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "query": {"type": "string"}, "max_pages": {"type": "integer"}, "limit": {"type": "integer"}}, "required": ["chat_id", "query"]}}),
        json!({"name": "line_send_message", "description": "Send a text message.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "text": {"type": "string"}, "reply_to_message_id": {"type": "string"}}, "required": ["chat_id", "text"]}}),
        json!({"name": "line_unsend_message", "description": "Unsend a message.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "message_id": {"type": "string"}}, "required": ["chat_id", "message_id"]}}),
        json!({"name": "line_get_read_status", "description": "Get read receipt ranges.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "message_ids": {"type": "array", "items": {"type": "string"}}, "count": {"type": "integer"}}, "required": ["chat_id"]}}),
        json!({"name": "line_send_media", "description": "Send image, video, audio, or file.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "file_path": {"type": "string"}, "quality": {"type": "string"}, "as_file": {"type": "boolean"}}, "required": ["chat_id", "file_path"]}}),
        json!({"name": "line_send_images", "description": "Send multiple images as a group.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "file_paths": {"type": "array", "items": {"type": "string"}}, "quality": {"type": "string"}}, "required": ["chat_id", "file_paths"]}}),
        json!({"name": "line_get_media", "description": "Download media or preview.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "message_id": {"type": "string"}, "original": {"type": "boolean"}, "save": {"type": "boolean"}}, "required": ["chat_id", "message_id"]}}),
        json!({"name": "line_subscribe", "description": "Subscribe to chat updates.", "inputSchema": {"type": "object", "properties": {"chat_id": {}, "from_mids": {"type": "array", "items": {"type": "string"}}, "only_mentions": {"type": "boolean"}}, "required": ["chat_id"]}}),
        json!({"name": "line_unsubscribe", "description": "Unsubscribe from chat updates.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}}}}),
        json!({"name": "line_list_subscriptions", "description": "List active subscriptions.", "inputSchema": {"type": "object", "properties": {}}}),
        json!({"name": "line_wait_events", "description": "Drain pending subscription events.", "inputSchema": {"type": "object", "properties": {"wait_seconds": {"type": "integer"}}}}),
        json!({"name": "line_confirm_channel", "description": "Confirm subscription channel code.", "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}),
        json!({"name": "line_auto_reply", "description": "Send an automated reply.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "text": {"type": "string"}, "reply_to_message_id": {"type": "string"}}, "required": ["chat_id"]}}),
        json!({"name": "line_get_sticker_image", "description": "Get sticker CDN image URL.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "message_id": {"type": "string"}, "sticker_id": {"type": "string"}, "animated": {"type": "boolean"}}}}),
        json!({"name": "line_list_frequent_stickers", "description": "List frequently used stickers.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "days": {"type": "integer"}}}}),
        json!({"name": "line_list_owned_stickers", "description": "List owned sticker packages.", "inputSchema": {"type": "object", "properties": {"refresh": {"type": "boolean"}}}}),
        json!({"name": "line_list_package_stickers", "description": "List stickers in a package.", "inputSchema": {"type": "object", "properties": {"package_id": {"type": "string"}}, "required": ["package_id"]}}),
        json!({"name": "line_send_sticker", "description": "Send a sticker message.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "package_id": {"type": "string"}, "sticker_id": {"type": "string"}, "version": {"type": "string"}}, "required": ["chat_id", "package_id", "sticker_id"]}}),
        json!({"name": "line_describe_sticker", "description": "Store a custom description for a sticker.", "inputSchema": {"type": "object", "properties": {"package_id": {"type": "string"}, "sticker_id": {"type": "string"}, "description": {"type": "string"}}, "required": ["package_id", "sticker_id", "description"]}}),
        json!({"name": "line_react", "description": "React to a message or cancel reaction.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "message_id": {"type": "string"}, "reaction": {"type": "string"}}, "required": ["chat_id", "message_id"]}}),
        json!({"name": "line_forward_message", "description": "Forward a message to another chat.", "inputSchema": {"type": "object", "properties": {"from_chat_id": {"type": "string"}, "message_id": {"type": "string"}, "to_chat_id": {"type": "string"}}, "required": ["from_chat_id", "message_id", "to_chat_id"]}}),
        json!({"name": "line_get_announcements", "description": "List group chat announcements.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}}, "required": ["chat_id"]}}),
        json!({"name": "line_get_notes", "description": "List notes in a group chat.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["chat_id"]}}),
        json!({"name": "line_get_note_comments", "description": "List comments on a group note.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "post_id": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["chat_id", "post_id"]}}),
        json!({"name": "line_comment_note", "description": "Create a comment on a group note.", "inputSchema": {"type": "object", "properties": {"chat_id": {"type": "string"}, "post_id": {"type": "string"}, "text": {"type": "string"}}, "required": ["chat_id", "post_id", "text"]}}),
    ]
}
