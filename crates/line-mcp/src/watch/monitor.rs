use std::io::Write;
use std::thread::sleep;
use std::time::Duration;

use line_store::Store;

use super::process;

const READER: &str = "monitor";
const LEASE_TTL: Duration = Duration::from_secs(2);

pub fn run(store: &Store, claude_pid: u32, tick: Duration, out: &mut dyn Write) -> i32 {
    let watch = store.watch(claude_pid as i64);
    if !matches!(watch.session(), Ok(Some(_))) {
        let _ = writeln!(
            out,
            "LINE watch: no subscriptions for this Claude Code session"
        );
        return 1;
    }
    let lease = match store.lease(&format!("watch_monitor:{claude_pid}"), LEASE_TTL, LEASE_TTL) {
        Ok(Some(lease)) => lease,
        _ => {
            let _ = writeln!(out, "LINE watch: already running, this one is not needed");
            return 0;
        }
    };
    loop {
        let state = watch.session().ok().flatten();
        let events = watch.events_after(READER).unwrap_or_default();
        if let Some((last, _)) = events.last() {
            for (_, line) in &events {
                let _ = writeln!(out, "{line}");
            }
            let _ = out.flush();
            let _ = watch.set_offset(READER, *last);
        }
        let Some(state) = state else {
            let _ = writeln!(out, "LINE watch: ended, no subscriptions left");
            return 0;
        };
        if state.channel {
            let _ = writeln!(
                out,
                "LINE watch: ended, events now arrive through the channel"
            );
            return 0;
        }
        if !process::alive(claude_pid) {
            return 0;
        }
        sleep(tick);
        let _ = lease.renew();
    }
}
