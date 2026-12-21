use std::collections::{BTreeMap, VecDeque};
use std::io;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use image::DynamicImage;
use line_android::config::AndroidConfig;
use line_android::media::os::MediaBackend;
use line_android::media::video::{AudioSpec, TranscodeSpec, VideoInfo};
use line_android::media::{video, Media, MediaError, MessageRequest, Messenger, PreparedImage};
use line_android::session::{Clock, Params, RefreshRequired, Rpc, Session};
use line_android::talk::Talk;
use line_android::transport::http1::Http1Client;
use line_android::transport::wire::Wire;
use line_android::transport::{self, unwrap_result, Response};
use line_core::thrift::{compact, ThriftValue};
use line_store::{MediaFlow, ObsTable, Store, Tokens};
use serde_json::{json, Map, Value};
use tempfile::TempDir;

fn fixture() -> &'static Value {
    static DATA: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    DATA.get_or_init(|| {
        let path = format!(
            "{}/../../fixtures/media_flow.json",
            env!("CARGO_MANIFEST_DIR")
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    })
}

fn media_file(name: &str) -> Vec<u8> {
    std::fs::read(format!(
        "{}/../../fixtures/media/{name}",
        env!("CARGO_MANIFEST_DIR")
    ))
    .unwrap()
}

fn b64(v: &Value) -> Vec<u8> {
    BASE64.decode(v.as_str().unwrap()).unwrap()
}

fn me() -> &'static str {
    fixture()["me"].as_str().unwrap()
}

struct Shared {
    case: String,
    events: Mutex<VecDeque<Value>>,
    refusal: Option<String>,
    config: AndroidConfig,
}

impl Shared {
    fn next(&self, kind: &str) -> Value {
        let ev = self
            .events
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| panic!("{}: unexpected {kind}", self.case));
        assert_eq!(ev["kind"], kind, "{}: event order", self.case);
        ev
    }
}

#[derive(Clone)]
struct Fake(Arc<Shared>);

impl Rpc for Fake {
    fn config(&self) -> &AndroidConfig {
        &self.0.config
    }

    fn call(
        &self,
        path: &str,
        method: &str,
        params: &Params,
        _: &[(&str, &str)],
        _: Option<Duration>,
    ) -> transport::Result<Option<ThriftValue>> {
        let ev = self.0.next("rpc");
        assert_eq!(
            (ev["path"].as_str().unwrap(), ev["method"].as_str().unwrap()),
            (path, method),
            "{}",
            self.0.case
        );
        assert_eq!(
            hex::encode(compact::write_request(method, params, 1)),
            ev["body"],
            "{}: {method}",
            self.0.case
        );
        let body = hex::decode(ev["reply"].as_str().unwrap()).unwrap();
        Ok(unwrap_result(
            method,
            compact::read_response(&body).unwrap(),
        )?)
    }

    fn call_raw(
        &self,
        _: &str,
        _: &[u8],
        method: &str,
        _: &[(&str, &str)],
    ) -> transport::Result<Vec<u8>> {
        panic!("unexpected raw call {method}")
    }

    fn on_refresh_required(&self, _: RefreshRequired) {}

    fn post_exact(
        &self,
        url: &str,
        body: &[u8],
        headers: &[(&str, &str)],
        timeout: Duration,
    ) -> io::Result<Response> {
        let ev = self.0.next("copy");
        let case = &self.0.case;
        assert_eq!(
            format!("https://legy.line-apps.com{}", ev["path"].as_str().unwrap()),
            url,
            "{case}"
        );
        let sent: Vec<Value> = headers.iter().map(|(k, v)| json!([k, v])).collect();
        assert_eq!(Value::Array(sent), ev["headers"], "{case}: copy headers");
        assert_eq!(
            ev["body"].as_str().unwrap().as_bytes(),
            body,
            "{case}: copy body"
        );
        assert_eq!(
            ev["timeout"].as_f64().unwrap(),
            timeout.as_secs_f64(),
            "{case}"
        );
        Ok(Response {
            status: ev["reply"]["status"].as_u64().unwrap() as u16,
            headers: pairs(&ev["reply"]["headers"]),
            content: Vec::new(),
        })
    }
}

impl Messenger for Fake {
    fn send_encrypted(&self, r: MessageRequest<'_>) -> Result<Value, MediaError> {
        let ev = self.0.next("send");
        let case = &self.0.case;
        assert_eq!(ev["to"], r.to, "{case}");
        assert_eq!(ev["content_type"], r.content_type, "{case}");
        assert_eq!(
            Value::Array(r.metadata.iter().map(|(k, v)| json!([k, v])).collect()),
            ev["metadata"],
            "{case}: metadata"
        );
        assert_eq!(ev["seq"], r.seq, "{case}");
        assert_eq!(ev["forward_from"].as_str(), r.forward_from, "{case}");
        Ok(ev["reply"].clone())
    }

