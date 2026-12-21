use std::sync::Arc;

use serde_json::{json, Map, Value};

use crate::server::{Client, Output, Server, INSTRUCTIONS};
use crate::tools;

pub type Headers<'a> = &'a dyn Fn(&str) -> Option<String>;

pub const MODERN_VERSION: &str = "2026-07-28";
pub const HANDSHAKE_VERSIONS: [&str; 4] = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"];
pub const LATEST_HANDSHAKE: &str = "2025-11-25";
pub const VERSION_KEY: &str = "io.modelcontextprotocol/protocolVersion";
pub const CAPABILITIES_KEY: &str = "io.modelcontextprotocol/clientCapabilities";
pub const CLIENT_INFO_KEY: &str = "io.modelcontextprotocol/clientInfo";
const SERVER_INFO_KEY: &str = "io.modelcontextprotocol/serverInfo";

pub const PARSE_ERROR: i64 = -32700;
pub const INVALID_REQUEST: i64 = -32600;
pub const METHOD_NOT_FOUND: i64 = -32601;
pub const INVALID_PARAMS: i64 = -32602;
pub const INTERNAL_ERROR: i64 = -32603;
pub const HEADER_MISMATCH: i64 = -32020;
pub const UNSUPPORTED_VERSION: i64 = -32022;

const LEGACY_SERVED: [&str; 9] = [
    "ping",
    "initialize",
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
];
const MODERN_SERVED: [&str; 8] = [
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
    "server/discover",
];
const LOG_LEVELS: [&str; 8] = [
    "debug",
    "info",
    "notice",
    "warning",
    "error",
    "critical",
    "alert",
    "emergency",
];
const LEGACY_ENVELOPE: &str =
    "this connection serves the handshake protocol era; requests carrying the 2026-07-28 envelope are not accepted on it";
const MODERN_INITIALIZE: &str =
    "connection is serving the 2026-07-28 protocol; the initialize handshake is not accepted";

#[derive(Debug, Clone, PartialEq)]
pub struct RpcError {
    pub code: i64,
    pub message: String,
    pub data: Option<Value>,
}

impl RpcError {
    pub fn new(code: i64, message: impl Into<String>, data: Option<Value>) -> Self {
        Self {
            code,
            message: message.into(),
            data,
        }
    }

    fn invalid_params() -> Self {
        Self::new(
            INVALID_PARAMS,
            "Invalid request parameters",
            Some(json!("")),
        )
    }

    fn not_found(method: &str) -> Self {
        Self::new(METHOD_NOT_FOUND, "Method not found", Some(json!(method)))
    }

    fn unsupported(message: &str, requested: Value) -> Self {
        Self::new(
            UNSUPPORTED_VERSION,
            message,
            Some(json!({"supported": [MODERN_VERSION], "requested": requested})),
        )
    }

    pub fn to_value(&self) -> Value {
        let mut e = Map::new();
        e.insert("code".into(), self.code.into());
        e.insert("message".into(), self.message.clone().into());
        if let Some(data) = &self.data {
            e.insert("data".into(), data.clone());
        }
        Value::Object(e)
    }

    pub fn http_status(&self) -> u16 {
        match self.code {
            PARSE_ERROR | INVALID_REQUEST | INVALID_PARAMS | HEADER_MISMATCH
            | UNSUPPORTED_VERSION => 400,
            METHOD_NOT_FOUND => 404,
            _ => 200,
        }
    }
}

pub fn response(id: &Value, outcome: &Result<Value, RpcError>) -> String {
    let body = match outcome {
        Ok(result) => json!({"jsonrpc": "2.0", "id": id, "result": result}),
        Err(e) => json!({"jsonrpc": "2.0", "id": id, "error": e.to_value()}),
    };
    serde_json::to_string(&body).expect("json")
}

pub fn notification(method: &str, params: Value) -> String {
    serde_json::to_string(&json!({"jsonrpc": "2.0", "method": method, "params": params}))
        .expect("json")
}

pub enum Message {
    Request {
        id: Value,
        method: String,
        params: Option<Map<String, Value>>,
    },
    Notification,
}

pub fn parse(value: &Value) -> Option<Message> {
    let obj = value.as_object()?;
    if obj.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
        return None;
    }
    let method = obj.get("method").and_then(Value::as_str)?;
    let params = match obj.get("params") {
        None | Some(Value::Null) => None,
        Some(Value::Object(p)) => Some(p.clone()),
        Some(_) => return None,
    };
    match obj.get("id") {
        None => Some(Message::Notification),
        Some(id @ Value::String(_)) => Some(Message::Request {
            id: id.clone(),
            method: method.into(),
            params,
        }),
        Some(id @ Value::Number(n)) if n.is_i64() || n.is_u64() => Some(Message::Request {
            id: id.clone(),
            method: method.into(),
            params,
        }),
        Some(_) => None,
    }
}

