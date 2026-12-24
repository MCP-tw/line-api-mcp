use std::io::Read;

use flate2::read::GzDecoder;
use serde_json::{Map, Value};

use super::value::{field, int, is_struct, py_int, py_str, s, text, truthy};
use super::{Error, Result, Talk};
use crate::config::{LegyService, CHANNEL_PATH};
use crate::session;
use crate::transport::{NativeError, READ_TIMEOUT};

pub(super) enum Method<'a> {
    Get,
    Post(Option<&'a Value>),
}

pub(crate) fn urlencode(pairs: &[(&str, &str)]) -> String {
    let quote = |v: &str| {
        v.bytes()
            .map(|b| match b {
                b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                    (b as char).to_string()
                }
                b' ' => "+".into(),
                _ => format!("%{b:02X}"),
            })
            .collect::<String>()
    };
    pairs
        .iter()
        .map(|(k, v)| format!("{}={}", quote(k), quote(v)))
        .collect::<Vec<_>>()
        .join("&")
}

impl Talk {
    pub fn issue_channel_token(&self, channel_id: &str) -> Result<Map<String, Value>> {
        let res =
            self.session
                .call_path(CHANNEL_PATH, "issueChannelToken", &[(1, s(channel_id))])?;
        let Some(res) = res.filter(|r| is_struct(Some(r))) else {
            return Ok(Map::new());
        };
        let res = Some(&res);
        let str_of = |id| text(field(res, id)).unwrap_or_default();
        let mut out = Map::new();
        out.insert("token".into(), str_of(1).into());
        out.insert("obs_token".into(), str_of(2).into());
        out.insert("expiration".into(), int(field(res, 3)).unwrap_or(0).into());
        out.insert("refresh_token".into(), str_of(4).into());
        out.insert("channel_access_token".into(), str_of(5).into());
        Ok(out)
    }

    pub fn get_channel_info(&self, channel_id: &str) -> Result<()> {
        let locale = self.session.rpc().config().locale.clone();
        self.session.call_path(
            CHANNEL_PATH,
            "getChannelInfo",
            &[(2, s(channel_id)), (3, s(locale))],
        )?;
        Ok(())
    }

    pub fn channel_token(&self, channel_id: &str) -> Result<String> {
        let now = self.now_ms();
        let stored = self.local().section("channelTokens")?;
        if let Some(hit) = stored.get(channel_id).and_then(Value::as_object) {
            let token = hit.get("channel_access_token").filter(|t| truthy(t));
            if let Some(token) = token.filter(|_| py_int(hit.get("expiration")) >= now) {
                return Ok(py_str(token));
            }
        }
        let token = self.issue_channel_token(channel_id)?;
        if !stored.contains_key(channel_id) {
            match self.get_channel_info(channel_id) {
                Err(Error::Session(e)) if e.is_request_failure() => {}
                other => other?,
            }
        }
        let access = token
            .get("channel_access_token")
            .map(py_str)
            .unwrap_or_default();
        if !access.is_empty() {
            self.local()
                .put("channelTokens", channel_id, Some(&Value::Object(token)))?;
        }
        Ok(access)
    }

    pub(super) fn legy_api(
        &self,
        op: &str,
        service: LegyService,
        path_and_query: &str,
        method: Method<'_>,
        extra: &[(&str, &str)],
    ) -> Result<Map<String, Value>> {
        let channel_token = self.channel_token(service.channel_id())?;
        let config = self.session.rpc().config();
        let url = format!(
            "{}{}{path_and_query}",
            config.host.trim_end_matches('/'),
            service.prefix()
        );
        let (mid, agent, region) = (
            self.mid().to_string(),
            config.note_user_agent(None),
            self.region_code()?,
        );
        let (access, app, lal) = (
            self.session.access_token(),
            config.app_name(),
            config.lal(None),
        );
        let mut headers: Vec<(&str, &str)> = vec![
            ("x-line-mid", &mid),
            ("user-agent", &agent),
            ("x-line-channeltoken", &channel_token),
            ("x-lsr", &region),
            ("content-type", "application/json; charset=UTF-8"),
            ("accept-encoding", "gzip"),
            ("x-line-bdbtemplateversion", "v1"),
        ];
        headers.extend_from_slice(extra);
        headers.extend([
            ("x-line-access", access.as_str()),
            ("x-line-application", &app),
            ("x-lal", &lal),
            ("x-lpv", "1"),
        ]);
        let resp = match method {
            Method::Get => self.session.rpc().get(&url, &headers),
            Method::Post(body) => {
                let raw = match body {
                    Some(body) => {
                        serde_json::to_vec(body).map_err(|e| Error::Invalid(e.to_string()))?
                    }
                    None => Vec::new(),
                };
                let length = raw.len().to_string();
                headers.push(("content-length", &length));
                self.session
                    .rpc()
                    .post_exact(&url, &raw, &headers, READ_TIMEOUT)
            }
        }
        .map_err(session::Error::from)?;
        let status = i64::from(resp.status);
        if !(200..300).contains(&status) {
            return Err(NativeError::new(
                op,
                Some(status),
                format!("{} API answered HTTP {status}", service.name()),
            )
            .into());
        }
        let mut content = resp.content;
        if content.starts_with(&[0x1f, 0x8b]) {
            let mut plain = Vec::new();
            GzDecoder::new(content.as_slice())
                .read_to_end(&mut plain)
                .map_err(session::Error::from)?;
            content = plain;
        }
        let data: Value =
            serde_json::from_slice(&content).map_err(|e| Error::Invalid(e.to_string()))?;
        let code = data.get("code").map_or(-1, |c| py_int(Some(c)));
        if code != 0 {
            let message = data
                .get("message")
                .filter(|m| truthy(m))
                .map_or_else(|| format!("{} API error {code}", service.name()), py_str);
            return Err(NativeError::new(op, Some(code), message).into());
        }
        Ok(data
            .get("result")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default())
    }
}