    fn v2_refusal(&self, _: &str, _: i32) -> Option<String> {
        self.0.refusal.clone()
    }
}

fn pairs(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            (
                p[0].as_str().unwrap().to_string(),
                p[1].as_str().unwrap().to_string(),
            )
        })
        .collect()
}

struct ObsWire {
    shared: Arc<Shared>,
    scheme: String,
    host: String,
    pending: Mutex<VecDeque<u8>>,
}

fn obs_params(value: &str) -> Map<String, Value> {
    let mut params: Map<String, Value> =
        serde_json::from_slice(&BASE64.decode(value).unwrap()).unwrap();
    params.remove("range");
    params
}

impl Wire for ObsWire {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        let mut pending = self.pending.lock().unwrap();
        let n = buf.len().min(pending.len());
        for (slot, byte) in buf.iter_mut().zip(pending.drain(..n)) {
            *slot = byte;
        }
        Ok(n)
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        let ev = self.shared.next("obs");
        let case = &self.shared.case;
        let split = data.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
        let head = String::from_utf8(data[..split].to_vec()).unwrap();
        let body = &data[split + 4..];
        let mut lines = head.split("\r\n");
        let start: Vec<&str> = lines.next().unwrap().split(' ').collect();
        let headers: Vec<(String, String)> = lines
            .map(|l| {
                let (k, v) = l.split_once(": ").unwrap();
                (k.to_string(), v.to_string())
            })
            .collect();
        assert_eq!(ev["method"], start[0], "{case}");
        assert_eq!(
            ev["url"].as_str().unwrap(),
            format!("{}://{}{}", self.scheme, self.host, start[1]),
            "{case}"
        );
        let want = pairs(&ev["headers"]);
        let loose = case.starts_with("video") && start[1].ends_with("__ud-preview");
        if loose {
            assert_eq!(want.len(), headers.len(), "{case}");
            for ((wk, wv), (k, v)) in want.iter().zip(&headers) {
                assert_eq!(wk, k, "{case}");
                match k.as_str() {
                    "x-obs-params" => assert_eq!(obs_params(wv), obs_params(v), "{case}"),
                    "Content-Length" => assert_eq!(v, &body.len().to_string(), "{case}"),
                    _ => assert_eq!(wv, v, "{case}: {k}"),
                }
            }
        } else {
            assert_eq!(want, headers, "{case}: {}", start[1]);
            assert_eq!(b64(&ev["body"]), body, "{case}: body of {}", start[1]);
        }
        let reply = &ev["reply"];
        let content = b64(&reply["body"]);
        let mut raw = format!("HTTP/1.1 {} X\r\n", reply["status"]);
        for (k, v) in pairs(&reply["headers"]) {
            raw.push_str(&format!("{k}: {v}\r\n"));
        }
        raw.push_str(&format!("content-length: {}\r\n\r\n", content.len()));
        let mut pending = self.pending.lock().unwrap();
        pending.extend(raw.into_bytes());
        pending.extend(content);
        Ok(())
    }

    fn close(&self) {}
}

struct TestClock(Mutex<f64>);

impl Clock for TestClock {
    fn now(&self) -> f64 {
        *self.0.lock().unwrap()
    }

    fn sleep(&self, _: f64) {}

    fn uniform(&self, low: f64, _: f64) -> f64 {
        low
    }
}

struct Backend;

impl MediaBackend for Backend {
    fn probe(&self, _: &[u8]) -> Result<VideoInfo, MediaError> {
        Err(MediaError::Unsupported("probe".into()))
    }

    fn transcode_video(&self, _: &[u8], _: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        Ok(b64(&fixture()["transcoded"]))
    }

    fn transcode_audio(&self, _: &[u8], _: &AudioSpec) -> Result<Vec<u8>, MediaError> {
        Err(MediaError::Unsupported("audio".into()))
    }

    fn frame(&self, _: &[u8], _: f64) -> Result<DynamicImage, MediaError> {
        Ok(image::load_from_memory(&media_file("frame_1920x1080.png")).unwrap())
    }
}

static BACKEND: Backend = Backend;

