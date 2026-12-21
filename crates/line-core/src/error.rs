use serde_json::Value;
use thiserror::Error;

#[derive(Debug, Clone, Error, PartialEq)]
#[error("{message}")]
pub struct LineError {
    pub message: String,
    pub code: Option<Value>,
    pub need_login: bool,
}

impl LineError {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            code: None,
            need_login: false,
        }
    }

    pub fn with_code(message: impl Into<String>, code: impl Into<Value>) -> Self {
        Self {
            code: Some(code.into()),
            ..Self::new(message)
        }
    }

    pub fn not_logged_in() -> Self {
        Self {
            need_login: true,
            ..Self::new("Not logged in")
        }
    }
}

pub type Result<T, E = LineError> = std::result::Result<T, E>;
