use std::collections::VecDeque;
use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use line_android::config::AndroidConfig;
use line_android::media::Media;
use line_android::session::{Clock, Params, RefreshRequired, Rpc, Session};
use line_android::transport::{self, unwrap_result, NativeError, Response};
use line_core::pacing::{Pacer, SystemRandom};
use line_core::thrift::{compact, ThriftValue};
use line_sdk::cdn::Http;
use line_sdk::{format, Account, Error};
use line_store::{Reaction, Store, Tokens};
use serde_json::{json, Value};
use tempfile::TempDir;

fn fixture() -> &'static Value {
    static DATA: OnceLock<Value> = OnceLock::new();
    DATA.get_or_init(|| {
        std::env::set_var("TZ", "UTC");
        let path = format!("{}/../../fixtures/account.json", env!("CARGO_MANIFEST_DIR"));
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    })
}

fn me() -> &'static str {
    fixture()["mid"].as_str().unwrap()
}

#[derive(Default)]
struct Replay {
    config: AndroidConfig,
    script: Mutex<VecDeque<Value>>,
    sent: Mutex<Vec<Value>>,
}

impl Replay {
    fn record(&self, mut sent: Value) -> Value {
        let reply = self
            .script
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| panic!("unexpected request {sent}"));
        sent["reply"] = reply.clone();
        self.sent.lock().unwrap().push(sent);
        reply
    }

    fn post(
        &self,
        path: &str,
        method: &str,
        headers: &[(&str, &str)],
        body: &[u8],
    ) -> transport::Result<Vec<u8>> {
        let reply = self.record(json!({
            "kind": "post", "path": path, "method": method, "headers": pairs(headers), "body": hex::encode(body),
        }));
        let status = reply["status"].as_i64().unwrap();
        if status != 200 {
            return Err(NativeError::http(method, "", status).into());
        }
        Ok(hex::decode(reply["body"].as_str().unwrap()).unwrap())
    }

    fn rest(
        &self,
        kind: &str,
        url: &str,
        headers: &[(&str, &str)],
        body: &[u8],
    ) -> io::Result<Response> {
        let reply = self.record(json!({
            "kind": kind, "url": url, "method": "", "headers": pairs(headers), "body": hex::encode(body),
        }));
        Ok(Response {
            status: reply["status"].as_u64().unwrap() as u16,
            headers: Vec::new(),
            content: hex::decode(reply["body"].as_str().unwrap()).unwrap(),
        })
    }
}

fn pairs(headers: &[(&str, &str)]) -> Value {
    let mut out: Vec<[String; 2]> = headers
        .iter()
        .map(|(k, v)| [k.to_lowercase(), v.to_string()])
        .collect();
    out.sort();
    json!(out)
}

impl Rpc for Replay {
    fn config(&self) -> &AndroidConfig {
        &self.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        headers: &[(&str, &str)],
        _timeout: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        let body = self.post(
            path,
            method,
            headers,
            &compact::write_request(method, params, 1),
        )?;
        if body.is_empty() {
            return Ok(None);
        }
        Ok(unwrap_result(
            method,
            compact::read_response(&body).unwrap(),
        )?)
    }

    fn call_raw(
        &self,
        path: &str,
        body: &[u8],
        method: &str,
        headers: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        self.post(path, method, headers, body)
    }

    fn on_refresh_required(&self, _f: RefreshRequired) {}

    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        self.rest("get", url, headers, b"")
    }

    fn post_exact(
        &self,
        url: &str,
        body: &[u8],
        headers: &[(&str, &str)],
        _: Duration,
    ) -> io::Result<Response> {
        self.rest("post_exact", url, headers, body)
    }
}

struct Cdn(Arc<Replay>);

impl Http for Cdn {
    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        self.0.rest("cdn", url, headers, b"")
    }
}

struct FixedClock;

impl Clock for FixedClock {
    fn now(&self) -> f64 {
        fixture()["now"].as_f64().unwrap()
    }

    fn sleep(&self, _secs: f64) {}

    fn uniform(&self, low: f64, _high: f64) -> f64 {
        low
    }
}

struct Run {
    _dir: TempDir,
    path: PathBuf,
    replay: Arc<Replay>,
    account: Account,
}

