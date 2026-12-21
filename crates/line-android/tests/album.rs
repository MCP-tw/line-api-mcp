mod common;

use std::collections::VecDeque;
use std::io::{self, Cursor};
use std::sync::{Arc, Mutex};

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use chrono::{Local, TimeZone};
use common::{legy_headers, Account, Reply, NOW};
use line_android::config::AndroidConfig;
use line_android::media::{album_oid, Media};
use line_android::talk::AlbumPhoto;
use line_android::transport::http1::Http1Client;
use line_android::transport::wire::Wire;
use md5::{Digest, Md5};
use serde_json::{json, Value};

const GROUP: &str = "c0123456789abcdef0123456789abcdef";
const ALBUM: &str = "1375220249";
const BASE: &str = "https://legy.line-apps.com/ext/album/api/v6";

fn account(replies: Vec<Reply>) -> Account {
    let a = Account::new(replies);
    a.seed_channels(&[ALBUM]);
    a
}

fn headers(body: Option<&str>) -> Vec<(String, String)> {
    let mut h = legy_headers(ALBUM, &[("x-line-chat-id", GROUP)]);
    if let Some(body) = body {
        h.push(("content-length".into(), body.len().to_string()));
    }
    h
}

#[test]
fn list_albums_and_photos_like_linejs() {
    let a = account(vec![
        Reply::ok(json!({"albums": [{"albumId": "7", "chatId": GROUP, "title": "trip"}]})),
        Reply::ok(json!({"photos": []})),
        Reply::ok(json!({"photos": []})),
    ]);
    let talk = a.talk();
    let albums = talk.list_albums(None).unwrap();
    assert_eq!(albums["albums"][0]["title"], "trip");
    talk.list_album_photos(GROUP, "7", None).unwrap();
    talk.list_album_photos(GROUP, "7", Some("next 1")).unwrap();
    let sent = a.rpc.sent();
    let base = "https://legy.line-apps.com/ext/album";
    assert_eq!(sent[0].kind, "post");
    assert!(sent[0].body.is_empty());
    assert_eq!(
        sent[0].target,
        format!("{base}/moa/v2/albums?cursor=&orderBy=createTimeDesc&include=")
    );
    let mut list = legy_headers(ALBUM, &[("accept", "application/json")]);
    list.push(("content-length".into(), "0".into()));
    assert_eq!(sent[0].headers, list);
    assert_eq!(
        sent[1].target,
        format!("{base}/api/v6/albums/7/photos?cursor=&pageSize=100&orderBy=createTimeDesc&include=all&filterType=")
    );
    let mut photos = legy_headers(
        ALBUM,
        &[("accept", "application/json"), ("x-line-chat-id", GROUP)],
    );
    photos.push(("content-length".into(), "0".into()));
    assert_eq!(sent[1].headers, photos);
    assert!(sent[2].target.contains("cursor=next+1&pageSize=100"));
}

#[test]
fn download_album_photo_like_linejs() {
    let a = account(vec![Reply::Http(200, Vec::new(), b"JPG".to_vec())]);
    let data = a
        .talk()
        .download_album_photo(GROUP, "9", "abc.25121719", false)
        .unwrap();
    assert_eq!(data, b"JPG");
    let sent = &a.rpc.sent()[0];
    let config = AndroidConfig::default();
    assert_eq!(sent.kind, "post");
    assert_eq!(
        sent.target,
        "https://legy.line-apps.com/oa/r/album/a/abc.25121719"
    );
    let want: Vec<(String, String)> = [
        ("accept", "application/x-thrift".to_string()),
        ("user-agent", config.user_agent()),
        ("x-line-application", config.app_name()),
        ("content-type", "application/x-thrift".into()),
        ("x-lal", config.lal(None)),
        ("x-lpv", "1".into()),
        ("x-lhm", "GET".into()),
        ("accept-encoding", "gzip".into()),
        ("x-line-access", "TOKEN".into()),
        ("x-line-channeltoken", format!("CT-{ALBUM}")),
        ("x-line-album", "9".into()),
        ("x-line-mid", GROUP.into()),
        ("content-length", "0".into()),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_string(), v))
    .collect();
    assert_eq!(sent.headers, want);
    assert!(a
        .talk()
        .download_album_photo(GROUP, "9", "..", false)
        .is_err());
}

