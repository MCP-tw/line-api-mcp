use std::collections::{BTreeMap, VecDeque};
use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use line_android::config::AndroidConfig;
use line_android::e2ee::{E2ee, E2eeError};
use line_android::session::{Clock, Params, RefreshRequired, Rpc, Session};
use line_android::talk::{Error, MentionPart, Outgoing, RecallInfo, Talk};
use line_android::transport::{self, unwrap_result, NativeError, Response};
use line_core::thrift::{compact, ThriftValue};
use line_store::{KeyPair, MediaFlow, Store, Tokens};
use serde_json::{json, Map, Value};
use tempfile::TempDir;

fn fixture() -> &'static Value {
    static DATA: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    DATA.get_or_init(|| {
        let path = format!("{}/../../fixtures/talk.json", env!("CARGO_MANIFEST_DIR"));
        serde_json::from_str(&std::fs::read_to_string(path).unwrap().replace(
            " (jk8/o.java does not forward ne8.g.q sticker messages)",
            "",
        ))
        .unwrap()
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
            .expect("unexpected request");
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
        let mut pairs: Vec<[&str; 2]> = headers.iter().map(|(k, v)| [*k, *v]).collect();
        pairs.sort();
        let reply = self.record(json!({
            "kind": "post", "path": path, "method": method, "headers": pairs, "body": hex::encode(body),
        }));
        if let Some(msg) = reply["io"].as_str() {
            return Err(io::Error::other(msg.to_string()).into());
        }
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
        let pairs: Vec<[&str; 2]> = headers.iter().map(|(k, v)| [*k, *v]).collect();
        let reply = self.record(json!({
            "kind": kind, "url": url, "method": "", "headers": pairs, "body": hex::encode(body),
        }));
        if let Some(msg) = reply["io"].as_str() {
            return Err(io::Error::other(msg.to_string()));
        }
        Ok(Response {
            status: reply["status"].as_u64().unwrap() as u16,
            headers: Vec::new(),
            content: hex::decode(reply["body"].as_str().unwrap()).unwrap(),
        })
    }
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
    talk: Talk,
}

fn open_talk(path: &PathBuf, replay: &Arc<Replay>) -> Talk {
    let store = Store::open_with_key(path, &[7; 32]).unwrap();
    let tokens = Tokens {
        mid: Some(me().into()),
        auth_token: Some("TOKEN".into()),
        ..Tokens::default()
    };
    let session = Session::new(store, replay.clone(), tokens)
        .unwrap()
        .with_clock(Arc::new(FixedClock));
    Talk::open(session).unwrap()
}

impl Run {
    fn new(case: &Value) -> Self {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("line.db");
        if case["e2ee"].as_bool().unwrap() {
            let keys = &fixture()["keys"];
            let store = Store::open_with_key(&path, &[7; 32]).unwrap();
            store
                .e2ee_keys(me())
                .save(&[KeyPair {
                    key_id: keys["keyId"].as_i64().unwrap(),
                    version: 1,
                    public_key: hex::decode(keys["public"].as_str().unwrap()).unwrap(),
                    private_key: hex::decode(keys["private"].as_str().unwrap()).unwrap(),
                    created_time: 0,
                }])
                .unwrap();
        }
        let replay = Arc::new(Replay::default());
        replay.script.lock().unwrap().extend(
            case["exchanges"]
                .as_array()
                .unwrap()
                .iter()
                .map(|e| e["reply"].clone()),
        );
        let talk = open_talk(&path, &replay);
        Self {
            _dir: dir,
            path,
            replay,
            talk,
        }
    }

    fn store(&self) -> &Store {
        self.talk.session().store()
    }
}

fn s<'a>(a: &'a Value, k: &str) -> &'a str {
    a[k].as_str()
        .unwrap_or_else(|| panic!("{k} missing in {a}"))
}

fn opt(a: &Value, k: &str) -> Option<String> {
    a.get(k).and_then(Value::as_str).map(String::from)
}

