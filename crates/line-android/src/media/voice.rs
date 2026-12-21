use super::os::MediaBackend;
use super::video::AudioSpec;
use super::{mp4, MediaError};

pub const MAX_SAMPLE_RATE: u32 = 16_000;
pub const BITRATE: u64 = 16_000;

pub struct Voice {
    pub duration_ms: u64,
    pub data: Vec<u8>,
}

pub fn name(local_id: i64) -> String {
    format!("voice_{local_id}.aac")
}

pub fn prepare(data: &[u8]) -> Result<Voice, MediaError> {
    let duration_ms = mp4::audio_duration_ms(data).ok_or_else(|| {
        MediaError::Unsupported(
            "only MP4 / M4A audio files with sound tracks only and no fragments are sent as voice messages: their \
             duration is computed as Android's MediaPlayer reads it"
                .into(),
        )
    })?;
    let data = mp4::faststart(data).unwrap_or_else(|| data.to_vec());
    Ok(Voice { duration_ms, data })
}

pub fn encode(data: &[u8], backend: &dyn MediaBackend) -> Result<Vec<u8>, MediaError> {
    let source_rate = mp4::audio_format(data).and_then(|(_, a)| a.sample_rate);
    let spec = AudioSpec {
        bitrate: BITRATE,
        sample_rate: Some(source_rate.unwrap_or(MAX_SAMPLE_RATE).min(MAX_SAMPLE_RATE)),
        channels: Some(1),
    };
    backend.transcode_audio(data, &spec)
}