#[test]
fn create_rename_delete() {
    let a = account(vec![
        Reply::ok(json!({"id": 9})),
        Reply::ok(json!({})),
        Reply::ok(json!({})),
    ]);
    let talk = a.talk();
    assert_eq!(talk.create_album(GROUP, "trip").unwrap()["id"], 9);
    talk.rename_album(GROUP, "9", "trip 2").unwrap();
    talk.delete_album(GROUP, "9").unwrap();
    let sent = a.rpc.sent();
    let bodies = [r#"{"title":"trip"}"#, r#"{"title":"trip 2"}"#, "{}"];
    let urls = [
        format!("{BASE}/albums/create?modifyDuplicateTitle=false"),
        format!("{BASE}/albums/9/update"),
        format!("{BASE}/albums/9/delete"),
    ];
    for ((s, body), url) in sent.iter().zip(bodies).zip(urls) {
        assert_eq!(s.kind, "post");
        assert_eq!(s.target, url);
        assert_eq!(String::from_utf8(s.body.clone()).unwrap(), body);
        assert_eq!(s.headers, headers(Some(body)));
    }
}

#[test]
fn add_photos_body() {
    let a = account(vec![Reply::ok(json!({}))]);
    let photo = AlbumPhoto {
        oid: "abc.25121719".into(),
        sid: "a".into(),
        resource_type: "IMAGE".into(),
        width: 640,
        height: 480,
        duration_ms: 0,
    };
    a.talk().add_album_photos(GROUP, "9", &[photo]).unwrap();
    let sent = &a.rpc.sent()[0];
    let body = r#"{"photos":[{"obsResourceId":{"svc":"album","sid":"a","oid":"abc.25121719"},"resourceType":"IMAGE","height":480,"width":640,"durationMillis":0}]}"#;
    assert_eq!(sent.target, format!("{BASE}/albums/9/photos/create"));
    assert_eq!(String::from_utf8(sent.body.clone()).unwrap(), body);
}

#[test]
fn album_ids_are_checked() {
    let a = account(Vec::new());
    let talk = a.talk();
    assert!(talk.rename_album(GROUP, "..", "x").is_err());
    assert!(talk.list_album_photos("", "7", None).is_err());
    assert!(a.rpc.sent().is_empty());
}

#[test]
fn oid_matches_apk() {
    let md5 = |s: &str| hex::encode(Md5::digest(s.as_bytes()));
    let at = Local.timestamp_opt(NOW as i64, 0).unwrap();
    let seed = format!(
        "{}{}.0",
        md5("0123456789abcdef"),
        at.format("%Y-%m-%d %H:%M:%S")
    );
    assert_eq!(
        album_oid("0123456789abcdef", NOW),
        format!("{}.25121719", md5(&seed))
    );
    let half = album_oid("0123456789abcdef", NOW + 0.25);
    let seed = format!(
        "{}{}.25",
        md5("0123456789abcdef"),
        at.format("%Y-%m-%d %H:%M:%S")
    );
    assert_eq!(half, format!("{}.25121719", md5(&seed)));
}

struct Obs {
    sent: Arc<Mutex<Vec<Vec<u8>>>>,
    replies: Arc<Mutex<VecDeque<Vec<u8>>>>,
    pending: Mutex<VecDeque<u8>>,
}

impl Wire for Obs {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        let mut pending = self.pending.lock().unwrap();
        let n = buf.len().min(pending.len());
        for (slot, byte) in buf.iter_mut().zip(pending.drain(..n)) {
            *slot = byte;
        }
        Ok(n)
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        self.sent.lock().unwrap().push(data.to_vec());
        let reply = self.replies.lock().unwrap().pop_front().unwrap();
        self.pending.lock().unwrap().extend(reply);
        Ok(())
    }

    fn close(&self) {}
}

