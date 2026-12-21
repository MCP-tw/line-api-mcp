use line_core::error::LineError;
use serde_json::Value;

use super::client::{MessageRequest, Messenger, Result};
use super::{Media, MediaError};
use crate::talk::{self, MediaForward, Outgoing, Talk};

impl Messenger for Talk {
    fn send_encrypted(&self, r: MessageRequest<'_>) -> Result<Value> {
        let out = Outgoing {
            to: r.to.to_string(),
            content_type: r.content_type,
            metadata: r.metadata.into_iter().map(|(k, v)| (k, v.into())).collect(),
            require_encrypted: true,
            seq: Some(r.seq),
            forward_from: r.forward_from.map(String::from),
            ..Outgoing::default()
        };
        self.send_message(&out)
            .map_err(|e| MediaError::Talk(Box::new(e)))
    }

    fn v2_refusal(&self, to: &str, content_type: i32) -> Option<String> {
        self.v2_media_refusal(to, content_type)
            .unwrap_or_else(|e| Some(e.to_string()))
    }
}

impl MediaForward for Media {
    fn forward(&self, talk: &Talk, message: &Value, to: &str) -> talk::Result<Value> {
        let sent = Media::forward(self, talk, message, to).map_err(|e| match e {
            MediaError::Talk(e) => match e.downcast::<talk::Error>() {
                Ok(e) => *e,
                Err(e) => LineError::new(e.to_string()).into(),
            },
            MediaError::Session(e) => e.into(),
            MediaError::Store(e) => e.into(),
            MediaError::Unsupported(m) => talk::Error::Unsupported(m),
            MediaError::Invalid(m) => talk::Error::Invalid(m),
            MediaError::FlowFailed(m) => talk::Error::MediaFlow(m),
            e => LineError::new(e.to_string()).into(),
        })?;
        Ok(serde_json::to_value(sent).expect("sent media serializes"))
    }
}
