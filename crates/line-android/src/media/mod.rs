pub mod crypto;
pub mod image;
pub mod java;
pub mod mime;
pub mod mp4;
pub mod obs;
pub mod os;
pub mod video;
pub mod voice;

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum MediaError {
    #[error("{0}")]
    Unsupported(String),
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Failed(String),
}
