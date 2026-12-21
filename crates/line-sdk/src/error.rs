use line_android::media::MediaError;
use line_android::transport::NativeError;
use line_android::{login, push, session, talk, transport};
use line_core::LineError;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum Error {
    #[error("{0}")]
    Value(String),
    #[error("{0}")]
    Lookup(String),
    #[error("{0}")]
    NotImplemented(String),
    #[error("{0}")]
    FileNotFound(String),
    #[error("{0}")]
    Native(NativeError),
    #[error(transparent)]
    Line(#[from] LineError),
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

const SESSION_GONE_CODES: [i64; 3] = [1, 8, 119];

impl Error {
    pub fn kind(&self) -> &'static str {
        match self {
            Self::Value(_) => "ValueError",
            Self::Lookup(_) => "LookupError",
            Self::NotImplemented(_) => "NotImplementedError",
            Self::FileNotFound(_) => "FileNotFoundError",
            Self::Native(_) => "NativeError",
            Self::Line(_) => "LineError",
        }
    }

    pub fn translate(self) -> Self {
        match self {
            Self::Native(e) => Self::Line(translate_native(&e)),
            other => other,
        }
    }

    pub fn need_login(&self) -> bool {
        match self {
            Self::Line(e) => e.need_login,
            Self::Native(e) => translate_native(e).need_login,
            _ => false,
        }
    }

    pub(crate) fn line(message: impl Into<String>) -> Self {
        Self::Line(LineError::new(message))
    }
}

pub fn translate_native(e: &NativeError) -> LineError {
    let code = e.code.map_or_else(|| "None".to_string(), |c| c.to_string());
    let gone = e.code.is_some_and(|c| SESSION_GONE_CODES.contains(&c))
        || matches!(e.status, Some(401 | 403));
    let message = if gone {
        format!("LINE session expired ({}: {code} {})", e.method, e.message)
    } else {
        format!("LINE API error {}: {code} {}", e.method, e.message)
            .trim_end()
            .to_string()
    };
    LineError {
        message,
        code: e.code.map(Into::into),
        need_login: gone,
    }
}

impl From<transport::Error> for Error {
    fn from(e: transport::Error) -> Self {
        match e {
            transport::Error::Native(n) => Self::Native(n),
            other => Self::line(other.to_string()),
        }
    }
}

impl From<session::Error> for Error {
    fn from(e: session::Error) -> Self {
        match e {
            session::Error::Call(t) => t.into(),
            session::Error::RefreshBusy(n) => Self::Native(n),
            session::Error::NotLoggedIn => Self::Line(LineError::not_logged_in()),
            other => Self::line(other.to_string()),
        }
    }
}

impl From<talk::Error> for Error {
    fn from(e: talk::Error) -> Self {
        match e {
            talk::Error::Session(s) => s.into(),
            talk::Error::Line(l) => Self::Line(l),
            talk::Error::Invalid(m) => Self::Value(m),
            talk::Error::Unsupported(m) => Self::NotImplemented(m),
            talk::Error::E2ee(e) => match e.code() {
                Some(code) => Self::Line(LineError::with_code(e.to_string(), code)),
                None => Self::line(e.to_string()),
            },
            other => Self::line(other.to_string()),
        }
    }
}

impl From<MediaError> for Error {
    fn from(e: MediaError) -> Self {
        match e {
            MediaError::Unsupported(m) => Self::NotImplemented(m),
            MediaError::Invalid(m) => Self::Value(m),
            MediaError::NotFound(m) => Self::Lookup(m),
            MediaError::Session(s) => s.into(),
            MediaError::Talk(e) => match e.downcast::<talk::Error>() {
                Ok(t) => (*t).into(),
                Err(e) => Self::line(e.to_string()),
            },
            other => Self::line(other.to_string()),
        }
    }
}

impl From<login::Error> for Error {
    fn from(e: login::Error) -> Self {
        match e {
            login::Error::Transport(t) => t.into(),
            login::Error::NotLoggedIn => Self::Line(LineError::not_logged_in()),
            other => Self::line(other.to_string()),
        }
    }
}

impl From<push::Error> for Error {
    fn from(e: push::Error) -> Self {
        match e {
            push::Error::Talk(t) => t.into(),
            push::Error::Session(s) => s.into(),
            other => Self::line(other.to_string()),
        }
    }
}

impl From<line_store::Error> for Error {
    fn from(e: line_store::Error) -> Self {
        match e {
            line_store::Error::Invalid(m) => Self::Value(m),
            other => Self::line(other.to_string()),
        }
    }
}

impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        Self::line(e.to_string())
    }
}
