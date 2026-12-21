use line_android::{AndroidBackend, AndroidConfig, AndroidTabletDevice, InMemoryLocalDb};
use line_core::Account;
use line_mcp::http::{serve_http, HttpConfig, TransportMode, DEFAULT_PORT};
use line_mcp::McpServer;
use std::io;
use std::sync::{Arc, Mutex};

fn parse_args() -> HttpConfig {
    let mut cfg = HttpConfig {
        mode: TransportMode::Stdio,
        host: "127.0.0.1".to_string(),
        port: DEFAULT_PORT,
        token: std::env::var("LINE_MCP_TOKEN").unwrap_or_default(),
    };
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--transport" => {
                if let Some(val) = args.next() {
                    cfg.mode = match val.as_str() {
                        "sse" => TransportMode::Sse,
                        "http" => TransportMode::Http,
                        _ => TransportMode::Stdio,
                    };
                }
            }
            "--host" => {
                if let Some(val) = args.next() {
                    cfg.host = val;
                }
            }
            "--port" => {
                if let Some(val) = args.next() {
                    if let Ok(p) = val.parse() {
                        cfg.port = p;
                    }
                }
            }
            _ => {}
        }
    }
    cfg
}

fn main() {
    let cfg = parse_args();
    let android_cfg = AndroidConfig::from_env();
    let tokens_path = line_android::token_store::default_tokens_path();
    let account = line_android::load_tokens(&tokens_path)
        .ok()
        .flatten()
        .map(|tok| {
            let db = Arc::new(InMemoryLocalDb::new());
            let db_path = tokens_path.with_file_name("android_local_db.json");
            let _ = db.load_from_file(&db_path);
            let dev = AndroidTabletDevice::new(android_cfg.clone());
            let transport = Arc::new(
                line_android::LegyHttpTransport::new(&android_cfg.host)
                    .expect("failed to build HTTP/2 transport"),
            );
            let backend = AndroidBackend::new(tok.mid.clone(), tok.access_token, dev, db, transport);
            let local_json_path = tokens_path.with_file_name("android_local.json");
            let _ = backend.local_store().load_from_file(&local_json_path);
            let e2ee_path = tokens_path.with_file_name("android_e2ee_keys.json");
            let _ = backend
                .e2ee_state()
                .lock()
                .unwrap()
                .load_my_keys_file(&e2ee_path, &tok.mid);
            Account::new(backend)
        });

    let server = McpServer::new(account);
    let res = match cfg.mode {
        TransportMode::Stdio => {
            let stdin = io::stdin();
            let stdout = io::stdout();
            let mut srv = server;
            srv.run_stdio(stdin.lock(), stdout.lock())
        }
        TransportMode::Sse | TransportMode::Http => serve_http(Arc::new(Mutex::new(server)), cfg),
    };
    if let Err(e) = res {
        eprintln!("line-mcp error: {e}");
        std::process::exit(1);
    }
}
