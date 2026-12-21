use std::io;
use std::process::exit;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use line_mcp::cli::{self, Command};
use line_mcp::protocol::Kind;
use line_mcp::sdk::Sdk;
use line_mcp::server::Server;
use line_mcp::transport::server::{start, Security, Transport};
use line_mcp::transport::{self, Output};
use line_mcp::watch::{channel_requested, monitor, process};
use line_store::Store;

fn store() -> Store {
    Store::open_default().unwrap_or_else(|e| {
        eprintln!("LINE MCP: {e}");
        exit(1)
    })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let prog = std::env::args()
        .next()
        .and_then(|p| {
            std::path::Path::new(&p)
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
        })
        .unwrap_or_else(|| "line-mcp".into());
    let command = match cli::parse(&prog, &args, &cli::env) {
        Ok(c) => c,
        Err(e) => {
            eprint!("{}", e.stderr);
            exit(e.code);
        }
    };
    match command {
        Command::Help(text) => print!("{text}"),
        Command::Watch { claude_pid } => {
            exit(monitor::run(
                &store(),
                claude_pid,
                Duration::from_millis(500),
                &mut io::stdout(),
            ));
        }
        Command::Serve {
            transport,
            host,
            port,
        } if transport != "stdio" => {
            let token = cli::env("LINE_MCP_TOKEN")
                .unwrap_or_default()
                .trim()
                .to_string();
            if let Err(message) = Security::new(&host, port, &token) {
                eprintln!("{message}");
                exit(1);
            }
            let kind = if transport == "sse" {
                Transport::Sse
            } else {
                Transport::Http
            };
            let server = Server::new(Arc::new(Sdk::new(store())), std::process::id());
            let http = start(server, kind, &host, port, &token).unwrap_or_else(|e| {
                eprintln!("LINE MCP: {e}");
                exit(1)
            });
            let shown = if host.contains(':') {
                format!("[{host}]")
            } else {
                host.clone()
            };
            let note = if token.is_empty() {
                ""
            } else {
                " (token required)"
            };
            eprintln!(
                "LINE MCP server: http://{shown}:{}{}{note}",
                http.addr.port(),
                kind.path()
            );
            let _ = http.handle.join();
        }
        Command::Serve { .. } => {
            let claude_pid = process::parent();
            let server = Server::new(Arc::new(Sdk::new(store())), claude_pid);
            let output: Output = Arc::new(Mutex::new(io::stdout()));
            let kind = if channel_requested(&process::args(claude_pid), server.name()) {
                Kind::Channel
            } else {
                Kind::Dual
            };
            if server.has_watch_state() {
                let resumed = server.clone();
                let resume = thread::spawn(move || resumed.resume_watch());
                if kind == Kind::Dual {
                    let _ = resume.join();
                }
            }
            transport::stdio(server.clone(), kind, io::stdin().lock(), output);
            server.stop();
        }
    }
}