fn error_kind(e: &MediaError) -> &'static str {
    match e {
        MediaError::Unsupported(_) => "MediaUnsupported",
        MediaError::Invalid(_) => "ValueError",
        MediaError::Failed(_) => "RuntimeError",
        MediaError::Denied(_) => "PermissionError",
        MediaError::NotFound(_) => "FileNotFoundError",
        MediaError::FlowFailed(_) => "MediaFlowError",
        MediaError::Talk(_) => "LineError",
        other => panic!("unexpected error {other:?}"),
    }
}

fn without_nulls(v: &Value) -> Value {
    match v {
        Value::Object(m) => Value::Object(
            m.iter()
                .filter(|(_, x)| !x.is_null())
                .map(|(k, x)| (k.clone(), without_nulls(x)))
                .collect(),
        ),
        Value::Array(a) => Value::Array(a.iter().map(without_nulls).collect()),
        other => other.clone(),
    }
}

fn prepared(call: &Value) -> Option<Vec<PreparedImage>> {
    let items = call.get("prepared")?.as_array()?;
    Some(
        items
            .iter()
            .map(|p| PreparedImage {
                source: b64(&p["source"]),
                body: b64(&p["body"]),
                thumb: b64(&p["thumb"]),
            })
            .collect(),
    )
}

fn run_call(media: &Media, talk: &Fake, client: &Talk, call: &Value) -> Result<Value, MediaError> {
    let to = call["to"].as_str().unwrap_or_default();
    let original = call["original"].as_bool().unwrap_or(true);
    if let Some(images) = prepared(call) {
        if original {
            for image in &images {
                assert_eq!(
                    PreparedImage::new(&image.source, true).unwrap().body,
                    image.body,
                    "original body"
                );
            }
        }
        return Ok(match call["op"].as_str().unwrap() {
            "images" => {
                serde_json::to_value(media.send_prepared_images(talk, to, &images, original)?)
                    .unwrap()
            }
            _ => serde_json::to_value(media.send_prepared_image(talk, to, &images[0], original)?)
                .unwrap(),
        });
    }
    match call["op"].as_str().unwrap() {
        "send" => {
            let data = match call["file"].as_str() {
                Some(f) => media_file(f),
                None => b64(&call["data"]),
            };
            let name = call["name"]
                .as_str()
                .or(call["file"].as_str())
                .unwrap_or_default();
            let sent = media.send(
                talk,
                to,
                &data,
                name,
                original,
                call["as_file"].as_bool().unwrap_or(false),
            )?;
            Ok(serde_json::to_value(sent).unwrap())
        }
        "images" => {
            let items: Vec<Vec<u8>> = call["files"]
                .as_array()
                .unwrap()
                .iter()
                .map(|f| media_file(f.as_str().unwrap()))
                .collect();
            Ok(serde_json::to_value(media.send_images(talk, to, &items, original)?).unwrap())
        }
        "download" => {
            let max = call["max_bytes"]
                .as_u64()
                .map_or(line_android::media::DOWNLOAD_MAX_BYTES, |m| m as usize);
            let d = media.download(
                &call["message"],
                call["preview"].as_bool().unwrap_or(false),
                max,
            )?;
            let mut out = json!({"data": BASE64.encode(&d.data), "mime": d.mime, "encrypted": d.encrypted, "path": d.path});
            if d.cached {
                out["cached"] = true.into();
            }
            Ok(out)
        }
        "forward" => Ok(serde_json::to_value(media.forward(talk, &call["message"], to)?).unwrap()),
        "talk_forward" => client
            .forward_message(call["from"].as_str().unwrap(), &call["message"], to)
            .map_err(|e| MediaError::Talk(Box::new(e))),
        op => panic!("op {op}"),
    }
}

fn table(name: &str) -> ObsTable {
    if name == ObsTable::ObsId.name() {
        ObsTable::ObsId
    } else {
        ObsTable::Encryption
    }
}

fn flow_row(v: &Value) -> MediaFlow {
    MediaFlow {
        image: v["image"].as_i64().unwrap(),
        video: v["video"].as_i64().unwrap(),
        audio: v["audio"].as_i64().unwrap(),
        file: v["file"].as_i64().unwrap(),
        expires_at: v["expiresAt"].as_i64().unwrap_or(0),
    }
}