fn open_account(path: &PathBuf, replay: &Arc<Replay>) -> Account {
    let store = Store::open_with_key(path, &[7; 32]).unwrap();
    let tokens = Tokens {
        mid: Some(me().into()),
        auth_token: Some("TOKEN".into()),
        ..Tokens::default()
    };
    let session = Arc::new(
        Session::new(store, replay.clone(), tokens)
            .unwrap()
            .with_clock(Arc::new(FixedClock)),
    );
    let media = Media::new(session.clone());
    let offline = Arc::new(|_: &str, _: &[(&str, &str)]| Err(io::Error::other("offline")));
    let pacer = Pacer::new(
        Some(false),
        Box::new(SystemRandom),
        Box::new(|_| {}),
        Box::new(|| 0.0),
    );
    Account::new(session, media, offline)
        .unwrap()
        .with_pacer(pacer)
        .with_cdn(Box::new(Cdn(replay.clone())))
}

impl Run {
    fn new(case: &Value) -> Self {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("line.db");
        let replay = Arc::new(Replay::default());
        let replies = case["exchanges"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| e["reply"].clone());
        replay.script.lock().unwrap().extend(replies);
        let account = open_account(&path, &replay);
        Self {
            _dir: dir,
            path,
            replay,
            account,
        }
    }
}

fn s<'a>(a: &'a Value, k: &str) -> &'a str {
    a[k].as_str()
        .unwrap_or_else(|| panic!("{k} missing in {a}"))
}

fn opt<'a>(a: &'a Value, k: &str) -> Option<&'a str> {
    a.get(k).and_then(Value::as_str)
}

fn int(a: &Value, k: &str, default: i64) -> i64 {
    a.get(k).and_then(Value::as_i64).unwrap_or(default)
}

fn flag(a: &Value, k: &str, default: bool) -> bool {
    a.get(k).and_then(Value::as_bool).unwrap_or(default)
}