fn strs(a: &Value, k: &str) -> Vec<String> {
    a[k].as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

fn refs(v: &[String]) -> Vec<&str> {
    v.iter().map(String::as_str).collect()
}

fn to_json<T: serde::Serialize>(v: T) -> Value {
    serde_json::to_value(v).unwrap()
}

fn run_op(run: &mut Run, op: &str, a: &Value) -> Result<Value, Error> {
    let t = &run.talk;
    let null = Ok(Value::Null);
    match op {
        "restart" => {
            run.talk = open_talk(&run.path, &run.replay);
            null
        }
        "config" => {
            let map: BTreeMap<String, String> = serde_json::from_value(a["map"].clone()).unwrap();
            Ok(t.session()
                .config()
                .apply_configurations(a["revision"].as_i64().unwrap(), &map)?
                .into())
        }
        "e2ee_enable" => {
            t.session()
                .config()
                .set_e2ee_enable(a["value"].as_bool().unwrap())?;
            null
        }
        "media_flow_save" => {
            let f = &a["flows"];
            let flow = MediaFlow {
                image: f["image"].as_i64().unwrap(),
                video: f["video"].as_i64().unwrap(),
                audio: f["audio"].as_i64().unwrap(),
                file: f["file"].as_i64().unwrap(),
                expires_at: a["expires"].as_i64().unwrap(),
            };
            t.session().config().save_media_flow(s(a, "chat"), &flow)?;
            null
        }
        "local_put" => {
            let value = Some(&a["value"]).filter(|v| !v.is_null());
            run.store()
                .local(me())
                .put(s(a, "section"), s(a, "key"), value)?;
            null
        }
        "profile" => {
            run.store()
                .local(me())
                .save_profile(a["value"].as_object().unwrap())?;
            null
        }
        "add_message" => {
            let messages = run.store().messages(me());
            Ok(messages
                .add_message(
                    s(a, "chat"),
                    &a["message"],
                    a["count_unread"].as_bool().unwrap(),
                    true,
                )?
                .into())
        }
        "drop_e2ee" => {
            run.talk.set_e2ee(None);
            null
        }
        "remember_note_actor" => {
            t.remember_note_actor(s(a, "chat"), s(a, "post"), s(a, "actor"));
            null
        }
        "send_message" => {
            let out = Outgoing {
                to: s(a, "to").into(),
                text: opt(a, "text"),
                content_type: a.get("content_type").and_then(Value::as_i64).unwrap_or(0) as i32,
                metadata: a
                    .get("metadata")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default(),
                reply_to: opt(a, "reply_to"),
                require_encrypted: a
                    .get("require_encrypted")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                seq: a.get("seq").and_then(Value::as_i64),
                forward_from: opt(a, "forward_from"),
                ..Outgoing::default()
            };
            t.send_message(&out)
        }
        "get_all_chat_mids" => t.get_all_chat_mids(a["full_sync"].as_bool().unwrap_or(false)),
        "get_user_friend_ids" => t
            .get_user_friend_ids(a["full_sync"].as_bool().unwrap_or(false))
            .map(to_json),
        "get_all_contact_ids" => t.get_all_contact_ids().map(to_json),
        "get_message_boxes" => t.get_message_boxes().map(to_json),
        "get_e2ee_public_keys" => t.get_e2ee_public_keys(),
        "get_server_time" => t.get_server_time().map(to_json),
        "next_local_message_id" => t.next_local_message_id().map(to_json),
        "send_mute_metadata" => Ok(Value::Object(t.send_mute_metadata())),
        "file_extension_whitelist" => Ok(t.file_extension_whitelist().into()),
        "e2ee_send_enabled" => t.e2ee_send_enabled().map(to_json),
        "get_owned_product_summaries" => t.get_owned_product_summaries().map(to_json),
        "get_recent_messages" => t.get_recent_messages(s(a, "chat")).map(to_json),
        "get_message_read_range" => t
            .get_message_read_range(&refs(&strs(a, "chats")))
            .map(to_json),
        "get_contacts" => {
            let reason = a
                .get("sync_reason")
                .and_then(Value::as_i64)
                .map(|r| r as i32);
            t.get_contacts(&refs(&strs(a, "mids")), reason)
                .map(Value::Object)
        }
        "get_chats" => t.get_chats(&refs(&strs(a, "chats"))).map(to_json),
        "send_chat_checked" => t.send_chat_checked(s(a, "chat"), s(a, "id")).map(to_json),
        "unsend_message" => t.unsend_message(s(a, "id")).map(to_json),
        "media_message_flow" => t
            .media_message_flow(s(a, "chat"), a["content_type"].as_i64().unwrap() as i32)
            .map(to_json),
        "v2_media_refusal" => t
            .v2_media_refusal(s(a, "chat"), a["content_type"].as_i64().unwrap() as i32)
            .map(to_json),
        "square_thread" => t.square_thread(s(a, "thread")).map(to_json),
        "square_my_member_mid" => t.square_my_member_mid(s(a, "chat")).map(to_json),
        "react" => t.react(s(a, "id"), a["reaction"].as_str()).map(to_json),
        "react_message" => t
            .react_message(s(a, "chat"), s(a, "id"), a["reaction"].as_str())
            .map(to_json),
        "forward_message" => t.forward_message(s(a, "from"), &a["message"], s(a, "to")),
        "get_chat_room_announcements" => t.get_chat_room_announcements(s(a, "chat")).map(to_json),
        "get_announcements" => t.get_announcements(s(a, "chat")).map(to_json),
        "get_notes" => t.get_notes(s(a, "chat"), a["limit"].as_i64().unwrap()),
        "get_note_comments" => {
            t.get_note_comments(s(a, "chat"), s(a, "post"), a["limit"].as_i64().unwrap())
        }
        "comment_note" => {
            let recall: Vec<RecallInfo> = a
                .get("recall")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(|r| RecallInfo {
                    start: r["start"].as_i64().unwrap(),
                    end: r["end"].as_i64().unwrap(),
                    mid: s(r, "mid").into(),
                })
                .collect();
            t.comment_note(s(a, "chat"), s(a, "post"), s(a, "text"), &recall)
        }
        "group_member_contacts" => t
            .group_member_contacts(&refs(&strs(a, "mids")))
            .map(Value::Object),
        "contacts" => t.contacts(&refs(&strs(a, "mids"))).map(Value::Object),
        "all_contact_ids" => t.all_contact_ids().map(to_json),
        "all_chat_mids" => t
            .all_chat_mids(a["include_invited"].as_bool().unwrap_or(false))
            .map(to_json),
        "groups" => t.groups(&refs(&strs(a, "chats"))).map(Value::Object),
        "read_ranges" => t.read_ranges(s(a, "chat")),
        "compose_mentions" => {
            let parts: Vec<MentionPart> = a["parts"]
                .as_array()
                .unwrap()
                .iter()
                .map(|p| match p {
                    Value::String(text) => MentionPart::Text(text.clone()),
                    p if p["all"].as_bool() == Some(true) => MentionPart::All,
                    p => MentionPart::Mention(s(p, "mid").into()),
                })
                .collect();
            t.compose_mentions(&parts)
                .map(|(text, meta)| json!([text, meta]))
        }
        "mark_read" => t.mark_read(s(a, "chat"), s(a, "id")).map(to_json),
        "store_sent" => {
            t.store_sent(s(a, "chat"), &a["message"]);
            null
        }
        "send_sticker" => {
            let meta = a["meta"].as_object().cloned().unwrap();
            t.send_sticker(
                s(a, "chat"),
                meta,
                a.get("reply_to").and_then(Value::as_str),
            )
        }
        "is_e2ee_chat" => Ok(t.is_e2ee_chat(s(a, "chat")).into()),
        "profile_local" => t.profile().map(Value::Object),
        other => panic!("unknown op {other}"),
    }
}

fn error_json(e: &Error) -> Value {
    let (kind, code, message) = match e {
        Error::Session(se) => match se.native() {
            Some(n) => ("NativeError", n.code.map(Value::from), se.to_string()),
            None => ("SessionError", None, se.to_string()),
        },
        Error::E2ee(E2eeError::Talk(le)) => ("NativeError", le.code.clone(), le.message.clone()),
        Error::E2ee(other) => ("E2EEError", None, other.to_string()),
        Error::Line(le) => ("LineError", le.code.clone(), le.message.clone()),
        Error::Invalid(m) => ("ValueError", None, m.clone()),
        Error::Unsupported(m) => ("NotImplementedError", None, m.clone()),
        Error::MediaFlow(m) => ("MediaFlowError", None, m.clone()),
        Error::EncryptionRequired(m) => ("EncryptionRequired", None, m.clone()),
        Error::Compact(c) => ("CompactError", None, c.to_string()),
        Error::Store(s) => ("StoreError", None, s.to_string()),
    };
    json!({"kind": kind, "code": code, "message": message})
}

fn mask_ruid(url: &str) -> String {
    match url.find("ruid=") {
        Some(i) => {
            let rest = &url[i..];
            let end = rest.find('&').map_or(url.len(), |e| i + e);
            let under = rest
                .find("%5F")
                .or_else(|| rest.find('_'))
                .map(|u| i + u)
                .unwrap_or(end);
            format!("{}{}", &url[..under], &url[end..])
        }
        None => url.to_string(),
    }
}

fn check_exchanges(name: &str, sent: &[Value], want: &[Value]) {
    let methods: Vec<String> = sent
        .iter()
        .map(|r| format!("{}{}", r["path"], r["method"]))
        .collect();
    assert_eq!(sent.len(), want.len(), "{name}: {methods:?}");
    for (i, (got, want)) in sent.iter().zip(want).enumerate() {
        let at = format!("{name} #{i} {} {}", want["method"], want["path"]);
        assert_eq!(got["kind"], want["kind"], "{at}");
        if want["kind"] == "post" {
            assert_eq!(got["path"], want["path"], "{at}");
            assert_eq!(got["method"], want["method"], "{at}");
            let mut headers = want["headers"].as_array().unwrap().clone();
            headers.sort_by_key(|h| h.to_string());
            assert_eq!(got["headers"], Value::Array(headers), "{at}");
        } else {
            assert_eq!(mask_ruid(s(got, "url")), mask_ruid(s(want, "url")), "{at}");
            assert_eq!(got["headers"], want["headers"], "{at}");
        }
        let (g, w) = (s(got, "body"), s(want, "body"));
        if want["random"].as_bool() == Some(true) {
            assert_eq!(g.len(), w.len(), "{at}");
            if want["path"] == "/ECA5" {
                assert_eq!(g[..36], w[..36], "{at}");
            }
        } else {
            assert_eq!(g, w, "{at}");
        }
    }
}

fn check_state(name: &str, run: &Run, want: &Value) {
    let store = run.store();
    let local = store.local(me());
    for section in ["contacts", "squareChats", "squareThreads", "channelTokens"] {
        let got = Value::Object(local.section(section).unwrap());
        assert_eq!(got, want["local"][section], "{name} {section}");
    }
    for (chat, ranges) in want["local"]["readRanges"].as_object().unwrap() {
        assert_eq!(
            &local.read_ranges(chat).unwrap().unwrap().ranges,
            ranges,
            "{name} readRanges"
        );
    }
    let negotiation = want["negotiation"].as_object().unwrap();
    if !negotiation.is_empty() {
        let e2ee = E2ee::load(store.clone(), me()).unwrap();
        for (chat, encrypted) in negotiation {
            let state = e2ee
                .chat_state(chat)
                .unwrap_or_else(|| panic!("{name}: {chat} not negotiated"));
            assert_eq!(
                state.is_some(),
                encrypted.as_bool().unwrap(),
                "{name} negotiation {chat}"
            );
        }
    }
    let config = store.config(me()).unwrap();
    let map: BTreeMap<String, String> = serde_json::from_value(want["configMap"].clone()).unwrap();
    assert_eq!(config.current(), &map, "{name} configMap");
    assert_eq!(
        config.e2ee_enable().unwrap(),
        want["e2eeEnable"].as_bool().unwrap(),
        "{name} e2eeEnable"
    );
    let flows = want["mediaFlow"].as_object().unwrap();
    let chats = ["u", "c"].map(|p| format!("{p}{}", if p == "u" { "b" } else { "d" }.repeat(32)));
    let other = format!("u{}", "c".repeat(32));
    for chat in chats.iter().chain([&other]) {
        let got = config.media_flow(chat, Some(0)).unwrap().map(|f| {
            json!({"image": f.image, "video": f.video, "audio": f.audio, "file": f.file, "expiresAt": f.expires_at})
        });
        assert_eq!(
            got.as_ref(),
            flows.get(chat.as_str()),
            "{name} mediaFlow {chat}"
        );
    }
    let counter = store.counters(me()).get("chatHistoryId").unwrap();
    assert_eq!(
        json!(counter),
        want["chatHistoryId"],
        "{name} chatHistoryId"
    );
    let messages = store.messages(me());
    let mut chats = messages.chats().unwrap();
    chats.sort_by(|a, b| a.chat_id.cmp(&b.chat_id));
    let got: Vec<Value> = chats
        .iter()
        .map(|c| {
            json!({"chat_id": c.chat_id, "message_count": c.message_count,
                   "read_message_count": c.read_message_count, "read_up": c.read_up})
        })
        .collect();
    assert_eq!(Value::Array(got), want["chats"], "{name} chats");
    let mut ids = Map::new();
    let mut reactions = Map::new();
    for chat in &chats {
        let list: Vec<Value> = messages
            .messages(&chat.chat_id, 100, None)
            .unwrap()
            .into_iter()
            .map(|m| m["id"].clone())
            .collect();
        for id in &list {
            let rows = messages.reactions(id.as_str().unwrap()).unwrap();
            if !rows.is_empty() {
                let rows: Vec<Value> = rows
                    .iter()
                    .map(|r| json!({"member_id": r.member_id, "reaction_type": r.reaction_type}))
                    .collect();
                reactions.insert(id.as_str().unwrap().into(), rows.into());
            }
        }
        ids.insert(chat.chat_id.clone(), list.into());
    }
    assert_eq!(Value::Object(ids), want["messages"], "{name} messages");
    assert_eq!(
        Value::Object(reactions),
        want["reactions"],
        "{name} reactions"
    );
}

fn run_case(case: &Value) {
    let name = s(case, "name");
    let mut run = Run::new(case);
    for step in case["steps"].as_array().unwrap() {
        let op = s(step, "op");
        let at = format!("{name} {op} {}", step["args"]);
        match run_op(&mut run, op, &step["args"]) {
            Ok(got) => match step.get("result") {
                Some(want) => assert_eq!(&got, want, "{at}"),
                None => panic!("{at}: expected error {}, got {got}", step["error"]),
            },
            Err(e) => match step.get("error") {
                Some(want) => assert_eq!(error_json(&e), *want, "{at}"),
                None => panic!("{at}: unexpected error {e:?}"),
            },
        }
    }
    let sent = run.replay.sent.lock().unwrap().clone();
    check_exchanges(name, &sent, case["exchanges"].as_array().unwrap());
    check_state(name, &run, &case["state"]);
}

macro_rules! cases {
    ($($name:ident),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let case = fixture()["cases"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .find(|c| c["name"] == stringify!($name))
                    .unwrap();
                run_case(case);
            }
        )*

        #[test]
        fn every_fixture_case_is_run() {
            let names: Vec<&str> = vec![$(stringify!($name)),*];
            for case in fixture()["cases"].as_array().unwrap() {
                assert!(names.contains(&case["name"].as_str().unwrap()), "{}", case["name"]);
            }
        }
    };
}

cases!(
    reads_and_batches,
    send_routing_and_seq,
    text_metadata_rules,
    e2ee_switch,
    e2ee_plain_82_turns_switches_on,
    e2ee_renegotiate_then_plain,
    e2ee_three_failures,
    e2ee_unhandled_codes,
    e2ee_82_without_keys,
    e2ee_group_99_regroup,
    e2ee_group_99_then_100,
    e2ee_group_99_own_key_missing,
    e2ee_plain_98_and_87,
    require_encrypted_media,
    media_flow_cache,
    square_send,
    square_flags_missing,
    square_refusals,
    reactions,
    forward_plain,
    forward_e2ee,
    stickers,
    announcements,
    notes,
    notes_token_refresh,
    note_comments,
    note_comment_create,
    local_reads,
    read_marks_and_store,
);
