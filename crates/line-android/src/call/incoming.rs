use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::Value;

use super::route::IncomingCall;

const RING_MS: i64 = 90_000;

pub static INCOMING_CALLS: LazyLock<IncomingCalls> = LazyLock::new(IncomingCalls::default);

#[derive(Default)]
pub struct IncomingCalls(Mutex<HashMap<String, IncomingCall>>);

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as i64)
}

impl IncomingCalls {
    fn calls(&self) -> std::sync::MutexGuard<'_, HashMap<String, IncomingCall>> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn offer(&self, call: IncomingCall) {
        let mut calls = self.calls();
        let now = now_ms();
        calls.retain(|_, c| now - c.created_at < RING_MS);
        calls.insert(call.call_id.clone(), call);
    }

    pub fn cancel(&self, op: &Value) -> Vec<IncomingCall> {
        let mid = op.get("param1").and_then(Value::as_str).unwrap_or_default();
        let mut calls = self.calls();
        let gone: Vec<String> = calls
            .values()
            .filter(|c| c.caller == mid || c.call_id == mid)
            .map(|c| c.call_id.clone())
            .collect();
        gone.iter().filter_map(|id| calls.remove(id)).collect()
    }

    pub fn take(&self, local_mid: &str, call_id: &str) -> Option<IncomingCall> {
        let mut calls = self.calls();
        let call = calls.remove(call_id)?;
        (call.local_mid == local_mid && now_ms() - call.created_at < RING_MS).then_some(call)
    }

    pub fn pending(&self, local_mid: &str) -> Vec<IncomingCall> {
        let now = now_ms();
        let mut out: Vec<IncomingCall> = self
            .calls()
            .values()
            .filter(|c| c.local_mid == local_mid && now - c.created_at < RING_MS)
            .cloned()
            .collect();
        out.sort_by_key(|c| c.created_at);
        out
    }
}
