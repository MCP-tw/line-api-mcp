use std::collections::VecDeque;
use std::io::{self, ErrorKind, Read};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use flate2::read::GzDecoder;
use line_android::call::planet::proto::{decode, varint, Pb};
use line_android::config::AndroidConfig;
use line_android::push::fcm::{Device, Google, PushSignals, Receiver, Token};
use line_android::push::{Error, Result};
use line_android::session;
use line_android::transport::wire::Wire;
use line_android::transport::{self, Response};
use line_store::Store;
use serde_json::{json, Value};

const NOW: i64 = 1_700_000_000_000;
const LOGIN: &str = "u1:1";
const WEEK_MS: i64 = 7 * 24 * 60 * 60 * 1000;
const LOGIN_OK: u8 = 3;
const DATA: u8 = 8;

struct Request {
    url: String,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Request {
    fn header(&self, name: &str) -> &str {
        let found = self.headers.iter().find(|(k, _)| k == name);
        found.map_or("", |(_, v)| v)
    }

    fn unzipped(&self) -> Vec<u8> {
        let mut out = Vec::new();
        GzDecoder::new(&self.body[..])
            .read_to_end(&mut out)
            .unwrap();
        out
    }
}

type Reply = (u16, Vec<u8>);

#[derive(Clone, Default)]
struct Script {
    requests: Arc<Mutex<Vec<Request>>>,
    replies: Arc<Mutex<VecDeque<Reply>>>,
    frames: Arc<Mutex<VecDeque<Vec<u8>>>>,
    sent: Arc<Mutex<Vec<u8>>>,
}

impl Wire for Script {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        let frame = self.frames.lock().unwrap().pop_front();
        let frame = frame.ok_or(ErrorKind::UnexpectedEof)?;
        if frame.is_empty() {
            return Err(ErrorKind::WouldBlock.into());
        }
        buf[..frame.len()].copy_from_slice(&frame);
        Ok(frame.len())
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        self.sent.lock().unwrap().extend_from_slice(data);
        Ok(())
    }

    fn close(&self) {}
}

impl Script {
    fn reply(&self, status: u16, body: impl Into<Vec<u8>>) -> &Self {
        self.replies
            .lock()
            .unwrap()
            .push_back((status, body.into()));
        self
    }

    fn frame(&self, bytes: Vec<u8>) -> &Self {
        self.frames.lock().unwrap().push_back(bytes);
        self
    }

    fn google(&self) -> Google {
        let (http, wire) = (self.clone(), self.clone());
        Google {
            api_key: "api-key".into(),
            post: Arc::new(move |url, headers, body| {
                http.requests.lock().unwrap().push(Request {
                    url: url.into(),
                    headers: headers
                        .iter()
                        .map(|(k, v)| (k.to_string(), v.to_string()))
                        .collect(),
                    body: body.to_vec(),
                });
                let (status, content) = http.replies.lock().unwrap().pop_front().unwrap();
                Ok(Response {
                    status,
                    headers: Vec::new(),
                    content,
                })
            }),
            dial: Arc::new(move || Ok(Box::new(wire.clone()))),
        }
    }

    fn urls(&self) -> Vec<String> {
        let requests = self.requests.lock().unwrap();
        requests.iter().map(|r| r.url.clone()).collect()
    }

    fn frames_sent(&self) -> Vec<(u8, Vec<u8>)> {
        let sent = self.sent.lock().unwrap();
        assert_eq!(sent[0], 41);
        let (mut rest, mut out) = (&sent[1..], Vec::new());
        while let Some((&tag, tail)) = rest.split_first() {
            let digits = tail.iter().position(|b| b & 0x80 == 0).unwrap() + 1;
            let size = tail[..digits]
                .iter()
                .rev()
                .fold(0, |n, b| n * 128 + usize::from(b & 0x7f));
            out.push((tag, tail[digits..digits + size].to_vec()));
            rest = &tail[digits + size..];
        }
        out
    }
}

struct Run {
    result: Result<()>,
    uploads: Vec<String>,
    connected: usize,
    pushed: usize,
}

fn run(script: &Script, store: &Store, config: &AndroidConfig) -> Run {
    run_with(script, store, config, |_| Ok(()))
}

