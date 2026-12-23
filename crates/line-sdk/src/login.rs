use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use line_android::config::{random_model, AndroidConfig, AndroidTabletDevice, DEFAULT_MODEL};
use line_android::login::{self, EmailLogin, LoginEvents, LoginResult, LogoutResult, QrLogin};
use line_android::session::Session;
use line_android::transport::Transport;
use line_store::{Store, Tokens};
use serde_json::{json, Value};

use crate::{Account, Result};

pub fn transport(store: &Store) -> Result<Arc<Transport>> {
    transport_as(store, DEFAULT_MODEL)
}

fn login_transport(store: &Store) -> Result<Arc<Transport>> {
    transport_as(store, random_model())
}

fn transport_as(store: &Store, fallback: &str) -> Result<Arc<Transport>> {
    let saved = store.device().model()?;
    let config = AndroidConfig::from_env(saved.as_deref().unwrap_or(fallback));
    Ok(Arc::new(Transport::new(AndroidTabletDevice::new(config))))
}

pub fn has_saved_login(store: &Store) -> Result<bool> {
    Ok(login::has_saved_login(store)?)
}

pub fn login(store: &Store, events: &mut impl LoginEvents) -> Result<LoginResult> {
    login_with(store, login_transport(store)?, events)
}

pub fn login_with(
    store: &Store,
    transport: Arc<Transport>,
    events: &mut impl LoginEvents,
) -> Result<LoginResult> {
    let post_login = post_login(store, transport.clone());
    Ok(QrLogin::new(&*transport, store).run(events, post_login)?)
}

pub fn login_email(
    store: &Store,
    email: &str,
    password: &str,
    events: &mut impl LoginEvents,
) -> Result<LoginResult> {
    login_email_with(store, login_transport(store)?, email, password, events)
}

pub fn login_email_with(
    store: &Store,
    transport: Arc<Transport>,
    email: &str,
    password: &str,
    events: &mut impl LoginEvents,
) -> Result<LoginResult> {
    let post_login = post_login(store, transport.clone());
    Ok(EmailLogin::new(&*transport, store).run(email, password, events, post_login)?)
}

fn post_login(store: &Store, rpc: Arc<Transport>) -> impl FnOnce(&LoginResult) -> Value + '_ {
    move |res: &LoginResult| -> Value {
        let tokens = Tokens {
            mid: Some(res.mid.clone()),
            auth_token: Some(res.access_token.clone()),
            refresh_token: res.refresh_token.clone(),
            token_v3: res.token_v3.clone(),
            saved_at: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .ok()
                .map(|d| d.as_secs() as i64),
            ..Tokens::default()
        };
        let session = store
            .device()
            .register_model(&rpc.device.config.model)
            .map_err(Into::into)
            .and_then(|()| Session::new(store.clone(), rpc, tokens));
        match session {
            Ok(session) => match session.post_login_sync() {
                Ok(summary) => summary.to_json(),
                Err(e) => {
                    json!({"result": "Failure", "steps": [], "failed_at": "post_login", "error": e.to_string()})
                }
            },
            Err(e) => {
                json!({"result": "Failure", "steps": [], "failed_at": "post_login", "error": e.to_string()})
            }
        }
    }
}

pub fn logout(
    store: &Store,
    account: Option<&Account>,
    forget_certificate: bool,
) -> Result<LogoutResult> {
    let current = account.map(|a| Tokens {
        mid: Some(a.mid().to_string()),
        auth_token: Some(a.session().access_token()),
        ..Tokens::default()
    });
    if let Some(a) = account {
        a.stop_events();
    }
    Ok(login::logout(
        &*transport(store)?,
        store,
        current.as_ref(),
        forget_certificate,
    )?)
}
