use crate::config::{AndroidConfig, AndroidTabletDevice, NOTE_PREFIX};
use line_core::{Device, LineError, LineResult, Transport};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub fn note_headers(
    config: &AndroidConfig,
    device: &AndroidTabletDevice,
    mid: &str,
    access_token: &str,
    channel_token: &str,
    region_code: &str,
) -> BTreeMap<String, String> {
    let mut h = BTreeMap::new();
    h.insert("x-line-mid".to_string(), mid.to_string());
    h.insert("user-agent".to_string(), config.note_user_agent(&config.locale));
    h.insert("x-line-channeltoken".to_string(), channel_token.to_string());
    h.insert("x-lsr".to_string(), region_code.to_string());
    h.insert(
        "content-type".to_string(),
        "application/json; charset=UTF-8".to_string(),
    );
    h.insert("accept-encoding".to_string(), "gzip".to_string());
    h.insert("x-line-bdbtemplateversion".to_string(), "v1".to_string());
    h.insert("x-line-access".to_string(), access_token.to_string());
    h.insert("x-line-application".to_string(), device.app_name());
    h.insert("x-lal".to_string(), config.lal(&config.locale));
    h.insert("x-lpv".to_string(), "1".to_string());
    h
}

pub fn parse_note_envelope(body: &[u8]) -> LineResult<Value> {
    let data: Value = serde_json::from_slice(body).map_err(|e| LineError::new(e.to_string()))?;
    let code = data.get("code").and_then(|v| v.as_i64()).unwrap_or(-1);
    if code != 0 {
        let msg = data
            .get("message")
            .and_then(|v| v.as_str())
            .unwrap_or("note API error");
        return Err(LineError::with_code(msg.to_string(), code));
    }
    Ok(data.get("result").cloned().unwrap_or(Value::Object(Default::default())))
}

pub fn get_group_notes<T: Transport>(
    transport: &T,
    config: &AndroidConfig,
    device: &AndroidTabletDevice,
    mid: &str,
    access_token: &str,
    channel_token: &str,
    region_code: &str,
    chat_id: &str,
    limit: usize,
) -> LineResult<Value> {
    let path = format!("{NOTE_PREFIX}/api/v57/post/list.json?homeId={chat_id}&postLimit={limit}");
    let headers = note_headers(config, device, mid, access_token, channel_token, region_code);
    let resp = transport.get(&path, &headers, Some(access_token))?;
    if resp.status >= 400 {
        return Err(LineError::with_code(
            format!("note API HTTP {}", resp.status),
            resp.status as i64,
        ));
    }
    parse_note_envelope(&resp.body)
}

pub fn get_group_note_comments<T: Transport>(
    transport: &T,
    config: &AndroidConfig,
    device: &AndroidTabletDevice,
    mid: &str,
    access_token: &str,
    channel_token: &str,
    region_code: &str,
    chat_id: &str,
    post_id: &str,
    limit: usize,
) -> LineResult<Value> {
    let path = format!(
        "{NOTE_PREFIX}/api/v57/comment/getList.json?homeId={chat_id}&contentId={post_id}&limit={limit}"
    );
    let headers = note_headers(config, device, mid, access_token, channel_token, region_code);
    let resp = transport.get(&path, &headers, Some(access_token))?;
    if resp.status >= 400 {
        return Err(LineError::with_code(
            format!("note API HTTP {}", resp.status),
            resp.status as i64,
        ));
    }
    parse_note_envelope(&resp.body)
}

pub fn comment_group_note<T: Transport>(
    transport: &T,
    config: &AndroidConfig,
    device: &AndroidTabletDevice,
    mid: &str,
    access_token: &str,
    channel_token: &str,
    region_code: &str,
    chat_id: &str,
    post_id: &str,
    text: &str,
) -> LineResult<Value> {
    let path = format!("{NOTE_PREFIX}/api/v57/comment/create.json");
    let body = json!({
        "homeId": chat_id,
        "contentId": post_id,
        "commentText": text,
    });
    let raw = serde_json::to_vec(&body).map_err(|e| LineError::new(e.to_string()))?;
    let mut headers = note_headers(config, device, mid, access_token, channel_token, region_code);
    headers.insert("content-length".to_string(), raw.len().to_string());
    let resp = transport.post(&path, &raw, &headers, Some(access_token))?;
    if resp.status >= 400 {
        return Err(LineError::with_code(
            format!("note API HTTP {}", resp.status),
            resp.status as i64,
        ));
    }
    parse_note_envelope(&resp.body)
}