fn run_with(
    script: &Script,
    store: &Store,
    config: &AndroidConfig,
    upload: impl Fn(&str) -> session::Result<()>,
) -> Run {
    let uploads = Mutex::new(Vec::new());
    let (connected, pushed) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
    let (c, p) = (connected.clone(), pushed.clone());
    let signals = PushSignals {
        check: Arc::new(|| Ok(())),
        connected: Arc::new(move || {
            c.fetch_add(1, Ordering::SeqCst);
        }),
        pushed: Arc::new(move || {
            p.fetch_add(1, Ordering::SeqCst);
        }),
    };
    let result = Receiver {
        google: &script.google(),
        store,
        config,
        login: LOGIN,
        upload: &|token| {
            uploads.lock().unwrap().push(token.to_string());
            upload(token)
        },
        now_ms: &|| NOW,
    }
    .run(&signals);
    Run {
        result,
        uploads: uploads.into_inner().unwrap(),
        connected: connected.load(Ordering::SeqCst),
        pushed: pushed.load(Ordering::SeqCst),
    }
}

fn frame(tag: u8, body: Vec<u8>) -> Vec<u8> {
    let mut out = vec![tag];
    varint(&mut out, body.len() as u64);
    out.extend(body);
    out
}

fn open(dir: &tempfile::TempDir) -> Store {
    Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap()
}

fn saved(store: &Store) -> Option<Device> {
    let value = store.device().push_registration().unwrap()?;
    Some(serde_json::from_str(&value).unwrap())
}

fn registered(created_ms: i64) -> Device {
    Device {
        android_id: 11,
        security_token: 22,
        installation: Some(serde_json::from_value(installation()).unwrap()),
        token: Some(Token {
            value: "push-token".into(),
            app_version: AndroidConfig::default().app_version,
            created_ms,
            uploaded_for: Some(LOGIN.into()),
        }),
        received: Vec::new(),
    }
}

fn save(store: &Store, device: &Device) {
    let value = serde_json::to_string(device).unwrap();
    store.device().set_push_registration(Some(&value)).unwrap();
}

fn installation() -> Value {
    json!({"fid": "fid-1", "refresh_token": "refresh-1"})
}

fn new_installation() -> Vec<u8> {
    json!({"fid": "fid-1", "refreshToken": "refresh-1", "authToken": {"token": "auth-1"}})
        .to_string()
        .into_bytes()
}

fn checkin_reply() -> Vec<u8> {
    let mut out = Vec::new();
    for (tag, value) in [(0x39u8, 11u64), (0x41, 22)] {
        out.push(tag);
        out.extend(value.to_le_bytes());
    }
    out
}

fn eof(result: &Result<()>) -> bool {
    matches!(result, Err(Error::Talk(transport::Error::Io(e))) if e.kind() == ErrorKind::UnexpectedEof)
}

#[test]
fn registers_as_the_configured_tablet_then_receives() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(&dir);
    let config = AndroidConfig {
        model: "SM-X810".into(),
        ..AndroidConfig::default()
    };
    let script = Script::default();
    script
        .reply(200, checkin_reply())
        .reply(200, new_installation())
        .reply(200, "token=push-token");
    let push = Pb::new().str(3, "4586549225").str(9, "id-1").build();
    let mut bytes = vec![41];
    bytes.extend(frame(LOGIN_OK, Pb::new().str(1, "x").build()));
    bytes.extend(frame(DATA, push));
    let (head, tail) = bytes.split_at(6);
    script
        .frame(head.to_vec())
        .frame(Vec::new())
        .frame(tail.to_vec())
        .frame(frame(0, Vec::new()));

    let out = run(&script, &store, &config);
    assert!(eof(&out.result), "{:?}", out.result);
    assert_eq!(out.uploads, ["push-token"]);
    assert_eq!((out.connected, out.pushed), (1, 1));

    let requests = script.requests.lock().unwrap();
    let body = requests[0].unzipped();
    let checkin = decode(&body).unwrap();
    assert_eq!(checkin.str(6).as_deref(), Some(config.locale.as_str()));
    let body = String::from_utf8(requests[2].body.clone()).unwrap();
    for part in [
        "X-appid=fid-1",
        "device=11",
        "X-app_ver_name=26.20.0",
        "X-osv=34",
    ] {
        assert!(body.contains(part), "{part}");
    }
    assert_eq!(requests[2].header("Authorization"), "AidLogin 11:22");
    assert_eq!(
        requests[2].header("User-Agent"),
        "Android-GCM/1.5 (gts9pwifi UP1A.231005.007)"
    );
    assert_eq!(requests[1].header("User-Agent"), config.dalvik_user_agent());
    assert_eq!(requests[1].header("x-goog-api-key"), "api-key");

    let sent = script.frames_sent();
    assert_eq!(sent.iter().map(|f| f.0).collect::<Vec<_>>(), [2, 1]);
    let login = decode(&sent[0].1).unwrap();
    assert_eq!(login.str(3).as_deref(), Some("11"));
    assert_eq!(login.str(5).as_deref(), Some("22"));
    assert_eq!(login.str(6).as_deref(), Some("android-b"));
    assert_eq!(decode(&sent[1].1).unwrap().uint(2), Some(3));

    let device = saved(&store).unwrap();
    assert_eq!(device.received, ["id-1"]);
    assert!(device.token.unwrap().uploaded_for.is_some());
}

