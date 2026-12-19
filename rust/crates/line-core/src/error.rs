use thiserror::Error;

/// Unified error type across all platforms (mirrors `src/account/backend.py::LineError`).
#[derive(Debug, Clone, Error, PartialEq, Eq)]
#[error("{message}")]
pub struct LineError {
    pub message: String,
    pub code: Option<i64>,
    /// True when the session is gone (invalid token, logged out) and a new login is required.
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

    pub fn with_code(message: impl Into<String>, code: i64) -> Self {
        Self {
            message: message.into(),
            code: Some(code),
            need_login: false,
        }
    }

    pub fn not_logged_in(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            code: None,
            need_login: true,
        }
    }

    pub fn unsupported(feature: &str) -> Self {
        Self::new(format!("{feature} is not supported on this platform"))
    }
}

pub type LineResult<T> = Result<T, LineError>;