fn run_case(c: &Value) {
    let name = c["name"].as_str().unwrap().to_string();
    let setup = &c["setup"];
    let dir = TempDir::new().unwrap();
    let store = Store::open_with_key(dir.path().join("line.db"), &[7; 32]).unwrap();
    let config: BTreeMap<String, String> = serde_json::from_value(setup["config"].clone()).unwrap();
    store
        .config(me())
        .unwrap()
        .apply_configurations(1, &config)
        .unwrap();
    for entry in setup["obs_cache"].as_array().unwrap() {
        let row = entry[1].as_object().unwrap();
        store
            .config(me())
            .unwrap()
            .obs_cache_put(table(entry[0].as_str().unwrap()), row)
            .unwrap();
    }
    for entry in setup["media_flow"].as_array().unwrap() {
        let row = MediaFlow {
            expires_at: entry[2].as_i64().unwrap(),
            ..flow_row(&entry[1])
        };
        store
            .config(me())
            .unwrap()
            .save_media_flow(entry[0].as_str().unwrap(), &row)
            .unwrap();
    }
    match setup["density"].as_u64() {
        Some(dpi) => std::env::set_var(video::DENSITY_ENV, dpi.to_string()),
        None => std::env::remove_var(video::DENSITY_ENV),
    }
    let shared = Arc::new(Shared {
        case: name.clone(),
        events: Mutex::new(c["events"].as_array().unwrap().iter().cloned().collect()),
        refusal: setup["refusal"].as_str().map(String::from),
        config: AndroidConfig::default(),
    });
    let fake = Fake(shared.clone());
    let clock = Arc::new(TestClock(Mutex::new(fixture()["now"].as_f64().unwrap())));
    let tokens = Tokens {
        mid: Some(me().into()),
        auth_token: Some("TOKEN".into()),
        ..Tokens::default()
    };
    let session = Session::new(store.clone(), Arc::new(fake.clone()), tokens.clone())
        .unwrap()
        .with_clock(clock.clone());
    let talk_session = Session::new(store.clone(), Arc::new(fake.clone()), tokens)
        .unwrap()
        .with_clock(clock.clone());
    let wire_shared = shared.clone();
    let http = Http1Client::with_connector(Box::new(move |scheme, host, _| {
        Ok(Box::new(ObsWire {
            shared: wire_shared.clone(),
            scheme: scheme.to_string(),
            host: host.to_string(),
            pending: Mutex::new(VecDeque::new()),
        }) as Box<dyn Wire>)
    }));
    let counter = Mutex::new(0u8);
    let media = Arc::new(
        Media::new(Arc::new(session))
            .with_http(http)
            .with_backend(&BACKEND)
            .with_clock(clock.clone())
            .with_random(move |buf| {
                let mut n = counter.lock().unwrap();
                for b in buf {
                    *b = *n;
                    *n = n.wrapping_add(1);
                }
            }),
    );
    let mut client = Talk::new(talk_session, None);
    client.set_media_forward(media.clone());
    for (call, want) in c["calls"]
        .as_array()
        .unwrap()
        .iter()
        .zip(c["results"].as_array().unwrap())
    {
        if let Some(now) = call["now"].as_f64() {
            *clock.0.lock().unwrap() = now;
        }
        match run_call(&media, &fake, &client, call) {
            Ok(got) => {
                let ok = want
                    .get("ok")
                    .unwrap_or_else(|| panic!("{name}: expected error {want}, got {got}"));
                assert_eq!(without_nulls(&got), without_nulls(ok), "{name}");
            }
            Err(e) => {
                let text = match want["error"].as_str() {
                    Some("@V2_OFF") => video::V2_OFF,
                    Some(t) => t,
                    None => panic!("{name}: unexpected error {e}"),
                };
                assert_eq!(e.to_string(), text, "{name}");
                let kind = match want["type"].as_str().unwrap() {
                    "HTTPStatusError" => "RuntimeError",
                    other => other,
                };
                assert_eq!(error_kind(&e), kind, "{name}");
            }
        }
    }
    assert!(
        shared.events.lock().unwrap().is_empty(),
        "{name}: requests not sent"
    );
    let config = store.config(me()).unwrap();
    for (tbl, rows) in c["after"]["obs_cache"].as_object().unwrap() {
        for row in rows.as_object().unwrap().values() {
            let found = config
                .obs_cache_find(
                    table(tbl),
                    row["sampled_data_hash"].as_str().unwrap(),
                    row["file_hash"].as_str().unwrap(),
                )
                .unwrap();
            assert_eq!(found.as_ref(), row.as_object(), "{name}: {tbl}");
        }
    }
    let after = c["after"]["media_flow"].as_object().unwrap();
    let chats = setup["media_flow"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| e[0].as_str().unwrap().to_string())
        .chain(after.keys().cloned());
    for chat in chats {
        let got = config.media_flow(&chat, Some(0)).unwrap();
        assert_eq!(
            got,
            after.get(&chat).map(flow_row),
            "{name}: media flow {chat}"
        );
    }
}

#[test]
fn flows_match_python() {
    for c in fixture()["cases"].as_array().unwrap() {
        run_case(c);
    }
}
