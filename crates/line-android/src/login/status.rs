use std::io::Cursor;
use std::sync::{Arc, Mutex};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use image::{GrayImage, ImageFormat, Luma};
use line_core::qr::{render_text, EcLevel, QrCode};
use serde::Serialize;
use serde_json::{json, Map, Value};

use super::{Error, LoginEvents, LoginResult};

const BOX_SIZE: u32 = 8;
const BORDER: u32 = 2;
const LOGGING_IN_PREFIXES: [&str; 6] = [
    "QR scanned",
    "QR code scanned",
    "Certificate verified",
    "Certificate accepted",
    "PIN verified",
    "PIN confirmed",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LoginState {
    Starting,
    WaitingScan,
    WaitingPin,
    LoggingIn,
    Done,
    Failed,
}

#[derive(Debug, Clone)]
pub struct LoginStatus {
    pub state: LoginState,
    pub message: String,
    pub qr_url: Option<String>,
    pub qr_png_b64: Option<String>,
    pub qr_attempt: u32,
    pub pin: Option<String>,
    pub result: Option<Value>,
}

pub type SharedStatus = Arc<Mutex<LoginStatus>>;

impl Default for LoginStatus {
    fn default() -> Self {
        Self {
            state: LoginState::Starting,
            message: "準備中…".into(),
            qr_url: None,
            qr_png_b64: None,
            qr_attempt: 0,
            pin: None,
            result: None,
        }
    }
}

impl LoginStatus {
    pub fn active(&self) -> bool {
        !matches!(self.state, LoginState::Done | LoginState::Failed)
    }

    pub fn on_qr(&mut self, url: &str) {
        self.qr_png_b64 = qr_png(url).map(|png| STANDARD.encode(png));
        self.qr_url = Some(url.into());
        self.qr_attempt += 1;
        self.pin = None;
        self.state = LoginState::WaitingScan;
        self.message = "請用手機 LINE 掃描 QR code".into();
    }

    pub fn on_pin(&mut self, pin: &str) {
        self.pin = Some(pin.into());
        self.state = LoginState::WaitingPin;
        self.message = "已掃描，請在手機 LINE 輸入 PIN".into();
    }

    pub fn on_status(&mut self, message: &str) {
        if LOGGING_IN_PREFIXES.iter().any(|p| message.starts_with(p)) {
            self.state = LoginState::LoggingIn;
            self.message = "登入中…".into();
        }
    }

    pub fn finish(&mut self, outcome: &Result<LoginResult, Error>) {
        match outcome {
            Ok(res) => {
                self.state = LoginState::Done;
                self.result = Some(json!({"mid": res.mid, "e2ee_keys": res.e2ee_key_ids.len()}));
                self.qr_png_b64 = None;
                self.pin = None;
                self.message = "已登入".into();
            }
            Err(e) => {
                self.state = LoginState::Failed;
                self.message = format!("登入發生錯誤：{e}");
            }
        }
    }

    pub fn qr_text(&self, theme: &str) -> Option<String> {
        let url = self
            .qr_url
            .as_deref()
            .filter(|_| self.state == LoginState::WaitingScan)?;
        render_text(url, theme).ok()
    }

    pub fn status(&self, url: Option<&str>) -> Value {
        let mut out = Map::new();
        out.insert("state".into(), json!(self.state));
        out.insert("message".into(), json!(self.message));
        out.insert("url".into(), json!(url));
        if self.state == LoginState::WaitingScan {
            out.insert("qr_attempt".into(), json!(self.qr_attempt));
        }
        if let Some(pin) = self
            .pin
            .as_ref()
            .filter(|_| self.state == LoginState::WaitingPin)
        {
            out.insert("pin".into(), json!(pin));
        }
        if let Some(result) = &self.result {
            out.insert("result".into(), result.clone());
        }
        Value::Object(out)
    }
}

impl LoginEvents for SharedStatus {
    fn status(&mut self, message: &str) {
        self.lock()
            .unwrap_or_else(|e| e.into_inner())
            .on_status(message);
    }

    fn qr(&mut self, url: &str) {
        self.lock().unwrap_or_else(|e| e.into_inner()).on_qr(url);
    }

    fn pin(&mut self, pin: &str) {
        self.lock().unwrap_or_else(|e| e.into_inner()).on_pin(pin);
    }
}

pub fn qr_png(url: &str) -> Option<Vec<u8>> {
    let qr = QrCode::encode(url.as_bytes(), EcLevel::M).ok()?;
    let side = (qr.size() as u32 + 2 * BORDER) * BOX_SIZE;
    let img = GrayImage::from_fn(side, side, |x, y| {
        let (col, row) = (x / BOX_SIZE, y / BOX_SIZE);
        let inside = (BORDER..BORDER + qr.size() as u32).contains(&col)
            && (BORDER..BORDER + qr.size() as u32).contains(&row);
        let dark = inside && qr.dark((row - BORDER) as usize, (col - BORDER) as usize);
        Luma([if dark { 0 } else { 255 }])
    });
    let mut png = Vec::new();
    img.write_to(&mut Cursor::new(&mut png), ImageFormat::Png)
        .ok()?;
    Some(png)
}
