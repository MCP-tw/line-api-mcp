mod args;

use std::sync::LazyLock;

use serde_json::{Map, Value};

pub use args::validate;

static CATALOG: LazyLock<Vec<Value>> =
    LazyLock::new(|| serde_json::from_str(include_str!("tools.json")).expect("tools.json"));

pub fn list() -> &'static [Value] {
    &CATALOG
}

pub fn find(name: &str) -> Option<&'static Value> {
    CATALOG.iter().find(|t| t["name"] == name)
}

pub fn modern(tool: &Value) -> Value {
    let mut out = tool.clone();
    if let Some(schema) = tool["inputSchema"].as_object() {
        let mut reordered = Map::new();
        if let Some(t) = schema.get("type") {
            reordered.insert("type".into(), t.clone());
        }
        for (k, v) in schema {
            if k != "type" {
                reordered.insert(k.clone(), v.clone());
            }
        }
        out["inputSchema"] = Value::Object(reordered);
    }
    out
}
