use std::time::Duration;

use line_store::{Store, Tokens};
use serde::Serialize;

use super::{Result, NO_MID};
use crate::config::AUTH_PATH;
use crate::session::Rpc;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct LogoutResult {
    pub logged_out_on_server: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub server_note: Option<String>,
    pub removed: Vec<&'static str>,
    pub certificate_kept: bool,
}

pub fn logout(
    rpc: &impl Rpc,
    store: &Store,
    current: Option<&Tokens>,
    forget_certificate: bool,
) -> Result<LogoutResult> {
    let saved = match current {
        Some(t) => Some(t.clone()),
        None => store.tokens()?,
    }
    .unwrap_or_default();
    let mid = saved.mid.filter(|m| !m.is_empty());
    let token = saved.auth_token.filter(|t| !t.is_empty());
    let mut result = LogoutResult {
        logged_out_on_server: false,
        server_note: None,
        removed: Vec::new(),
        certificate_kept: false,
    };

    let client_mid = match (&token, &mid) {
        (Some(token), Some(mid)) => {
            let headers = [("x-line-access", token.as_str())];
            match rpc.call(
                AUTH_PATH,
                "logoutV2",
                &[],
                &headers,
                Some(Duration::from_secs(30)),
            ) {
                Ok(_) => result.logged_out_on_server = true,
                Err(e) => {
                    result.server_note =
                        Some(format!("logoutV2: {e} (token probably already invalid)"))
                }
            }
            Some(mid.as_str())
        }
        (Some(_), None) => {
            result.server_note = Some(NO_MID.into());
            None
        }
        _ => None,
    };

    if store.clear_tokens()? {
        result.removed.push("token");
    }
    if let Some(mid) = client_mid {
        if store.e2ee_keys(mid).forget()? {
            result.removed.push("e2ee_keys");
        }
    }
    if store.device().set_push_registration(None)? {
        result.removed.push("push_registration");
    }
    if forget_certificate && store.device().set_certificate(None)? {
        result.removed.push("login_certificate");
    }
    result.certificate_kept = store.device().certificate()?.is_some();
    if let Some(mid) = &mid {
        if store.local(mid).forget()? {
            result.removed.push("local_state");
        }
        if store.messages(mid).forget()? {
            result.removed.push("local_db");
        }
    }
    Ok(result)
}
