use std::io::{self, Read};
use std::time::Duration;

use flate2::read::MultiGzDecoder;
use line_android::config::AndroidConfig;
use line_android::transport::h2::H2Client;
use line_android::transport::Response;
use serde_json::{Map, Value};

use crate::format::py_str;
use crate::{Error, Result};

pub const HOST: &str = "https://stickershop.line-scdn.net";
const ANIMATED: [&str; 2] = ["A", "AS"];
const TEXT: [&str; 2] = ["T", "CT"];
const TRIES: usize = 3;
const TIMEOUT: Duration = Duration::from_secs(30);

pub trait Http: Send + Sync {
    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response>;
}

impl Http for H2Client {
    fn get(&self, url: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        H2Client::get(self, url, headers, Some(TIMEOUT))
    }
}

fn get(http: &dyn Http, url: &str, user_agent: &str) -> io::Result<Response> {
    let mut r = http.get(url, &request_headers(user_agent))?;
    let gzipped = r
        .header("content-encoding")
        .is_some_and(|v| v.split(',').any(|c| c.trim().eq_ignore_ascii_case("gzip")));
    if gzipped {
        let mut out = Vec::new();
        MultiGzDecoder::new(r.content.as_slice()).read_to_end(&mut out)?;
        r.content = out;
    }
    Ok(r)
}

pub fn client() -> H2Client {
    H2Client::new(Vec::new())
}

#[derive(Debug, Clone, PartialEq)]
pub struct ProductInfo {
    pub stickers: Vec<String>,
    pub title: String,
    pub has_animation: bool,
    pub has_sound: bool,
}

pub fn user_agent(config: &AndroidConfig) -> String {
    format!(
        "Dalvik/2.1.0 (Linux; U; Android {}; {} Build/{})",
        config.os_version, config.model, config.build_id
    )
}

fn meta_str(meta: &Map<String, Value>, key: &str) -> String {
    meta.get(key)
        .filter(|v| crate::format::truthy(Some(v)))
        .map(py_str)
        .unwrap_or_default()
}

fn digits(s: &str) -> bool {
    !s.is_empty() && s.chars().all(|c| c.is_ascii_digit())
}

fn version_path(ver: i64) -> String {
    format!("{}/{}/{}", ver / 1_000_000, ver / 1000, ver % 1000)
}

pub fn sticker_url(meta: &Map<String, Value>) -> Result<(String, bool)> {
    let (pkg, sid) = (meta_str(meta, "STKPKGID"), meta_str(meta, "STKID"));
    if !(digits(&pkg) && digits(&sid)) {
        return Err(Error::Value("not a sticker message".into()));
    }
    let opt = meta_str(meta, "STKOPT").to_uppercase();
    if TEXT.contains(&opt.as_str()) {
        return Err(Error::NotImplemented(
            "text stickers (STKOPT T / CT) are drawn from templates by the app; there is no image to fetch".into(),
        ));
    }
    let animated = ANIMATED.contains(&opt.as_str());
    let ver: i64 = meta_str(meta, "STKVER").trim().parse().unwrap_or(0);
    let hash = meta_str(meta, "STKHASH");
    if !hash.is_empty() {
        let name = if animated {
            "sticker_animation"
        } else {
            "sticker"
        };
        return Ok((
            format!("{HOST}/stickershop/v2/sticker/{sid}/{hash}/android/{name}.png?v={ver}"),
            animated,
        ));
    }
    let folder = if animated { "animation" } else { "stickers" };
    Ok((
        format!(
            "{HOST}/products/{}/{pkg}/android/{folder}/{sid}.png",
            version_path(ver)
        ),
        animated,
    ))
}

pub fn meta_url(package_id: &str, version: i64, sticker_hash: &str) -> Result<String> {
    if !digits(package_id) {
        return Err(Error::Value("package id is not a number".into()));
    }
    if !sticker_hash.is_empty() {
        return Ok(format!("{HOST}/stickershop/v2/product/{package_id}/{sticker_hash}/android/productInfo.meta?v={version}"));
    }
    Ok(format!(
        "{HOST}/products/{}/{package_id}/android/productInfo.meta",
        version_path(version)
    ))
}

fn request_headers(user_agent: &str) -> [(&'static str, &str); 3] {
    [
        ("accept", "*/*"),
        ("accept-encoding", "gzip"),
        ("user-agent", user_agent),
    ]
}

pub fn fetch_product_info(
    http: &dyn Http,
    config: &AndroidConfig,
    package_id: &str,
    version: i64,
    sticker_hash: &str,
) -> Result<ProductInfo> {
    let url = meta_url(package_id, version, sticker_hash)?;
    let ua = config.user_agent();
    let r = get(http, &url, &ua)
        .map_err(|_| Error::Lookup("package info not available (HTTPError)".into()))?;
    if !(200..300).contains(&r.status) {
        return Err(Error::Lookup(format!(
            "package info not available (HTTP {})",
            r.status
        )));
    }
    let unreadable = || Error::Lookup("package info not readable".into());
    let doc: Value = serde_json::from_slice(&r.content).map_err(|_| unreadable())?;
    let doc = doc.as_object().ok_or_else(unreadable)?;
    let mut stickers = Vec::new();
    match doc.get("stickers") {
        Some(Value::Array(items)) => {
            for x in items {
                stickers.push(py_str(
                    x.as_object()
                        .and_then(|x| x.get("id"))
                        .ok_or_else(unreadable)?,
                ));
            }
        }
        Some(v) if crate::format::truthy(Some(v)) => return Err(unreadable()),
        _ => {}
    }
    let title = match doc.get("title") {
        Some(Value::Object(t)) if !t.is_empty() => t
            .get(&config.locale)
            .filter(|v| crate::format::truthy(Some(v)))
            .or_else(|| t.values().next())
            .cloned(),
        other => other.cloned(),
    };
    Ok(ProductInfo {
        stickers,
        title: title
            .and_then(|t| t.as_str().map(String::from))
            .unwrap_or_default(),
        has_animation: crate::format::truthy(doc.get("hasAnimation")),
        has_sound: crate::format::truthy(doc.get("hasSound")),
    })
}

pub fn fetch(
    http: &dyn Http,
    config: &AndroidConfig,
    meta: &Map<String, Value>,
) -> Result<(Vec<u8>, bool)> {
    let (url, animated) = sticker_url(meta)?;
    let ua = user_agent(config);
    let mut last = String::new();
    for _ in 0..TRIES {
        match get(http, &url, &ua) {
            Ok(r) if r.status == 200 && !r.content.is_empty() => return Ok((r.content, animated)),
            Ok(r) => {
                last = format!("HTTP {}", r.status);
                if matches!(r.status, 403 | 404) {
                    break;
                }
            }
            Err(_) => last = "HTTPError".into(),
        }
    }
    Err(Error::Lookup(format!(
        "sticker image not available ({last})"
    )))
}
