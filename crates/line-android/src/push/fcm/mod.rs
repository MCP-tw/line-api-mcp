mod google;
mod mcs;

use std::io;
use std::sync::Arc;
use std::time::Duration;

use line_store::Store;
use serde::{Deserialize, Serialize};

use super::stream::Check;
use super::{Error, Result};
use crate::config::AndroidConfig;
use crate::session;
use crate::transport::http1::Http1Client;
use crate::transport::wire::{TlsWire, Wire};
use crate::transport::Response;

const TOKEN_LIFE_MS: i64 = 7 * 24 * 60 * 60 * 1000;
const HTTP_TIMEOUT: Duration = Duration::from_secs(30);
const DIAL_TIMEOUT: Duration = Duration::from_secs(15);
const READ_SLICE: Duration = Duration::from_secs(1);

pub type Post = Arc<dyn Fn(&str, &[(&str, &str)], &[u8]) -> io::Result<Response> + Send + Sync>;
pub type Dial = Arc<dyn Fn() -> io::Result<Box<dyn Wire>> + Send + Sync>;

#[derive(Clone)]
pub struct Google {
    pub api_key: String,
    pub post: Post,
    pub dial: Dial,
}

impl Google {
    pub fn built_in() -> Option<Self> {
        let api_key = option_env!("LINE_FIREBASE_API_KEY").filter(|k| !k.is_empty())?;
        let http = Http1Client::new(HTTP_TIMEOUT);
        Some(Self {
            api_key: api_key.into(),
            post: Arc::new(move |url, headers, body| http.request("POST", url, headers, body)),
            dial: Arc::new(|| {
                let connect = |port| TlsWire::connect(mcs::HOST, port, b"", DIAL_TIMEOUT);
                let wire = connect(mcs::PORTS[0]).or_else(|_| connect(mcs::PORTS[1]))?;
                wire.set_timeout(Some(READ_SLICE))?;
                Ok(Box::new(wire))
            }),
        })
    }
}

#[derive(Clone)]
pub struct PushSignals {
    pub check: Check,
    pub connected: Arc<dyn Fn() + Send + Sync>,
    pub pushed: Arc<dyn Fn() + Send + Sync>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Device {
    pub android_id: u64,
    pub security_token: u64,
    pub installation: Option<Installation>,
    pub token: Option<Token>,
    pub received: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Installation {
    pub fid: String,
    pub refresh_token: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Token {
    pub value: String,
    pub app_version: String,
    pub created_ms: i64,
    pub uploaded_for: Option<String>,
}

pub struct Receiver<'a> {
    pub google: &'a Google,
    pub store: &'a Store,
    pub config: &'a AndroidConfig,
    pub login: &'a str,
    pub upload: &'a dyn Fn(&str) -> session::Result<()>,
    pub now_ms: &'a dyn Fn() -> i64,
}

impl Receiver<'_> {
    pub fn run(&self, signals: &PushSignals) -> Result<()> {
        loop {
            (signals.check)()?;
            let mut device = self.registered(signals)?;
            self.receive(&mut device, signals)?;
        }
    }

    fn registered(&self, signals: &PushSignals) -> Result<Device> {
        let mut device = match self.load()? {
            Some(device) => device,
            None => {
                let device = self.check_in()?;
                self.save(&device)?;
                device
            }
        };
        if !self.fresh(&device) {
            let (installation, auth) = self.authorize(device.installation.take())?;
            device.installation = Some(installation);
            self.save(&device)?;
            let value = self.register(&device, &auth)?;
            let version = &self.config.app_version;
            let uploaded_for = device
                .token
                .take()
                .filter(|t| t.value == value && t.app_version == *version)
                .and_then(|t| t.uploaded_for);
            device.token = Some(Token {
                value,
                app_version: version.clone(),
                created_ms: (self.now_ms)(),
                uploaded_for,
            });
            self.save(&device)?;
        }
        if let Some(token) = device
            .token
            .as_mut()
            .filter(|t| t.uploaded_for.as_deref() != Some(self.login))
        {
            (signals.check)()?;
            (self.upload)(&token.value)?;
            token.uploaded_for = Some(self.login.into());
            self.save(&device)?;
        }
        Ok(device)
    }

    fn fresh(&self, device: &Device) -> bool {
        device.token.as_ref().is_some_and(|t| {
            t.app_version == self.config.app_version
                && (self.now_ms)() - t.created_ms < TOKEN_LIFE_MS
        })
    }

    fn load(&self) -> Result<Option<Device>> {
        let saved = self.store.device().push_registration()?;
        Ok(saved.and_then(|v| serde_json::from_str(&v).ok()))
    }

    fn save(&self, device: &Device) -> Result<()> {
        let value = serde_json::to_string(device).map_err(io::Error::other)?;
        self.store.device().set_push_registration(Some(&value))?;
        Ok(())
    }
}

fn failure(message: impl Into<String>) -> Error {
    io::Error::other(message.into()).into()
}
