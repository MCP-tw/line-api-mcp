#[cfg(target_os = "macos")]
mod macos;
#[cfg(any(target_os = "macos", windows))]
mod scratch;
#[cfg(not(any(target_os = "macos", windows)))]
mod unsupported;
#[cfg(windows)]
mod windows;

use image::DynamicImage;

use super::video::{AudioSpec, TranscodeSpec, VideoInfo};
use super::MediaError;

#[cfg(target_os = "macos")]
pub use macos::System;
#[cfg(not(any(target_os = "macos", windows)))]
pub use unsupported::System;
#[cfg(windows)]
pub use windows::System;

pub trait MediaBackend: Sync {
    fn probe(&self, data: &[u8]) -> Result<VideoInfo, MediaError>;
    fn transcode_video(&self, data: &[u8], spec: &TranscodeSpec) -> Result<Vec<u8>, MediaError>;
    fn transcode_audio(&self, data: &[u8], spec: &AudioSpec) -> Result<Vec<u8>, MediaError>;
    fn frame(&self, data: &[u8], seconds: f64) -> Result<DynamicImage, MediaError>;
}

pub fn system() -> &'static dyn MediaBackend {
    &System
}
