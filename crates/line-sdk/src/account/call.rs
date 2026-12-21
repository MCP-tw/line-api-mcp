use std::path::PathBuf;

use line_android::call::{self, CallInfo, Media, CALLS, INCOMING_CALLS};
use serde_json::{json, Value};

use super::Account;
use crate::{Error, Result};

const DEFAULT_MAX_SECONDS: u64 = 60;
const MAX_SECONDS: u64 = 3600;

impl From<call::Error> for Error {
    fn from(e: call::Error) -> Self {
        match e {
            call::Error::Session(s) => s.into(),
            call::Error::Io(io) if io.kind() == std::io::ErrorKind::NotFound => {
                Self::FileNotFound(io.to_string())
            }
            call::Error::Audio(m) => Self::Value(m),
            other => Self::line(other.to_string()),
        }
    }
}

fn media(
    audio_file: Option<&str>,
    record_to: Option<&str>,
    max_seconds: Option<u64>,
) -> Result<Media> {
    let audio_file = audio_file.filter(|p| !p.is_empty()).map(PathBuf::from);
    if let Some(path) = &audio_file {
        if !path.is_file() {
            return Err(Error::FileNotFound(format!(
                "audio file not found: {}",
                path.display()
            )));
        }
    }
    Ok(Media {
        audio_file,
        record_to: record_to.filter(|p| !p.is_empty()).map(PathBuf::from),
        max_seconds: max_seconds
            .unwrap_or(DEFAULT_MAX_SECONDS)
            .clamp(1, MAX_SECONDS),
    })
}

fn user_mid(chat_id: &str) -> Result<String> {
    let mid = chat_id.to_ascii_lowercase();
    let valid =
        mid.len() == 33 && mid.starts_with('u') && mid[1..].bytes().all(|b| b.is_ascii_hexdigit());
    if valid {
        Ok(mid)
    } else {
        Err(Error::Value(format!(
            "voice calls need a 1:1 chat (U...), got {chat_id}"
        )))
    }
}

fn info(call: &CallInfo) -> Value {
    serde_json::to_value(call).unwrap_or(Value::Null)
}

impl Account {
    pub fn call_start(
        &self,
        chat_id: &str,
        audio_file: Option<&str>,
        record_to: Option<&str>,
        max_seconds: Option<u64>,
    ) -> Result<Value> {
        let to = user_mid(chat_id)?;
        let media = media(audio_file, record_to, max_seconds)?;
        let call = CALLS.start(self.session(), &to, &media)?;
        Ok(json!({ "call": info(&call) }))
    }

    pub fn call_answer(
        &self,
        call_id: &str,
        audio_file: Option<&str>,
        record_to: Option<&str>,
        max_seconds: Option<u64>,
    ) -> Result<Value> {
        let media = media(audio_file, record_to, max_seconds)?;
        let call = CALLS.answer(self.session(), call_id, &media)?;
        Ok(json!({ "call": info(&call) }))
    }

    pub fn call_decline(&self, call_id: &str) -> Result<Value> {
        CALLS.decline(self.session(), call_id)?;
        Ok(json!({ "declined": call_id }))
    }

    pub fn call_hangup(&self) -> Result<Value> {
        match CALLS.hangup(self.mid()) {
            Some(call) => Ok(json!({ "call": info(&call) })),
            None => Err(Error::Lookup("no call in progress".into())),
        }
    }

    pub fn call_status(&self) -> Result<Value> {
        let ringing: Vec<Value> = INCOMING_CALLS
            .pending(self.mid())
            .iter()
            .map(
                |c| json!({ "call_id": c.call_id, "caller": c.caller, "created_at": c.created_at }),
            )
            .collect();
        Ok(json!({
            "call": CALLS.status(self.mid()).as_ref().map(info),
            "ringing": ringing,
        }))
    }
}
