mod album;
mod client;
pub mod crypto;
mod download;
pub mod flow;
mod forward;
pub mod image;
pub mod java;
pub mod mime;
pub mod mp4;
pub mod obs;
pub mod os;
pub mod pcm;
mod send;
mod talk;
pub mod video;
pub mod voice;

pub use album::{album_oid, album_params};
pub use client::{Media, MessageRequest, Messenger, Sent};
pub use download::{Downloaded, DOWNLOAD_MAX_BYTES};
pub use send::PreparedImage;

#[derive(Debug, thiserror::Error)]
pub enum MediaError {
    #[error("{0}")]
    Unsupported(String),
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Failed(String),
    #[error("{0}")]
    Denied(String),
    #[error("{0}")]
    NotFound(String),
    #[error("{0}")]
    FlowFailed(String),
    #[error(transparent)]
    Session(#[from] crate::session::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[error(transparent)]
    Talk(Box<dyn std::error::Error + Send + Sync>),
}

impl From<crypto::MediaCryptoError> for MediaError {
    fn from(e: crypto::MediaCryptoError) -> Self {
        Self::Invalid(e.to_string())
    }
}
