use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use line_core::thrift::{CompactType, ThriftValue};
use serde_json::{json, Map, Value};

use super::ops::{param, param_int, param_raw, Job, Runner, Sleep};
use super::raw::{field, json_int, json_truthy, mid_structs, py_int, text, to_json, truthy};
use super::{
    Account, Error, Event, Processor, Result, Talk, SYNC_REASON_OPERATION, SYNC_REASON_UNKNOWN,
};

pub const CONTACT_RETRY_KEY: &str = "function.client_internal.contact_sync_retry_count";
const CONTACT_RETRY_DEFAULT: i64 = 10;
const CONTACT_RETRY_DELAY: Duration = Duration::from_secs(30);
const CONTACT_RETRY_BACKOFF_S: u64 = 60;
const WORK_MAX_BACKOFF_S: u64 = 5 * 3600;
const E2EE_ENABLE_ATTR: i64 = 33;
const BUDDY_STATUS: i64 = 128;
const MY_MID_UNSUPPORTED: &str = "My MID isn't supported";

pub struct ContactRetry<T> {
    account: Account<T>,
    generation: Arc<Mutex<HashMap<String, u64>>>,
    sleep: Sleep,
    spawn: Runner,
}

impl<T> Clone for ContactRetry<T> {
    fn clone(&self) -> Self {
        Self {
            account: self.account.clone(),
            generation: self.generation.clone(),
            sleep: self.sleep.clone(),
            spawn: self.spawn.clone(),
        }
    }
}

impl<T: Talk> ContactRetry<T> {
    pub fn new(account: Account<T>) -> Self {
        Self {
            account,
            generation: Arc::default(),
            sleep: Arc::new(thread::sleep),
            spawn: Arc::new(|job: Job| {
                thread::spawn(job);
            }),
        }
    }

    pub fn with_sleep(mut self, sleep: impl Fn(Duration) + Send + Sync + 'static) -> Self {
        self.sleep = Arc::new(sleep);
        self
    }

    pub fn with_spawn(mut self, spawn: impl Fn(Job) + Send + Sync + 'static) -> Self {
        self.spawn = Arc::new(spawn);
        self
    }

    pub fn enqueue(&self, mid: &str) {
        let generation = {
            let mut gens = self.generation.lock().unwrap();
            let g = gens.entry(mid.to_string()).or_default();
            *g += 1;
            *g
        };
        let this = self.clone();
        let mid = mid.to_string();
        (self.spawn)(Box::new(move || {
            (this.sleep)(CONTACT_RETRY_DELAY);
            let mut attempt = 0;
            while this.generation.lock().unwrap().get(&mid) == Some(&generation) {
                let cap = this.cap();
                if cap >= 0 && attempt >= cap {
                    return;
                }
                if this
                    .account
                    .sync_contacts(std::slice::from_ref(&mid), SYNC_REASON_UNKNOWN)
                    .is_ok()
                {
                    return;
                }
                attempt += 1;
                let backoff = CONTACT_RETRY_BACKOFF_S.saturating_mul(1 << (attempt - 1).min(32));
                (this.sleep)(Duration::from_secs(backoff.min(WORK_MAX_BACKOFF_S)));
            }
        }));
    }

    fn cap(&self) -> i64 {
        let config = self.account.config().ok();
        config
            .as_ref()
            .and_then(|c| c.current().get(CONTACT_RETRY_KEY))
            .map_or(Some(CONTACT_RETRY_DEFAULT), |v| py_int(v))
            .unwrap_or(CONTACT_RETRY_DEFAULT)
    }
}

impl<T: Talk> Processor<T> {
    fn force_contact(&self, mid: &str) -> Result<()> {
        self.account
            .sync_contacts(&[mid.to_string()], SYNC_REASON_OPERATION)
            .inspect_err(|_| self.contact_retry.enqueue(mid))
    }

    fn contact_detail(
        &self,
        mid: &str,
        method: &str,
        store: impl FnOnce(&ThriftValue) -> Result<()>,
    ) -> Result<()> {
        if mid == self.account.mid {
            return Err(Error::Invalid(MY_MID_UNSUPPORTED.into()));
        }
        if !self.account.contact_stored(mid)? {
            return self.force_contact(mid);
        }
        let request = vec![
            (1, mid_structs(&[mid])),
            (2, ThriftValue::I32(SYNC_REASON_OPERATION)),
        ];
        let res = self
            .account
            .relation(method, request)
            .inspect_err(|_| self.contact_retry.enqueue(mid))?;
        let found = match res.as_ref().and_then(|r| field(r, 1)) {
            Some(ThriftValue::Map(_, _, entries)) => entries
                .iter()
                .rfind(|(k, _)| text(k).as_deref() == Some(mid))
                .map(|(_, v)| v),
            Some(ThriftValue::List(_, list) | ThriftValue::Set(_, list)) => {
                list.iter().rfind(|v| {
                    matches!(v, ThriftValue::Struct(_))
                        && field(v, 1).and_then(text).as_deref() == Some(mid)
                })
            }
            _ => None,
        };
        match found {
            Some(v) => store(v),
            None => Ok(self.account.local().put("contacts", mid, None)?),
        }
    }

    pub(super) fn add_contact(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(mid) = param(op, "param1") else {
            return Ok(None);
        };
        self.force_contact(mid)?;
        Ok(Some(Event::Contact {
            mid: mid.to_string(),
            op: "add",
        }))
    }

