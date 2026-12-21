mod browser;

use std::io;
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, MutexGuard};
use std::thread;
use std::time::Duration;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use line_android::login::{LoginEvents, LoginResult, LoginState, LoginStatus, SharedStatus};
use serde_json::{json, Value};

use crate::backend::{self, Backend};
use crate::pyjson;
use crate::transport::http::{read_request, respond};

pub const PAGE: &str = include_str!("page.html");
pub const LINGER: Duration = Duration::from_secs(120);
const EXPIRED: &str = "QR code 已過期或登入被取消。";

pub type Flow =
    Box<dyn FnOnce(&mut dyn LoginEvents) -> backend::Result<Option<LoginResult>> + Send>;
pub type OnSuccess = Box<dyn FnOnce() + Send>;

pub struct LoginSession {
    token: String,
    addr: Option<SocketAddr>,
    status: SharedStatus,
    stopped: AtomicBool,
}

impl LoginSession {
    pub fn start(
        backend: Arc<dyn Backend>,
        on_success: OnSuccess,
        open_browser: bool,
    ) -> io::Result<Arc<Self>> {
        Self::with_flow(
            Box::new(move |events| backend.login(events)),
            on_success,
            open_browser,
            LINGER,
        )
    }

    pub fn unstarted() -> Arc<Self> {
        Arc::new(Self {
            token: String::new(),
            addr: None,
            status: SharedStatus::default(),
            stopped: AtomicBool::new(false),
        })
    }

    pub fn with_flow(
        flow: Flow,
        on_success: OnSuccess,
        open_browser: bool,
        linger: Duration,
    ) -> io::Result<Arc<Self>> {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        let mut raw = [0u8; 16];
        getrandom::fill(&mut raw).expect("OS random source");
        let session = Arc::new(Self {
            token: URL_SAFE_NO_PAD.encode(raw),
            addr: Some(listener.local_addr()?),
            status: SharedStatus::default(),
            stopped: AtomicBool::new(false),
        });
        let server = session.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                if server.stopped.load(Ordering::SeqCst) {
                    return;
                }
                if let Ok(stream) = stream {
                    let server = server.clone();
                    thread::spawn(move || server.serve(stream));
                }
            }
        });
        let runner = session.clone();
        thread::spawn(move || {
            let mut events = runner.status.clone();
            let outcome = flow(&mut events);
            let succeeded = {
                let mut st = runner.lock();
                match outcome {
                    Ok(Some(res)) => {
                        st.state = LoginState::Done;
                        st.result =
                            Some(json!({"mid": res.mid, "e2ee_keys": res.e2ee_key_ids.len()}));
                        st.qr_png_b64 = None;
                        st.pin = None;
                        st.message = "已登入".into();
                        true
                    }
                    Ok(None) => {
                        st.state = LoginState::Failed;
                        st.message = EXPIRED.into();
                        false
                    }
                    Err(e) => {
                        st.state = LoginState::Failed;
                        st.message = format!("登入發生錯誤：{e}");
                        false
                    }
                }
            };
            if succeeded {
                on_success();
            }
            thread::sleep(linger);
            runner.shutdown();
        });
        if open_browser {
            if let Some(url) = session.url() {
                browser::open(&url);
            }
        }
        Ok(session)
    }

    fn lock(&self) -> MutexGuard<'_, LoginStatus> {
        self.status.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn token(&self) -> &str {
        &self.token
    }

    pub fn url(&self) -> Option<String> {
        self.addr
            .map(|addr| format!("http://{addr}/{}/", self.token))
    }

    pub fn active(&self) -> bool {
        self.lock().active()
    }

    pub fn state(&self) -> LoginState {
        self.lock().state
    }

    pub fn status(&self) -> Value {
        self.lock().status(self.url().as_deref())
    }

    pub fn qr_text(&self, theme: &str) -> Option<String> {
        self.lock().qr_text(theme)
    }

    pub fn shutdown(&self) {
        if !self.stopped.swap(true, Ordering::SeqCst) {
            if let Some(addr) = self.addr {
                let _ = TcpStream::connect(addr);
            }
        }
    }

    fn serve(&self, mut stream: TcpStream) {
        let _ = stream.set_read_timeout(Some(Duration::from_secs(10)));
        let Ok(Some(request)) = read_request(&stream) else {
            return;
        };
        let base = format!("/{}/", self.token);
        let (status, body, kind) = if request.method != "GET" {
            (501, b"Unsupported method".to_vec(), "text/plain")
        } else if request.path == base {
            (200, PAGE.as_bytes().to_vec(), "text/html; charset=utf-8")
        } else if request.path == format!("{base}status") {
            let mut st = self.status();
            let shown = {
                let s = self.lock();
                s.qr_png_b64
                    .clone()
                    .filter(|_| s.state == LoginState::WaitingScan)
            };
            st["qr"] = json!(shown);
            (
                200,
                pyjson::dumps(&st, true).into_bytes(),
                "application/json",
            )
        } else {
            (404, b"not found".to_vec(), "text/plain")
        };
        let headers = [
            ("Content-Type", kind),
            ("Cache-Control", "no-store"),
            ("Referrer-Policy", "no-referrer"),
        ];
        let _ = respond(&mut stream, status, &headers, &body);
    }
}
