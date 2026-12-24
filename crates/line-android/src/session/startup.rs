use std::collections::BTreeSet;
use std::sync::Mutex;

use line_core::thrift::ThriftValue;
use md5::{Digest, Md5};
use serde_json::{json, Map, Value};

use super::{lock, Result, Session, SYNC_REASON_INITIALIZATION};
use crate::structs::convert_struct;

const NOTIFICATION_TYPE_FCM: i32 = 21;

static STARTED: Mutex<BTreeSet<String>> = Mutex::new(BTreeSet::new());

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PostLogin {
    pub steps: Vec<(String, String)>,
    pub failure: Option<(String, String)>,
}

impl PostLogin {
    pub fn success(&self) -> bool {
        self.failure.is_none()
    }

    pub fn to_json(&self) -> Value {
        let mut out = Map::new();
        out.insert(
            "result".into(),
            json!(if self.success() { "Success" } else { "Failure" }),
        );
        out.insert("steps".into(), json!(self.steps));
        if let Some((step, error)) = &self.failure {
            out.insert("failed_at".into(), json!(step));
            out.insert("error".into(), json!(error));
        }
        Value::Object(out)
    }

    fn step(&mut self, name: &str, status: impl Into<String>) {
        self.steps.push((name.to_string(), status.into()));
    }

    fn fail(mut self, name: &str, error: impl ToString) -> Self {
        self.step(name, "failed");
        self.failure = Some((name.to_string(), error.to_string()));
        self
    }
}

#[doc(hidden)]
pub fn reset_startup(mid: &str) {
    lock(&STARTED).remove(mid);
}

impl Session {
    pub fn get_profile(&self, sync_reason: i32) -> Result<Map<String, Value>> {
        let res = self.call("getProfile", &[(1, ThriftValue::I32(sync_reason))])?;
        Ok(match res.map(|v| convert_struct(&v, "Profile")) {
            Some(Value::Object(m)) => m,
            _ => Map::new(),
        })
    }

    pub fn notify_registration_complete(&self) -> Result<bool> {
        let sent = self
            .store
            .device()
            .android_id()
            .map_err(Into::into)
            .and_then(|id| {
                let udid_hash = hex::encode(Md5::digest(id.as_bytes()));
                let app = self.rpc.config().app_name();
                self.call(
                    "notifyRegistrationComplete",
                    &[
                        (2, ThriftValue::String(udid_hash)),
                        (3, ThriftValue::String(app)),
                    ],
                )
            });
        let ok = match sent {
            Ok(_) => true,
            Err(e) if e.is_request_failure() || matches!(e, super::Error::Store(_)) => false,
            Err(e) => return Err(e),
        };
        self.store
            .device()
            .set_retry_notify_registration_complete(!ok)?;
        Ok(ok)
    }

    pub fn update_notification_token(&self, fcm_token: &str) -> Result<()> {
        self.call(
            "updateNotificationToken",
            &[
                (2, ThriftValue::String(fcm_token.to_string())),
                (3, ThriftValue::I32(NOTIFICATION_TYPE_FCM)),
            ],
        )?;
        Ok(())
    }

    pub fn startup(&self) -> Result<Option<bool>> {
        if !lock(&STARTED).insert(self.mid.clone()) {
            return Ok(None);
        }
        if !self.store.device().retry_notify_registration_complete()? {
            return Ok(None);
        }
        self.notify_registration_complete().map(Some)
    }

    pub fn post_login_sync(&self) -> Result<PostLogin> {
        let mut out = PostLogin::default();
        match self.get_profile(SYNC_REASON_INITIALIZATION) {
            Ok(profile) => {
                *lock(&self.profile_region_code) = profile
                    .get("regionCode")
                    .and_then(Value::as_str)
                    .map(String::from);
                if profile
                    .get("mid")
                    .and_then(Value::as_str)
                    .is_some_and(|m| !m.is_empty())
                {
                    self.store.local(&self.mid).save_profile(&profile)?;
                }
                out.step("getProfile", "ok");
            }
            Err(e) if e.is_request_failure() => {
                out.step("getProfile", format!("failed, ignored: {e}"))
            }
            Err(e) => return Err(e),
        }
        match self.bulk_get_settings() {
            Ok(_) => out.step("bulkGetSetting", "ok"),
            Err(e) if e.is_request_failure() => return Ok(out.fail("bulkGetSetting", e)),
            Err(e) => return Err(e),
        }
        if self.config().loaded {
            out.step(
                "getConfigurations",
                "skipped: a configuration is already loaded",
            );
        } else {
            match self.get_configurations(SYNC_REASON_INITIALIZATION) {
                Ok(_) => out.step("getConfigurations", "ok"),
                Err(e) if e.is_request_failure() => return Ok(out.fail("getConfigurations", e)),
                Err(e) => return Err(e),
            }
        }
        match self.get_settings(SYNC_REASON_INITIALIZATION) {
            Ok(_) => out.step("getSettings", "ok"),
            Err(e) if e.is_request_failure() => return Ok(out.fail("getSettings", e)),
            Err(e) => return Err(e),
        }
        lock(&STARTED).insert(self.mid.clone());
        let ok = self.notify_registration_complete()?;
        out.step(
            "notifyRegistrationComplete",
            if ok {
                "ok"
            } else {
                "failed (retried at the next start)"
            },
        );
        Ok(out)
    }
}
