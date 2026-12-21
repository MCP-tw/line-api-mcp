use image::DynamicImage;

use super::MediaBackend;
use crate::media::video::{AudioSpec, TranscodeSpec, VideoInfo};
use crate::media::MediaError;

pub struct System;

fn unsupported() -> MediaError {
    MediaError::Unsupported(
        "video and audio transcoding uses the macOS or Windows media frameworks and is not available on this \
         system: send the video as a file instead"
            .into(),
    )
}

impl MediaBackend for System {
    fn probe(&self, _: &[u8]) -> Result<VideoInfo, MediaError> {
        Err(unsupported())
    }

    fn transcode_video(&self, _: &[u8], _: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        Err(unsupported())
    }

    fn transcode_audio(&self, _: &[u8], _: &AudioSpec) -> Result<Vec<u8>, MediaError> {
        Err(unsupported())
    }

    fn frame(&self, _: &[u8], _: f64) -> Result<DynamicImage, MediaError> {
        Err(unsupported())
    }
}