fn strs(a: &Value, k: &str) -> Vec<String> {
    a.get(k)
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

fn blob(b: line_sdk::Blob) -> Value {
    let mut info = b.info;
    info.insert("data".into(), json!({"bytes": hex::encode(b.data)}));
    Value::Object(info)
}

fn run_op(run: &mut Run, op: &str, a: &Value) -> Result<Value, Error> {
    let acct = &run.account;
    let store = acct.store().clone();
    let null = Ok(Value::Null);
    match op {
        "restart" => {
            run.account = open_account(&run.path, &run.replay);
            null
        }
        "local_put" => {
            let value = Some(&a["value"]).filter(|v| !v.is_null());
            store.local(me()).put(s(a, "section"), s(a, "key"), value)?;
            null
        }
        "read_ranges_put" => {
            store
                .local(me())
                .save_read_ranges(s(a, "chat"), &a["ranges"])?;
            null
        }
        "profile" => {
            store
                .local(me())
                .save_profile(a["value"].as_object().unwrap())?;
            null
        }
        "add_message" => {
            let unread = flag(a, "count_unread", true);
            Ok(store
                .messages(me())
                .add_message(s(a, "chat"), &a["message"], unread, true)?
                .into())
        }
        "unsend_local" => Ok(store
            .messages(me())
            .unsend_message(s(a, "id"), "UNSENT")?
            .unwrap_or_default()),
        "put_reaction" => {
            let reaction = Reaction {
                member_id: s(a, "member").into(),
                reaction_time_millis: int(a, "time", 0),
                reaction_type: s(a, "type").into(),
                custom_reaction: None,
            };
            store.messages(me()).put_reaction(
                s(a, "id").parse().unwrap(),
                s(a, "chat"),
                &reaction,
            )?;
            null
        }
        "describe" => Ok(acct
            .describe_sticker(s(a, "package"), s(a, "sticker"), s(a, "text"))?
            .into()),
        "save_image" => {
            store.stickers().save_image(
                s(a, "package"),
                s(a, "sticker"),
                &hex::decode(s(a, "data")).unwrap(),
                ".png",
            )?;
            null
        }
        "safe" => Ok(strs(a, "names")
            .iter()
            .map(|n| format::safe_name(n))
            .collect::<Vec<_>>()
            .into()),
        "whoami" => Ok(acct.whoami()),
        "search_contacts" => acct.search_contacts(
            opt(a, "query").unwrap_or(""),
            int(a, "limit", 20),
            flag(a, "refresh", false),
        ),
        "search_groups" => acct.search_groups(
            opt(a, "query").unwrap_or(""),
            int(a, "limit", 20),
            flag(a, "include_invited", false),
            flag(a, "refresh", false),
        ),
        "list_recent_chats" => acct.list_recent_chats(
            int(a, "limit", 20),
            flag(a, "refresh", false),
            flag(a, "exclude_official", false),
        ),
        "list_unread" => acct.list_unread(
            int(a, "limit", 20),
            int(a, "messages_per_chat", 5),
            flag(a, "exclude_official", true),
            flag(a, "refresh", false),
        ),
        "get_group_members" => {
            acct.get_group_members(s(a, "chat_id"), flag(a, "include_invitees", false))
        }
        "get_messages" => acct.get_messages(
            s(a, "chat_id"),
            int(a, "count", 20),
            opt(a, "before_message_id"),
            flag(a, "mark_as_read", true),
            flag(a, "refresh", false),
        ),
        "search_messages" => acct.search_messages(
            s(a, "chat_id"),
            s(a, "query"),
            int(a, "max_pages", 4),
            int(a, "limit", 20),
        ),
        "get_read_status" => acct.get_read_status(
            s(a, "chat_id"),
            &strs(a, "message_ids"),
            int(a, "count", 5),
            flag(a, "mine_only", true),
            flag(a, "refresh", false),
        ),
        "send_message" => {
            acct.send_message(s(a, "chat_id"), s(a, "text"), opt(a, "reply_to_message_id"))
        }
        "unsend_message" => acct.unsend_message(s(a, "chat_id"), s(a, "message_id")),
        "react" => acct.react(s(a, "chat_id"), s(a, "message_id"), opt(a, "reaction")),
        "forward_message" => {
            acct.forward_message(s(a, "from_chat_id"), s(a, "message_id"), s(a, "to_chat_id"))
        }
        "list_owned_stickers" => acct.list_owned_stickers(flag(a, "refresh", false)),
        "list_package_stickers" => acct.list_package_stickers(s(a, "package_id")),
        "list_frequent_stickers" => {
            acct.list_frequent_stickers(int(a, "limit", 20), a.get("days").and_then(Value::as_i64))
        }
        "send_sticker" => acct.send_sticker(
            s(a, "chat_id"),
            s(a, "package_id"),
            s(a, "sticker_id"),
            opt(a, "reply_to_message_id"),
        ),
        "get_sticker_image" => acct
            .get_sticker_image(
                opt(a, "chat_id"),
                opt(a, "message_id"),
                opt(a, "package_id"),
                opt(a, "sticker_id"),
            )
            .map(blob),
        "get_media" => acct
            .get_media(
                s(a, "chat_id"),
                s(a, "message_id"),
                flag(a, "original", false),
                flag(a, "save", false),
            )
            .map(blob),
        "send_media" => acct.send_media(
            s(a, "chat_id"),
            s(a, "file_path"),
            opt(a, "quality").unwrap_or("original"),
            flag(a, "as_file", false),
        ),
        "send_images" => acct.send_images(
            s(a, "chat_id"),
            &strs(a, "file_paths"),
            opt(a, "quality").unwrap_or("original"),
        ),
        "get_announcements" => acct.get_announcements(s(a, "chat_id")),
        "get_notes" => acct.get_notes(s(a, "chat_id"), int(a, "limit", 10)),
        "get_note_comments" => {
            acct.get_note_comments(s(a, "chat_id"), s(a, "post_id"), int(a, "limit", 20))
        }
        "comment_note" => acct.comment_note(s(a, "chat_id"), s(a, "post_id"), s(a, "text")),
        other => panic!("unknown op {other}"),
    }
}

fn error_json(e: &Error) -> Value {
    json!({"kind": e.kind(), "message": e.to_string()})
}

fn expected_kind(kind: &str) -> &str {
    match kind {
        "SquareUnsupported" => "NotImplementedError",
        other => other,
    }
}

fn platform_names(op: &str, want: &Value) -> Value {
    match want {
        Value::Array(names) if op == "safe" && cfg!(windows) => names
            .iter()
            .map(|n| match n.as_str() {
                Some(n) if n.len() == 120 => json!(&n[..80]),
                _ => n.clone(),
            })
            .collect(),
        _ => want.clone(),
    }
}

fn key_order(path: &str, got: &Value, want: &Value) {
    match (got, want) {
        (Value::Object(g), Value::Object(w)) => {
            let (gk, wk): (Vec<&String>, Vec<&String>) = (g.keys().collect(), w.keys().collect());
            assert_eq!(gk, wk, "key order at {path}");
            for (k, v) in w {
                key_order(&format!("{path}.{k}"), &g[k], v);
            }
        }
        (Value::Array(g), Value::Array(w)) => {
            for (i, (g, w)) in g.iter().zip(w).enumerate() {
                key_order(&format!("{path}[{i}]"), g, w);
            }
        }
        _ => {}
    }
}

fn mask_ruid(url: &str) -> String {
    match url.find("ruid=") {
        Some(i) => url[..i].to_string(),
        None => url.to_string(),
    }
}

fn check_exchanges(name: &str, sent: &[Value], want: &[Value]) {
    let methods: Vec<String> = sent
        .iter()
        .map(|r| format!("{}{}{}", r["path"], r["method"], r["url"]))
        .collect();
    assert_eq!(sent.len(), want.len(), "{name}: {methods:?}");
    for (i, (got, want)) in sent.iter().zip(want).enumerate() {
        let at = format!(
            "{name} #{i} {} {}{}",
            want["method"], want["path"], want["url"]
        );
        assert_eq!(got["kind"], want["kind"], "{at}");
        let mut headers: Vec<[String; 2]> =
            serde_json::from_value(want["headers"].clone()).unwrap();
        for h in &mut headers {
            h[0] = h[0].to_lowercase();
        }
        headers.sort();
        if want["kind"] == "post" {
            assert_eq!(got["path"], want["path"], "{at}");
            assert_eq!(got["method"], want["method"], "{at}");
        } else {
            assert_eq!(mask_ruid(s(got, "url")), mask_ruid(s(want, "url")), "{at}");
        }
        assert_eq!(got["headers"], json!(headers), "{at}");
        assert_eq!(got["body"], want["body"], "{at}");
    }
}

fn run_case(name: &str) {
    let case = fixture()["cases"]
        .as_array()
        .unwrap()
        .iter()
        .find(|c| c["name"] == name)
        .unwrap();
    let mut run = Run::new(case);
    for (i, step) in case["steps"].as_array().unwrap().iter().enumerate() {
        let op = s(step, "op");
        let at = format!("{name} step {i} {op} {}", step["args"]);
        let got = match run_op(&mut run, op, &step["args"]) {
            Ok(v) => json!({"result": v}),
            Err(e) => json!({"error": error_json(&e)}),
        };
        match (step.get("result"), step.get("error")) {
            (Some(want), _) => {
                let want = &platform_names(op, want);
                assert_eq!(&got["result"], want, "{at}: {got}");
                key_order(&at, &got["result"], want);
            }
            (_, Some(want)) => {
                assert_eq!(got["error"]["message"], want["message"], "{at}: {got}");
                assert_eq!(
                    s(&got["error"], "kind"),
                    expected_kind(s(want, "kind")),
                    "{at}"
                );
            }
            _ => unreachable!(),
        }
        let sent = run.replay.sent.lock().unwrap().len();
        let upto = case["steps"]
            .get(i + 1)
            .map_or(case["exchanges"].as_array().unwrap().len(), |n| {
                n["from"].as_u64().unwrap() as usize
            });
        assert_eq!(sent, upto, "{at}: request count");
    }
    check_exchanges(
        name,
        &run.replay.sent.lock().unwrap(),
        case["exchanges"].as_array().unwrap(),
    );
}

#[test]
fn register_push_token() {
    let name = hex::encode("updateNotificationToken");
    let reply = json!({"status": 200, "body": format!("82410117{name}00"), "headers": []});
    let run = Run::new(&json!({"exchanges": [{"reply": reply}]}));
    assert!(matches!(
        run.account.register_push_token(" "),
        Err(Error::Value(_))
    ));
    assert!(run.replay.sent.lock().unwrap().is_empty());
    run.account.register_push_token("fid:abc").unwrap();
    let sent = run.replay.sent.lock().unwrap();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["method"], "updateNotificationToken");
}

