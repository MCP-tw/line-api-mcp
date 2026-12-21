use super::{mp4, MediaError};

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
