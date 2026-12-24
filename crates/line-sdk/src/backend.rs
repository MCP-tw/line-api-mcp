use std::collections::HashMap;
use std::io;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use line_android::config::AndroidConfig;
use line_android::e2ee::{GroupSharedKey, KeyServer, Negotiation, PublicKey};
use line_android::push::fcm::{Google, PushSignals, Receiver};
use line_android::push::{
    self, inflight::RESPOND_WAIT, Decision, Duplex, Link, Listener, Processor, SendEntry, Signals,
};
use line_android::session::{self, SavedState, Session};
use line_android::talk::{InflightSends, SendOutcome, Talk};
use line_android::transport::{self, Transport};
use line_core::thrift::ThriftValue;
use line_core::Result as LineResult;

pub type Connect = Arc<dyn Fn(&str, &[(&str, &str)]) -> io::Result<Box<dyn Duplex>> + Send + Sync>;

pub fn connect_with(transport: Arc<Transport>) -> Connect {
    Arc::new(move |url, headers| push::open_duplex(&transport, url, headers))
}

#[derive(Clone)]
pub struct Backend {
    talk: Arc<Talk>,
    connect: Connect,
    pub google: Option<Google>,
}

impl Backend {
    pub fn new(talk: Arc<Talk>, connect: Connect) -> Self {
        Self {
            talk,
            connect,
            google: None,
        }
    }

    fn session(&self) -> &Session {
        self.talk.session()
    }
}

fn to_transport(e: session::Error) -> transport::Error {
    match e {
        session::Error::Call(t) => t,
        session::Error::RefreshBusy(n) => n.into(),
        other => io::Error::other(other.to_string()).into(),
    }
}

impl KeyServer for Backend {
    fn negotiate_e2ee_public_key(&self, mid: &str) -> LineResult<Negotiation> {
        self.session().negotiate_e2ee_public_key(mid)
    }

    fn get_e2ee_public_key(
        &self,
        mid: &str,
        key_version: i32,
        key_id: i32,
    ) -> LineResult<PublicKey> {
        self.session().get_e2ee_public_key(mid, key_version, key_id)
    }

    fn get_last_e2ee_public_keys(&self, chat_mid: &str) -> LineResult<Vec<(String, PublicKey)>> {
        self.session().get_last_e2ee_public_keys(chat_mid)
    }

    fn get_last_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
    ) -> LineResult<Option<GroupSharedKey>> {
        self.session()
            .get_last_e2ee_group_shared_key(key_version, chat_mid)
    }

    fn get_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        group_key_id: i32,
    ) -> LineResult<GroupSharedKey> {
        self.session()
            .get_e2ee_group_shared_key(key_version, chat_mid, group_key_id)
    }

    fn register_e2ee_group_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        members: &[String],
        key_ids: &[i32],
        wrapped: &[Vec<u8>],
    ) -> LineResult<GroupSharedKey> {
        self.session()
            .register_e2ee_group_key(key_version, chat_mid, members, key_ids, wrapped)
    }
}

impl push::Talk for Backend {
    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
    ) -> transport::Result<Option<ThriftValue>> {
        self.session()
            .call_path(path, method, params)
            .map_err(to_transport)
    }

    fn handle_e2ee_error(&self, code: i64, to: &str) -> Option<bool> {
        self.talk.resend_after_e2ee_error(code, to)
    }
}

impl Link for Backend {
    fn config(&self) -> &AndroidConfig {
        self.session().rpc().config()
    }

    fn access_token(&self) -> String {
        self.session().access_token()
    }

    fn forced_refresh(&self) -> session::Result<()> {
        self.session().forced_refresh()
    }

    fn connect(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Box<dyn Duplex>> {
        (self.connect)(url, headers)
    }
}

impl push::Client for Backend {
    fn listen(&self, signals: Signals) -> push::Result<()> {
        let session = self.session();
        let account = push::Account::new(
            session.store().clone(),
            session.mid(),
            Arc::new(self.clone()),
        );
        let processor = Processor::new(account, self.talk.shared_e2ee());
        Listener::new(processor)
            .with_signals(signals)
            .listen(&mut |_| {})
    }

    fn uses_fcm(&self) -> bool {
        self.google.is_some()
    }

    fn receive_pushes(&self, signals: PushSignals) -> push::Result<()> {
        let Some(google) = &self.google else {
            return Ok(());
        };
        let session = self.session();
        Receiver {
            google,
            store: session.store(),
            config: session.rpc().config(),
            login: &session.login_id(),
            upload: &|token| session.update_notification_token(token),
            now_ms: &|| (session.now() * 1000.0) as i64,
        }
        .run(&signals)
    }

    fn adopt_saved_token(&self) -> session::Result<bool> {
        self.session().adopt_saved_token()
    }

    fn saved_state(&self) -> session::Result<SavedState> {
        self.session().saved_state()
    }
}

#[derive(Default)]
pub struct Inflight {
    next: AtomicU64,
    entries: Mutex<HashMap<u64, Arc<SendEntry>>>,
}

impl Inflight {
    fn take(&self, entry: u64) -> Option<Arc<SendEntry>> {
        self.entries
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&entry)
    }
}

impl InflightSends for Inflight {
    fn register(&self, mid: &str, seq: i64, to: &str) -> u64 {
        let id = self.next.fetch_add(1, Ordering::Relaxed);
        let entry = push::INFLIGHT_SENDS.register(mid, seq, to);
        self.entries
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(id, entry);
        id
    }

    fn drop_entry(&self, mid: &str, seq: i64, entry: u64) {
        if let Some(e) = self.take(entry) {
            push::INFLIGHT_SENDS.drop_entry(mid, seq, &e);
        }
    }

    fn respond(&self, mid: &str, seq: i64, entry: u64) -> Option<SendOutcome> {
        let e = self.take(entry)?;
        push::INFLIGHT_SENDS
            .respond(mid, seq, &e, RESPOND_WAIT)
            .map(|d| match d {
                Decision::Resend { force, code } => SendOutcome::Resend {
                    force,
                    code: Some(code),
                },
                Decision::Failed { code } => SendOutcome::Failed { code: Some(code) },
            })
    }
}
