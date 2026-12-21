pub mod http;
pub mod server;
pub mod sse;
pub mod streamable;

use std::io::{BufRead, Write};
use std::sync::{Arc, Mutex};
use std::thread;

use crate::protocol::{notification, Connection, Kind, Step};
use crate::server::Server;
use crate::watch::CHANNEL_METHOD;

pub type Output = Arc<Mutex<dyn Write + Send>>;

pub fn session_id() -> String {
    let mut raw = [0u8; 16];
    getrandom::fill(&mut raw).expect("OS random source");
    raw[6] = (raw[6] & 0x0f) | 0x40;
    raw[8] = (raw[8] & 0x3f) | 0x80;
    hex::encode(raw)
}

fn write_line(output: &Output, line: &str) -> std::io::Result<()> {
    let mut out = output.lock().unwrap_or_else(|e| e.into_inner());
    out.write_all(line.as_bytes())?;
    out.write_all(b"\n")?;
    out.flush()
}

pub fn stdio(server: Arc<Server>, kind: Kind, input: impl BufRead, output: Output) {
    if kind == Kind::Channel {
        let out = output.clone();
        server.set_channel(Some(Arc::new(move |params| {
            write_line(&out, &notification(CHANNEL_METHOD, params)).map_err(|_| ())
        })));
    }
    let mut connection = Connection::new(server.clone(), kind);
    let mut jobs = Vec::new();
    for line in input.lines() {
        let Ok(line) = line else { break };
        match connection.handle_line(&line) {
            Some(Step::Reply(reply)) => {
                if write_line(&output, &reply).is_err() {
                    break;
                }
            }
            Some(Step::Call(job)) => {
                let out = output.clone();
                jobs.push(thread::spawn(move || {
                    let _ = write_line(&out, &job());
                }));
            }
            None => {}
        }
        jobs.retain(|j| !j.is_finished());
    }
    for job in jobs {
        let _ = job.join();
    }
    server.set_channel(None);
}
