use line_mcp::server::handle;
use serde_json::json;

#[test]
fn initialize_echoes_protocol_version() {
    let reply = handle(&json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})).unwrap();
    assert_eq!(reply["result"]["protocolVersion"], "2025-03-26");
    assert_eq!(reply["result"]["serverInfo"]["name"], "line");
}

#[test]
fn notifications_get_no_reply() {
    assert!(handle(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"})).is_none());
}

#[test]
fn tools_are_not_implemented_yet() {
    let reply = handle(&json!({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "line_whoami"}})).unwrap();
    assert_eq!(reply["result"]["isError"], true);
    assert_eq!(reply["result"]["content"][0]["text"], "not implemented yet");
    let reply = handle(&json!({"jsonrpc": "2.0", "id": 3, "method": "nope"})).unwrap();
    assert_eq!(reply["error"]["code"], -32601);
}
