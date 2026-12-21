use serde_json::{json, Value};

pub const SERVER_NAME: &str = "line";
const VERSION: &str = match option_env!("LINE_MCP_VERSION") {
    Some(v) => v,
    None => env!("CARGO_PKG_VERSION"),
};
const DEFAULT_PROTOCOL_VERSION: &str = "2025-06-18";

pub fn handle_line(line: &str) -> Option<String> {
    let reply = match serde_json::from_str::<Value>(line) {
        Ok(request) => handle(&request)?,
        Err(e) => error(Value::Null, -32700, &format!("Parse error: {e}")),
    };
    Some(reply.to_string())
}

pub fn handle(request: &Value) -> Option<Value> {
    let id = request.get("id")?.clone();
    let method = request.get("method").and_then(Value::as_str).unwrap_or_default();
    Some(match method {
        "initialize" => {
            let version = request
                .pointer("/params/protocolVersion")
                .and_then(Value::as_str)
                .unwrap_or(DEFAULT_PROTOCOL_VERSION);
            result(
                id,
                json!({
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": false}},
                    "serverInfo": {"name": SERVER_NAME, "version": VERSION},
                }),
            )
        }
        "ping" => result(id, json!({})),
        "tools/list" => result(id, json!({"tools": []})),
        "tools/call" => {
            let text = match line_sdk::open_account() {
                Ok(_) => "not implemented yet".to_string(),
                Err(e) => e.message,
            };
            result(id, json!({"content": [{"type": "text", "text": text}], "isError": true}))
        }
        _ => error(id, -32601, "Method not found"),
    })
}

fn result(id: Value, result: Value) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "result": result})
}

fn error(id: Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}