fn meta_version(params: &Option<Map<String, Value>>) -> bool {
    params
        .as_ref()
        .and_then(|p| p.get("_meta"))
        .and_then(Value::as_object)
        .is_some_and(|m| m.contains_key(VERSION_KEY))
}

fn is_str(v: Option<&Value>) -> bool {
    matches!(v, Some(Value::String(_)))
}

fn optional_str(v: Option<&Value>) -> bool {
    matches!(v, None | Some(Value::Null | Value::String(_)))
}

fn optional_object(v: Option<&Value>) -> bool {
    matches!(v, None | Some(Value::Null | Value::Object(_)))
}

fn params_valid(method: &str, p: &Map<String, Value>) -> bool {
    match method {
        "initialize" => {
            let info = p.get("clientInfo").and_then(Value::as_object);
            is_str(p.get("protocolVersion"))
                && matches!(p.get("capabilities"), Some(Value::Object(_)))
                && info.is_some_and(|i| is_str(i.get("name")) && is_str(i.get("version")))
        }
        "tools/list" | "resources/list" | "resources/templates/list" | "prompts/list" => {
            optional_str(p.get("cursor"))
        }
        "tools/call" => is_str(p.get("name")) && optional_object(p.get("arguments")),
        "resources/read" | "resources/subscribe" | "resources/unsubscribe" => is_str(p.get("uri")),
        "prompts/get" => {
            is_str(p.get("name"))
                && match p.get("arguments") {
                    None | Some(Value::Null) => true,
                    Some(Value::Object(a)) => a.values().all(Value::is_string),
                    _ => false,
                }
        }
        "completion/complete" => {
            let reference = p.get("ref").and_then(Value::as_object);
            let argument = p.get("argument").and_then(Value::as_object);
            let ref_ok = reference.is_some_and(|r| match r.get("type").and_then(Value::as_str) {
                Some("ref/prompt") => is_str(r.get("name")),
                Some("ref/resource") => is_str(r.get("uri")),
                _ => false,
            });
            ref_ok && argument.is_some_and(|a| is_str(a.get("name")) && is_str(a.get("value")))
        }
        "logging/setLevel" => p
            .get("level")
            .and_then(Value::as_str)
            .is_some_and(|l| LOG_LEVELS.contains(&l)),
        _ => true,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Era {
    Undecided,
    Legacy,
    Modern,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Dual,
    Channel,
    Session,
}

pub type Job = Box<dyn FnOnce() -> String + Send>;

pub enum Step {
    Reply(String),
    Call(Job),
}

pub struct Connection {
    server: Arc<Server>,
    kind: Kind,
    era: Era,
    initialized: bool,
    client: Client,
}

impl Connection {
    pub fn new(server: Arc<Server>, kind: Kind) -> Self {
        let era = if kind == Kind::Dual {
            Era::Undecided
        } else {
            Era::Legacy
        };
        Self {
            server,
            kind,
            era,
            initialized: false,
            client: Client::default(),
        }
    }

    pub fn modern(server: Arc<Server>) -> Self {
        Self {
            server,
            kind: Kind::Dual,
            era: Era::Modern,
            initialized: false,
            client: Client::default(),
        }
    }

    pub fn set_session(&mut self, session_id: Option<String>) {
        self.client.session_id = session_id;
    }

    pub fn handle_line(&mut self, line: &str) -> Option<Step> {
        let value: Value = serde_json::from_str(line).ok()?;
        self.handle(&value)
    }

    pub fn handle(&mut self, value: &Value) -> Option<Step> {
        let Message::Request { id, method, params } = parse(value)? else {
            return None;
        };
        if self.era == Era::Undecided {
            self.era = if method != "initialize" && meta_version(&params) {
                Era::Modern
            } else {
                Era::Legacy
            };
        }
        let outcome = match self.era {
            Era::Modern => self.modern_request(&method, params),
            _ => self.legacy_request(&method, params),
        };
        Some(match outcome {
            Dispatch::Done(result) => Step::Reply(response(&id, &result)),
            Dispatch::Call(work) => Step::Call(Box::new(move || response(&id, &work()))),
        })
    }

    fn legacy_request(&mut self, method: &str, params: Option<Map<String, Value>>) -> Dispatch {
        if self.kind == Kind::Dual && method != "initialize" && meta_version(&params) {
            return Dispatch::Done(Err(RpcError::new(INVALID_REQUEST, LEGACY_ENVELOPE, None)));
        }
        let p = params.unwrap_or_default();
        if !params_valid(method, &p) {
            return Dispatch::Done(Err(RpcError::invalid_params()));
        }
        if !LEGACY_SERVED.contains(&method) {
            return Dispatch::Done(Err(RpcError::not_found(method)));
        }
        if method == "ping" {
            return Dispatch::Done(Ok(json!({})));
        }
        if method == "initialize" {
            self.initialized = true;
            self.client.name = p["clientInfo"]["name"].as_str().map(str::to_string);
            return Dispatch::Done(Ok(
                self.initialize_result(p["protocolVersion"].as_str().unwrap_or_default())
            ));
        }
        if !self.initialized {
            return Dispatch::Done(Err(RpcError::invalid_params()));
        }
        self.serve(method, p, false)
    }

    fn modern_request(&mut self, method: &str, params: Option<Map<String, Value>>) -> Dispatch {
        if method == "initialize" {
            let requested = params
                .as_ref()
                .and_then(|p| p.get("protocolVersion"))
                .cloned()
                .unwrap_or(Value::Null);
            return Dispatch::Done(Err(RpcError::unsupported(MODERN_INITIALIZE, requested)));
        }
        let p = params.unwrap_or_default();
        if let Err(e) = envelope(&p, None, method) {
            return Dispatch::Done(Err(e));
        }
        self.client.name = p["_meta"][CLIENT_INFO_KEY]["name"]
            .as_str()
            .map(str::to_string);
        if !MODERN_SERVED.contains(&method) {
            return Dispatch::Done(Err(RpcError::not_found(method)));
        }
        if !params_valid(method, &p) {
            return Dispatch::Done(Err(RpcError::invalid_params()));
        }
        self.serve(method, p, true)
    }

    fn initialize_result(&self, requested: &str) -> Value {
        let version = if HANDSHAKE_VERSIONS.contains(&requested) {
            requested
        } else {
            LATEST_HANDSHAKE
        };
        let mut capabilities = Map::new();
        if self.kind == Kind::Channel {
            capabilities.insert("experimental".into(), json!({"claude/channel": {}}));
        }
        capabilities.insert("prompts".into(), json!({"listChanged": false}));
        capabilities.insert(
            "resources".into(),
            json!({"listChanged": false, "subscribe": false}),
        );
        capabilities.insert("tools".into(), json!({"listChanged": false}));
        json!({
            "capabilities": capabilities,
            "instructions": INSTRUCTIONS,
            "protocolVersion": version,
            "serverInfo": self.server_info(),
        })
    }

    fn server_info(&self) -> Value {
        json!({"name": self.server.name(), "version": ""})
    }

    fn serve(&self, method: &str, p: Map<String, Value>, modern: bool) -> Dispatch {
        let meta = single(SERVER_INFO_KEY, self.server_info());
        let listing = |key: &str, items: Value| {
            if modern {
                let mut out = Map::new();
                out.insert("cacheScope".into(), "private".into());
                let mut entries = vec![
                    (key.to_string(), items),
                    ("resultType".into(), json!("complete")),
                ];
                entries.sort_by(|a, b| a.0.cmp(&b.0));
                out.extend(entries);
                out.insert("ttlMs".into(), 0.into());
                out.insert("_meta".into(), meta.clone());
                Value::Object(out)
            } else {
                single(key, items)
            }
        };
        match method {
            "tools/list" => {
                let list: Vec<Value> = tools::list()
                    .iter()
                    .map(|t| if modern { tools::modern(t) } else { t.clone() })
                    .collect();
                Dispatch::Done(Ok(listing("tools", Value::Array(list))))
            }
            "resources/list" => Dispatch::Done(Ok(listing("resources", json!([])))),
            "resources/templates/list" => {
                Dispatch::Done(Ok(listing("resourceTemplates", json!([]))))
            }
            "prompts/list" => Dispatch::Done(Ok(listing("prompts", json!([])))),
            "resources/read" => {
                let uri = p["uri"].as_str().unwrap_or_default().to_string();
                let message = format!("Unknown resource: {uri}");
                Dispatch::Done(Err(RpcError::new(
                    INVALID_PARAMS,
                    message,
                    Some(json!({"uri": uri})),
                )))
            }
            "prompts/get" if modern => Dispatch::Done(Err(RpcError::new(
                INTERNAL_ERROR,
                "Internal server error",
                None,
            ))),
            "prompts/get" => {
                let message = format!("Unknown prompt: {}", p["name"].as_str().unwrap_or_default());
                Dispatch::Done(Err(RpcError::new(0, message, None)))
            }
            "server/discover" => Dispatch::Done(Ok(json!({
                "cacheScope": "private",
                "capabilities": {
                    "prompts": {"listChanged": true},
                    "resources": {"listChanged": true, "subscribe": true},
                    "tools": {"listChanged": true},
                },
                "instructions": INSTRUCTIONS,
                "resultType": "complete",
                "supportedVersions": [MODERN_VERSION],
                "ttlMs": 0,
                "_meta": meta,
            }))),
            _ => {
                let server = self.server.clone();
                let client = self.client.clone();
                Dispatch::Call(Box::new(move || {
                    let name = p["name"].as_str().unwrap_or_default();
                    let arguments = p
                        .get("arguments")
                        .and_then(Value::as_object)
                        .cloned()
                        .unwrap_or_default();
                    let (content, is_error) = match server.call_tool(name, &arguments, &client) {
                        Output::Json(v) => (
                            vec![text(serde_json::to_string_pretty(&v).expect("json"))],
                            false,
                        ),
                        Output::Blocks(blocks) => (blocks, false),
                        Output::Failed(message) => (vec![text(message)], true),
                    };
                    let mut out = json!({"content": content, "isError": is_error});
                    if modern {
                        out["resultType"] = json!("complete");
                        out["_meta"] = meta;
                    }
                    Ok(out)
                }))
            }
        }
    }
}

fn single(key: &str, value: Value) -> Value {
    let mut m = Map::new();
    m.insert(key.into(), value);
    Value::Object(m)
}

fn text(t: String) -> Value {
    json!({"text": t, "type": "text"})
}

enum Dispatch {
    Done(Result<Value, RpcError>),
    Call(Box<dyn FnOnce() -> Result<Value, RpcError> + Send>),
}

pub fn envelope(
    p: &Map<String, Value>,
    headers: Option<Headers>,
    method: &str,
) -> Result<(), RpcError> {
    let Some(meta) = p.get("_meta").and_then(Value::as_object) else {
        return Err(RpcError::new(
            INVALID_PARAMS,
            format!("params._meta must be an object carrying the required '{VERSION_KEY}' and '{CAPABILITIES_KEY}' envelope keys"),
            None,
        ));
    };
    let missing: Vec<&str> = [VERSION_KEY, CAPABILITIES_KEY]
        .into_iter()
        .filter(|k| !meta.contains_key(*k))
        .collect();
    if !missing.is_empty() {
        let message = format!(
            "params._meta is missing the required envelope key(s): {}",
            missing.join(", ")
        );
        return Err(RpcError::new(INVALID_PARAMS, message, None));
    }
    let version = &meta[VERSION_KEY];
    if let Some(header) = headers {
        if header("mcp-protocol-version").map(Value::from).as_ref() != Some(version) {
            let message = "mcp-protocol-version header does not match the request envelope's protocol version";
            return Err(RpcError::new(HEADER_MISMATCH, message, None));
        }
        if header("mcp-method").as_deref() != Some(method) {
            let message = "mcp-method header does not match the request body's method";
            return Err(RpcError::new(HEADER_MISMATCH, message, None));
        }
        let name_key = match method {
            "tools/call" | "prompts/get" => Some("name"),
            "resources/read" => Some("uri"),
            _ => None,
        };
        if let Some(key) = name_key {
            if let Some(body) = p.get(key).filter(|v| !v.is_null()) {
                if header("mcp-name").map(Value::from).as_ref() != Some(body) {
                    let message = format!(
                        "mcp-name header does not match the request body's '{key}' parameter"
                    );
                    return Err(RpcError::new(HEADER_MISMATCH, message, None));
                }
            }
        }
    }
    match version {
        Value::String(v) if v == MODERN_VERSION => Ok(()),
        Value::String(_) => Err(RpcError::unsupported(
            "Unsupported protocol version",
            version.clone(),
        )),
        _ => Err(RpcError::new(
            INVALID_PARAMS,
            "the protocol-version envelope value must be a string",
            None,
        )),
    }
}

impl Connection {
    pub fn handle_http_modern(
        &mut self,
        value: &Value,
        header: Headers,
    ) -> Option<(Value, Result<Value, RpcError>)> {
        let Message::Request { id, method, params } = parse(value)? else {
            return None;
        };
        let p = params.clone().unwrap_or_default();
        if let Err(e) = envelope(&p, Some(header), &method) {
            return Some((id, Err(e)));
        }
        let outcome = match self.modern_request(&method, params) {
            Dispatch::Done(r) => r,
            Dispatch::Call(work) => work(),
        };
        Some((id, outcome))
    }
}