    pub(super) fn block_contact(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(mid) = param(op, "param1") else {
            return Ok(None);
        };
        self.force_contact(mid)?;
        let kind = if json_int(op.get("type")) == 6 {
            "block"
        } else {
            "unblock"
        };
        Ok(Some(Event::Contact {
            mid: mid.to_string(),
            op: kind,
        }))
    }

    pub(super) fn update_contact(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(mid) = param(op, "param1") else {
            return Ok(None);
        };
        let bits = param_int(op, "param2").unwrap_or(0);
        let flags: Vec<i64> = [1, 2, 4, 8, 16, 32, 64]
            .into_iter()
            .filter(|b| bits & b != 0)
            .collect();
        let detail = !flags.is_empty() && flags.iter().all(|f| [2, 8, 32, 64].contains(f));
        if detail {
            self.contact_detail(mid, "getFriendDetails", |detail| {
                let local = self.account.local();
                let mut c = match local.get("contacts", mid)? {
                    Some(Value::Object(c)) if !c.is_empty() => c,
                    _ => Map::from_iter([("mid".to_string(), json!(mid))]),
                };
                c.insert("friendDetail".into(), to_json(detail));
                Ok(local.put("contacts", mid, Some(&Value::Object(c)))?)
            })?;
        } else if flags != [1] {
            self.force_contact(mid)?;
        }
        Ok(Some(Event::Contact {
            mid: mid.to_string(),
            op: "update",
        }))
    }

    pub(super) fn unregister_user(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(mid) = param(op, "param1") else {
            return Ok(None);
        };
        let local = self.account.local();
        local.put("contacts", mid, None)?;
        local.put("unregistered", mid, Some(&Value::Bool(true)))?;
        Ok(Some(Event::Contact {
            mid: mid.to_string(),
            op: "unregistered",
        }))
    }

    fn multi_profile(&self) -> Result<bool> {
        let config = self.account.config()?;
        let active = self.account.local().get("subscription", "active")?;
        Ok(config.flag("function.premium.common.service")
            && config.flag("function.premium.common.subprofile.enabled")
            && json_truthy(active.as_ref()))
    }

    fn refresh_profile(&self) -> Result<()> {
        if let Some(p) = self.account.get_profile(SYNC_REASON_OPERATION)? {
            self.account.local().save_profile(&p)?;
        }
        Ok(())
    }

    pub(super) fn update_profile(&mut self, op: &Value) -> Result<Option<Event>> {
        if self.multi_profile()? {
            return Err(Error::Unsupported(
                "UPDATE_PROFILE with multi-profile".into(),
            ));
        }
        if let Some(p2) = param(op, "param2") {
            let profile = self.account.local().profile()?.unwrap_or_default();
            if profile.get("profileId").and_then(Value::as_str) != Some(p2) {
                return Ok(None);
            }
        }
        self.refresh_profile()?;
        self.account.get_contacts_v3(
            std::slice::from_ref(&self.account.mid),
            SYNC_REASON_OPERATION,
        )?;
        Ok(Some(Event::Profile))
    }

    pub(super) fn notified_update_profile(&mut self, op: &Value) -> Result<Option<Event>> {
        let Some(mid) = param(op, "param1") else {
            return Ok(None);
        };
        if param_int(op, "param2") == Some(BUDDY_STATUS) {
            return Ok(None);
        }
        if mid == self.account.mid {
            return Err(Error::Invalid(MY_MID_UNSUPPORTED.into()));
        }
        if !self.account.contact_stored(mid)? {
            self.force_contact(mid)?;
        } else {
            self.account
                .target_profiles(&[mid.to_string()], SYNC_REASON_OPERATION)
                .inspect_err(|_| self.contact_retry.enqueue(mid))?;
        }
        Ok(Some(Event::Contact {
            mid: mid.to_string(),
            op: "profile",
        }))
    }

    pub(super) fn register_userid(&mut self) -> Result<Option<Event>> {
        self.refresh_profile()?;
        Ok(Some(Event::Profile))
    }

    pub(super) fn update_settings(&mut self, op: &Value) -> Result<Option<Event>> {
        let attrs: Vec<i64> = param_raw(op, "param3")
            .unwrap_or_default()
            .split('\u{1e}')
            .filter_map(py_int)
            .collect();
        if !attrs.contains(&E2EE_ENABLE_ATTR) {
            return Ok(None);
        }
        let mut unique: Vec<i64> = Vec::new();
        for a in &attrs {
            if !unique.contains(a) {
                unique.push(*a);
            }
        }
        let set = ThriftValue::Set(
            CompactType::I32,
            unique.iter().map(|&a| ThriftValue::I32(a as i32)).collect(),
        );
        let res = self.account.call("getSettingsAttributes2", &[(2, set)])?;
        let config = self.account.config()?;
        config.set_e2ee_enable(truthy(res.as_ref().and_then(|r| field(r, 61))))?;
        config.clear_media_flows()?;
        Ok(Some(Event::Settings { attributes: attrs }))
    }

    pub(super) fn notified_noti_center(&mut self, op: &Value) -> Result<Option<Event>> {
        if json_int(op.get("status")) == 1 {
            return Ok(None);
        }
        let Some(Value::Object(js)) =
            param_raw(op, "param1").and_then(|s| serde_json::from_str(s).ok())
        else {
            return Ok(None);
        };
        let from = js.get("from").and_then(Value::as_str).unwrap_or_default();
        self.account
            .missing_contacts(&[from.to_string()], SYNC_REASON_OPERATION)?;
        Ok(None)
    }
}
