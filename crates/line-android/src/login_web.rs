use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct LoginWebState {
    pub qr_url: String,
    pub pin: Option<String>,
    pub status: String,
    pub done: bool,
}

pub fn render_login_html(state: &LoginWebState, theme: &str) -> String {
    let bg = if theme == "light" { "#ffffff" } else { "#111318" };
    let fg = if theme == "light" { "#111318" } else { "#f3f4f6" };
    let pin_block = state
        .pin
        .as_deref()
        .map(|p| format!("<div class='pin'>PIN: <strong>{p}</strong></div>"))
        .unwrap_or_default();
    format!(
        "<!doctype html><html><head><meta charset='utf-8'><title>LINE Login</title>\
         <style>body{{background:{bg};color:{fg};font-family:sans-serif;text-align:center;padding:48px}}\
         .qr{{word-break:break-all;max-width:420px;margin:20px auto;padding:16px;border:1px solid #444;border-radius:8px}}\
         .pin{{font-size:28px;margin-top:20px}}</style></head>\
         <body><h1>LINE Tablet Login</h1><div class='status'>{}</div>\
         <div class='qr'>{}</div>{pin_block}\
         <script>setInterval(()=>fetch('/status').then(r=>r.json()).then(s=>{{if(s.done)location.reload()}}),1500)</script>\
         </body></html>",
        state.status, state.qr_url
    )
}

pub fn serve_login_page(
    port: u16,
    theme: String,
    state: Arc<Mutex<LoginWebState>>,
) -> std::io::Result<()> {
    let listener = TcpListener::bind(("127.0.0.1", port))?;
    for incoming in listener.incoming() {
        let Ok(mut stream) = incoming else {
            continue;
        };
        let mut reader = BufReader::new(stream.try_clone()?);
        let mut line = String::new();
        if reader.read_line(&mut line)? == 0 {
            continue;
        }
        let path = line.split_whitespace().nth(1).unwrap_or("/");
        let (content_type, body) = if path == "/status" {
            let json = serde_json::to_string(&*state.lock().unwrap()).unwrap_or_default();
            ("application/json", json)
        } else {
            let html = render_login_html(&state.lock().unwrap(), &theme);
            ("text/html; charset=utf-8", html)
        };
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        let _ = stream.write_all(resp.as_bytes());
        let _ = stream.flush();
    }
    Ok(())
}
