use std::collections::VecDeque;

use serde_json::{Map, Value};

use super::client::{lock, pair, truthy, Result};
use super::crypto::decrypt_media;
use super::obs::{self, AUDIO, FILE, IMAGE, OBS_BASE, OBS_HOST, VIDEO};
use super::{Media, MediaError};
use crate::transport::{split_url, Response};

pub const DOWNLOAD_MAX_BYTES: usize = 100 * 1024 * 1024;
const CACHE_BYTES: usize = 64 * 1024 * 1024;

#[derive(Debug, Clone, PartialEq)]
pub struct Downloaded {
    pub data: Vec<u8>,
    pub mime: Option<String>,
    pub encrypted: bool,
    pub path: String,
    pub cached: bool,
}

#[derive(Default)]
pub(super) struct Cache(VecDeque<((String, Option<String>), Downloaded)>);

impl Cache {
    fn take(&mut self, key: &(String, Option<String>)) -> Option<Downloaded> {
        let pos = self.0.iter().position(|(k, _)| k == key)?;
        let entry = self.0.remove(pos)?;
        let hit = Downloaded {
            cached: true,
            ..entry.1.clone()
        };
        self.0.push_back(entry);
        Some(hit)
    }

    fn remember(&mut self, key: (String, Option<String>), out: &Downloaded) {
        self.0.retain(|(k, _)| *k != key);
        self.0.push_back((key, out.clone()));
        while self.0.iter().map(|(_, v)| v.data.len()).sum::<usize>() > CACHE_BYTES
            && self.0.len() > 1
        {
            self.0.pop_front();
        }
    }
}

fn truthy_str<'a>(meta: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    meta.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
}

fn py_value(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "None".into(),
        Some(Value::Bool(true)) => "True".into(),
        Some(Value::Bool(false)) => "False".into(),
        Some(other) => other.to_string(),
    }
}

impl Media {
    pub fn download(&self, message: &Value, preview: bool, max_bytes: usize) -> Result<Downloaded> {
        let empty = Map::new();
        let meta = message
            .get("contentMetadata")
            .and_then(Value::as_object)
            .unwrap_or(&empty);
        let ct = message.get("contentType");
        let content_type = ct
            .and_then(Value::as_i64)
            .filter(|c| [IMAGE, VIDEO, AUDIO, FILE].contains(&(*c as i32)));
        let Some(content_type) = content_type.map(|c| c as i32) else {
            return Err(MediaError::Invalid(format!(
                "not a media message (contentType {})",
                py_value(ct)
            )));
        };
        if let Some(url) = truthy_str(
            meta,
            if preview {
                "PREVIEW_URL"
            } else {
                "DOWNLOAD_URL"
            },
        ) {
            return self.download_url(url);
        }
        let km = truthy_str(meta, "ENC_KM").map(String::from);
        let still_encrypted = truthy(message.get("chunks")) || truthy(message.get("_e2eeError"));
        if truthy(meta.get("e2eeVersion")) && km.is_none() && still_encrypted {
            return Err(MediaError::Invalid(
                "message is still encrypted; decrypt it first".into(),
            ));
        }
        let id = match message.get("id") {
            Some(Value::String(s)) => s.clone(),
            other => py_value(other),
        };
        let path = obs::media_path(&id, content_type, meta, preview)?;
        let key = (path.clone(), km.clone());
        if let Some(hit) = lock(&self.cache).take(&key) {
            return Ok(hit);
        }
        let (app, ua) = self.identity();
        let mut headers = vec![
            pair("user-agent", ua),
            pair("x-line-application", app),
            pair("x-line-access", self.obs_token()?),
        ];
        if km.is_some() {
            headers.push(pair("x-talk-meta", obs::talk_meta(&id)));
        }
        let url = format!("{OBS_BASE}{path}");
        let r = self.get(&url, &headers)?;
        if r.status == 404 {
            return Err(MediaError::NotFound(
                "media no longer available on the server (expired or deleted)".into(),
            ));
        }
        raise_for_status(&r, &url)?;
        if r.content.len() > max_bytes {
            return Err(MediaError::Invalid(format!(
                "media too large ({} bytes)",
                r.content.len()
            )));
        }
        let data = match &km {
            Some(km) => decrypt_media(&r.content, km, content_type == VIDEO && !preview)
                .map_err(|e| MediaError::Invalid(e.to_string()))?,
            None => r.content.clone(),
        };
        let out = Downloaded {
            data,
            mime: r.header("content-type"),
            encrypted: km.is_some(),
            path,
            cached: false,
        };
        lock(&self.cache).remember(key, &out);
        Ok(out)
    }

    fn download_url(&self, url: &str) -> Result<Downloaded> {
        let (app, ua) = self.identity();
        let host = split_url(url).map(|u| u.host).unwrap_or_default();
        let headers = if host == OBS_HOST {
            vec![
                pair("user-agent", ua),
                pair("x-line-application", app),
                pair("x-line-access", self.obs_token()?),
            ]
        } else {
            vec![pair("user-agent", ua)]
        };
        let r = self.get(url, &headers)?;
        raise_for_status(&r, url)?;
        Ok(Downloaded {
            mime: r.header("content-type"),
            data: r.content,
            encrypted: false,
            path: url.to_string(),
            cached: false,
        })
    }
}

fn raise_for_status(r: &Response, url: &str) -> Result<()> {
    let status = r.status;
    let kind = match status {
        200..=299 => return Ok(()),
        100..=199 => "Informational response",
        300..=399 => "Redirect response",
        400..=499 => "Client error",
        500..=599 => "Server error",
        _ => "Invalid status code",
    };
    let redirect = match r.header("location") {
        Some(location) if matches!(status, 301 | 302 | 303 | 307 | 308) => {
            format!("Redirect location: '{location}'\n")
        }
        _ => String::new(),
    };
    Err(MediaError::Failed(format!(
        "{kind} '{status} {}' for url '{url}'\n{redirect}For more information check: \
         https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/{status}",
        reason(status)
    )))
}

fn reason(status: u16) -> &'static str {
    match status {
        100 => "Continue",
        101 => "Switching Protocols",
        102 => "Processing",
        103 => "Early Hints",
        300 => "Multiple Choices",
        301 => "Moved Permanently",
        302 => "Found",
        303 => "See Other",
        304 => "Not Modified",
        305 => "Use Proxy",
        307 => "Temporary Redirect",
        308 => "Permanent Redirect",
        400 => "Bad Request",
        401 => "Unauthorized",
        402 => "Payment Required",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        406 => "Not Acceptable",
        407 => "Proxy Authentication Required",
        408 => "Request Timeout",
        409 => "Conflict",
        410 => "Gone",
        411 => "Length Required",
        412 => "Precondition Failed",
        413 => "Request Entity Too Large",
        414 => "Request-URI Too Long",
        415 => "Unsupported Media Type",
        416 => "Requested Range Not Satisfiable",
        417 => "Expectation Failed",
        418 => "I'm a teapot",
        421 => "Misdirected Request",
        422 => "Unprocessable Entity",
        423 => "Locked",
        424 => "Failed Dependency",
        425 => "Too Early",
        426 => "Upgrade Required",
        428 => "Precondition Required",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        451 => "Unavailable For Legal Reasons",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        505 => "HTTP Version Not Supported",
        506 => "Variant Also Negotiates",
        507 => "Insufficient Storage",
        508 => "Loop Detected",
        510 => "Not Extended",
        511 => "Network Authentication Required",
        _ => "",
    }
}