type Requests = Arc<Mutex<Vec<Vec<u8>>>>;

fn media(a: &Account, replies: Vec<Vec<u8>>) -> (Media, Requests) {
    let sent: Requests = Arc::default();
    let replies = Arc::new(Mutex::new(VecDeque::from(replies)));
    let (s, r) = (sent.clone(), replies.clone());
    let http = Http1Client::with_connector(Box::new(move |_, _, _| {
        Ok(Box::new(Obs {
            sent: s.clone(),
            replies: r.clone(),
            pending: Mutex::default(),
        }) as Box<dyn Wire>)
    }));
    let media = Media::new(Arc::new(a.session()))
        .with_http(http)
        .with_clock(Arc::new(common::FixedClock));
    (media, sent)
}

fn split(request: &[u8]) -> (String, Vec<(String, String)>, Vec<u8>) {
    let end = request.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
    let head = String::from_utf8(request[..end].to_vec()).unwrap();
    let mut lines = head.split("\r\n");
    let start = lines.next().unwrap().to_string();
    let headers = lines
        .map(|l| {
            let (k, v) = l.split_once(": ").unwrap();
            (k.to_string(), v.to_string())
        })
        .collect();
    (start, headers, request[end + 4..].to_vec())
}

fn png(width: u32, height: u32) -> Vec<u8> {
    let img = image::RgbImage::from_pixel(width, height, image::Rgb([200, 30, 30]));
    let mut out = Cursor::new(Vec::new());
    img.write_to(&mut out, image::ImageFormat::Png).unwrap();
    out.into_inner()
}

#[test]
fn upload_album_photo() {
    let a = account(Vec::new());
    let android_id = a.store.device().android_id().unwrap();
    let (media, sent) = media(
        &a,
        vec![b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\n\r\n".to_vec()],
    );
    let photo = media
        .upload_album_photo(GROUP, "9", "CT-album", "trip.png", &png(2000, 1000))
        .unwrap();
    let oid = album_oid(&android_id, NOW);
    assert_eq!(
        photo,
        AlbumPhoto {
            oid: oid.clone(),
            sid: "a".into(),
            resource_type: "IMAGE".into(),
            width: 1810,
            height: 905,
            duration_ms: 0,
        }
    );
    let (start, headers, body) = split(&sent.lock().unwrap()[0]);
    assert_eq!(start, format!("POST /r/album/a/{oid} HTTP/1.1"));
    let config = AndroidConfig::default();
    let names: Vec<&str> = headers.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(
        names,
        [
            "Host",
            "x-obs-params",
            "content-type",
            "accept",
            "connection",
            "cache-control",
            "x-lal",
            "x-line-channeltoken",
            "x-line-mid",
            "x-line-album",
            "x-line-access",
            "x-line-application",
            "user-agent",
            "Content-Length",
        ]
    );
    let value = |k: &str| headers.iter().find(|(n, _)| n == k).unwrap().1.clone();
    assert_eq!(value("x-line-channeltoken"), "CT-album");
    assert_eq!(value("x-line-mid"), GROUP);
    assert_eq!(value("x-line-album"), "9");
    assert_eq!(value("user-agent"), config.note_user_agent(None));
    assert_eq!(value("content-type"), "image/jpeg");
    let params: Value =
        serde_json::from_slice(&BASE64.decode(value("x-obs-params")).unwrap()).unwrap();
    assert_eq!(
        params,
        json!({
            "ver": "1.0", "name": "trip.png", "quality": "70", "type": "IMAGE", "oid": oid,
            "range": format!("bytes 0-{}/{}", body.len() - 1, body.len()),
        })
    );
    assert_eq!(&body[..2], [0xff, 0xd8]);
}