#[test]
fn a_saved_token_is_reused_and_pushes_are_acknowledged() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(&dir);
    let mut device = registered(NOW - WEEK_MS + 1);
    device.received = vec!["id-1".into(), "id-2".into()];
    save(&store, &device);
    let script = Script::default();
    script.frame([vec![41], frame(LOGIN_OK, Vec::new())].concat());
    let out = run(&script, &store, &AndroidConfig::default());
    assert!(eof(&out.result));
    assert!(out.uploads.is_empty() && script.urls().is_empty());
    let login = &script.frames_sent()[0].1;
    let has = |id: &[u8]| login.windows(id.len()).any(|w| w == id);
    assert!(has(b"id-1") && has(b"id-2"));
    assert!(saved(&store).unwrap().received.is_empty());
}

#[test]
fn an_old_token_is_renewed_and_uploaded_only_when_it_changed() {
    for (answer, uploads) in [("token=push-token", 0), ("token=other", 1)] {
        let dir = tempfile::tempdir().unwrap();
        let store = open(&dir);
        save(&store, &registered(NOW - WEEK_MS));
        let script = Script::default();
        script
            .reply(200, json!({"token": "auth-2"}).to_string())
            .reply(200, answer);
        let out = run(&script, &store, &AndroidConfig::default());
        assert!(eof(&out.result));
        assert_eq!(out.uploads.len(), uploads, "{answer}");
        assert!(script.urls()[0].ends_with("/fid-1/authTokens:generate"));
        assert_eq!(saved(&store).unwrap().token.unwrap().created_ms, NOW);
    }
}

#[test]
fn a_deleted_installation_is_created_again() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(&dir);
    save(&store, &registered(0));
    let script = Script::default();
    script
        .reply(404, "")
        .reply(200, new_installation())
        .reply(200, "token=push-token");
    assert!(eof(&run(&script, &store, &AndroidConfig::default()).result));
    assert!(script.urls()[1].ends_with("/installations"));
}

#[test]
fn a_failed_upload_is_tried_again() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(&dir);
    let mut device = registered(NOW);
    device.token.as_mut().unwrap().uploaded_for = None;
    save(&store, &device);
    let config = AndroidConfig::default();
    let failed = run_with(&Script::default(), &store, &config, |_| {
        Err(io::Error::other("offline").into())
    });
    assert!(failed.result.is_err() && failed.connected == 0);
    let again = run(&Script::default(), &store, &config);
    assert_eq!(again.uploads, ["push-token"]);
    assert!(run(&Script::default(), &store, &config).uploads.is_empty());
}

#[test]
fn another_login_uploads_the_saved_token_again() {
    let dir = tempfile::tempdir().unwrap();
    let store = open(&dir);
    let mut device = registered(NOW);
    device.token.as_mut().unwrap().uploaded_for = Some("u1:0".into());
    save(&store, &device);
    let out = run(&Script::default(), &store, &AndroidConfig::default());
    assert_eq!(out.uploads, ["push-token"]);
    let token = saved(&store).unwrap().token.unwrap();
    assert_eq!(token.uploaded_for.as_deref(), Some(LOGIN));
}

#[test]
fn only_an_unauthorized_device_registers_from_the_start() {
    for (code, kept) in [(401, false), (503, true)] {
        let dir = tempfile::tempdir().unwrap();
        let store = open(&dir);
        save(&store, &registered(NOW));
        let script = Script::default();
        let error = Pb::new().uint(1, code).build();
        let rejected = Pb::new().bytes(3, &error).build();
        script.frame([vec![41], frame(LOGIN_OK, rejected)].concat());
        let out = run(&script, &store, &AndroidConfig::default());
        assert!(out.result.is_err() && out.connected == 0);
        assert_eq!(saved(&store).is_some(), kept, "{code}");
    }
}
