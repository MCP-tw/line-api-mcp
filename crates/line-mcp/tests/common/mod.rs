#![allow(dead_code)]

use std::any::Any;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::thread;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_android::login::{LoginEvents, LoginResult};
use line_mcp::backend::{Account, Backend, Call, Error, Reply, Result};
use line_store::{Package, Store};
use serde_json::{json, Value};
use tempfile::TempDir;

static ENV: Mutex<()> = Mutex::new(());
static HOME: OnceLock<TempDir> = OnceLock::new();

pub fn isolate() -> MutexGuard<'static, ()> {
    let home = HOME.get_or_init(|| tempfile::tempdir().unwrap());
    std::env::set_var("HOME", home.path());
    std::env::set_var("LINE_CLIENT_DB", home.path().join("line.db"));
    ENV.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

pub fn temp_store() -> (TempDir, Store) {
    let dir = tempfile::tempdir().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    (dir, store)
}

pub struct Recorder {
    table: Option<Value>,
    pub calls: Mutex<Vec<Value>>,
    store: Store,
    _dir: TempDir,
}

impl Recorder {
    pub fn new(table: Option<Value>) -> Arc<Self> {
        let (dir, store) = temp_store();
        Arc::new(Self {
            table,
            calls: Mutex::default(),
            store,
            _dir: dir,
        })
    }

    pub fn calls(&self) -> Vec<Value> {
        self.calls.lock().unwrap().clone()
    }
}

pub struct FakeBackend(pub Arc<Recorder>);

struct FakeAccount(Arc<Recorder>);

impl Backend for FakeBackend {
    fn open(&self) -> Result<Arc<dyn Account>> {
        match &self.0.table {
            Some(_) => Ok(Arc::new(FakeAccount(self.0.clone()))),
            None => Err(Error::login("Not logged in: call line_login")),
        }
    }

    fn has_saved_login(&self) -> bool {
        false
    }

    fn login(&self, events: &mut dyn LoginEvents) -> Result<Option<LoginResult>> {
        let url = self
            .0
            .table
            .as_ref()
            .and_then(|t| t["_login_url"].as_str())
            .unwrap_or_default()
            .to_string();
        events.qr(&url);
        loop {
            thread::park();
        }
    }

    fn login_email(
        &self,
        email: &str,
        password: &str,
        events: &mut dyn LoginEvents,
    ) -> Result<Option<LoginResult>> {
        self.0.calls.lock().unwrap().push(
            json!({"method": "login_email", "args": {"email": email, "password_length": password.len()}}),
        );
        events.pin("114514");
        loop {
            thread::park();
        }
    }

    fn logout(&self, _account: Option<Arc<dyn Account>>, forget_certificate: bool) -> Value {
        self.0
            .calls
            .lock()
            .unwrap()
            .push(json!({"method": "logout", "args": {"forget_certificate": forget_certificate}}));
        self.0
            .table
            .as_ref()
            .map(|t| t["_logout"].clone())
            .unwrap_or_default()
    }

    fn store(&self) -> Store {
        self.0.store.clone()
    }
}

impl Account for FakeAccount {
    fn as_any(&self) -> &dyn Any {
        self
    }

    fn mid(&self) -> String {
        "u".to_string() + &"0".repeat(32)
    }

    fn store(&self) -> Store {
        self.0.store.clone()
    }

    fn call(&self, call: &Call) -> Result<Reply> {
        let recorded = serde_json::to_value(call).unwrap();
        let method = recorded["method"].as_str().unwrap().to_string();
        self.0.calls.lock().unwrap().push(recorded);
        let entry = &self.0.table.as_ref().unwrap()[&method];
        if let Some(message) = entry["raise"].as_str() {
            return Err(Error {
                message: message.into(),
                need_login: entry["need_login"].as_bool().unwrap_or(false),
            });
        }
        let mut value = entry["return"].clone();
        let data = value
            .as_object_mut()
            .unwrap()
            .remove("data_b64")
            .map(|d| STANDARD.decode(d.as_str().unwrap()).unwrap());
        Ok(Reply { value, data })
    }

    fn names(&self, _ids: &[String]) -> Result<HashMap<String, String>> {
        Ok(HashMap::new())
    }

    fn official_chats(&self, _ids: &[String]) -> Result<HashSet<String>> {
        Ok(HashSet::new())
    }

    fn format_message(&self, message: &Value, _names: &HashMap<String, String>) -> Value {
        message.clone()
    }

    fn owned_package(&self, package_id: &str) -> Result<Package> {
        Err(Error::new(format!("package {package_id} is not owned")))
    }

    fn session_replaced(&self) -> bool {
        false
    }

    fn ensure_events(&self) -> Result<()> {
        Ok(())
    }

    fn stop_events(&self) {}

    fn events_status(&self) -> Option<Value> {
        None
    }

    fn check_ready(&self) -> Result<()> {
        Ok(())
    }

    fn before_action(&self) {}
}

pub fn mask_urls(s: &str) -> String {
    const LEAD: &str = "http://127.0.0.1:";
    let mut out = String::new();
    let mut rest = s;
    while let Some(i) = rest.find(LEAD) {
        out.push_str(&rest[..i]);
        let tail = &rest[i + LEAD.len()..];
        let port = tail.bytes().take_while(u8::is_ascii_digit).count();
        let after = &tail[port..];
        let token = after.strip_prefix('/').map(|t| {
            t.bytes()
                .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-')
                .count()
        });
        match token {
            Some(n) if port > 0 && n > 0 && after[1 + n..].starts_with('/') => {
                out.push_str("<url>");
                rest = &after[n + 2..];
            }
            _ => {
                out.push_str(LEAD);
                rest = tail;
            }
        }
    }
    out.push_str(rest);
    out
}
