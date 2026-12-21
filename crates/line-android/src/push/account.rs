use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use line_core::thrift::ThriftValue;
use line_store::{AccountConfig, LocalStore, Messages, Store};

use super::Result;
use crate::config::{RELATION_PATH, TALK_PATH};
use crate::e2ee::KeyServer;
use crate::transport;

pub trait Talk: KeyServer + Send + Sync + 'static {
    fn call(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
    ) -> transport::Result<Option<ThriftValue>>;

    fn handle_e2ee_error(&self, code: i64, to: &str) -> Option<bool>;
}

pub struct Account<T> {
    pub store: Store,
    pub mid: String,
    pub talk: Arc<T>,
    bulk_sizes: Arc<Mutex<HashMap<String, i64>>>,
}

impl<T> Clone for Account<T> {
    fn clone(&self) -> Self {
        Self {
            store: self.store.clone(),
            mid: self.mid.clone(),
            talk: self.talk.clone(),
            bulk_sizes: self.bulk_sizes.clone(),
        }
    }
}

impl<T: Talk> Account<T> {
    pub fn new(store: Store, mid: &str, talk: Arc<T>) -> Self {
        Self {
            store,
            mid: mid.to_string(),
            talk,
            bulk_sizes: Arc::default(),
        }
    }

    pub fn local(&self) -> LocalStore<'_> {
        self.store.local(&self.mid)
    }

    pub fn messages(&self) -> Messages<'_> {
        self.store.messages(&self.mid)
    }

    pub fn config(&self) -> Result<AccountConfig> {
        Ok(self.store.config(&self.mid)?)
    }

    pub fn call(&self, method: &str, params: &[(i16, ThriftValue)]) -> Result<Option<ThriftValue>> {
        self.call_at(TALK_PATH, method, params)
    }

    pub fn call_at(
        &self,
        path: &str,
        method: &str,
        params: &[(i16, ThriftValue)],
    ) -> Result<Option<ThriftValue>> {
        Ok(self.talk.call(path, method, params)?)
    }

    pub fn relation(
        &self,
        method: &str,
        request: Vec<(i16, ThriftValue)>,
    ) -> Result<Option<ThriftValue>> {
        self.call_at(RELATION_PATH, method, &[(1, ThriftValue::Struct(request))])
    }

    pub(super) fn bulk_size(&self, method: &str) -> Option<i64> {
        self.bulk_sizes.lock().unwrap().get(method).copied()
    }

    pub(super) fn set_bulk_size(&self, method: &str, size: i64) {
        self.bulk_sizes
            .lock()
            .unwrap()
            .insert(method.to_string(), size);
    }
}