#[test]
fn lists() {
    run_case("lists");
}

#[test]
fn chats() {
    run_case("chats");
}

#[test]
fn read_status() {
    run_case("read_status");
}

#[test]
fn send() {
    run_case("send");
}

#[test]
fn formats() {
    run_case("formats");
}

#[test]
fn stickers() {
    run_case("stickers");
}

#[test]
fn media_args() {
    run_case("media_args");
}

#[test]
fn groups() {
    run_case("groups");
}

#[test]
fn unsends_a_message_older_than_the_latest_page() {
    let name = hex::encode("unsendMessage");
    let reply = json!({"status": 200, "body": format!("8241000d{name}00"), "headers": []});
    let run = Run::new(&json!({"exchanges": [{"reply": reply}]}));
    let chat = "ubbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let now = (FixedClock.now() * 1000.0) as i64;
    let db = run.account.store().messages(me());
    for id in 1000..1060 {
        let message = json!({
            "id": id.to_string(), "from": me(), "to": chat, "toType": 0, "contentType": 0,
            "text": "hi", "createdTime": now - 1_000_000 + id,
        });
        db.add_message(chat, &message, false, true).unwrap();
    }
    let sent = run.account.unsend_message(chat, "1000").unwrap();
    assert_eq!(sent, json!({"unsent": true, "message_id": "1000"}));
    assert!(run.account.unsend_message(chat, "999").is_err());
}
