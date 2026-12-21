pub mod audio;
pub mod incoming;
pub mod opus;
pub mod planet;
pub mod route;
pub mod session;
pub mod srtp;

use thiserror::Error;

pub use incoming::INCOMING_CALLS;
pub use route::{IncomingCall, Route};
pub use session::{CallInfo, CallState, Calls, Media, CALLS};

#[derive(Debug, Error)]
pub enum Error {
    #[error("call protocol: {0}")]
    Protocol(String),
    #[error("call ended: {0}")]
    Ended(planet::End),
    #[error("call timed out waiting for {0}")]
    Timeout(&'static str),
    #[error("audio: {0}")]
    Audio(String),
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    Session(#[from] crate::session::Error),
}

impl From<planet::proto::ProtoError> for Error {
    fn from(e: planet::proto::ProtoError) -> Self {
        Self::Protocol(e.to_string())
    }
}
