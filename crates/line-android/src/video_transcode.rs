use crate::media_crypto::MAX_VIDEO_BYTES;
use line_core::{LineError, LineResult};
use std::path::Path;
use std::process::Command;

#[derive(Debug, Clone)]
pub struct TranscodePolicy {
    pub max_width: u32,
    pub max_height: u32,
    pub bitrate_bps: u64,
    pub fps: u32,
}

impl Default for TranscodePolicy {
    fn default() -> Self {
        Self {
            max_width: 960,
            max_height: 540,
            bitrate_bps: 1_200_000,
            fps: 30,
        }
    }
}

pub fn ffmpeg_available() -> bool {
    Command::new("ffmpeg")
        .arg("-version")
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false)
}

pub fn build_ffmpeg_args(input: &Path, output: &Path, policy: &TranscodePolicy) -> Vec<String> {
    let scale = format!(
        "scale='min({},iw)':'min({},ih)':force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
        policy.max_width, policy.max_height
    );
    vec![
        "-y".to_string(),
        "-i".to_string(),
        input.to_string_lossy().into_owned(),
        "-c:v".to_string(),
        "libx264".to_string(),
        "-profile:v".to_string(),
        "baseline".to_string(),
        "-level".to_string(),
        "3.1".to_string(),
        "-vf".to_string(),
        scale,
        "-r".to_string(),
        policy.fps.to_string(),
        "-b:v".to_string(),
        policy.bitrate_bps.to_string(),
        "-g".to_string(),
        policy.fps.to_string(),
        "-c:a".to_string(),
        "aac".to_string(),
        "-b:a".to_string(),
        "96k".to_string(),
        "-ar".to_string(),
        "48000".to_string(),
        "-ac".to_string(),
        "2".to_string(),
        "-movflags".to_string(),
        "+faststart".to_string(),
        output.to_string_lossy().into_owned(),
    ]
}

pub fn transcode_video(input: &Path, output: &Path, policy: &TranscodePolicy) -> LineResult<u64> {
    if !ffmpeg_available() {
        return Err(LineError::new("ffmpeg is required for video transcoding"));
    }
    let args = build_ffmpeg_args(input, output, policy);
    let status = Command::new("ffmpeg")
        .args(&args)
        .status()
        .map_err(|e| LineError::new(e.to_string()))?;
    if !status.success() {
        return Err(LineError::new(format!("ffmpeg exited with {status}")));
    }
    let size = std::fs::metadata(output)
        .map_err(|e| LineError::new(e.to_string()))?
        .len();
    if size as usize > MAX_VIDEO_BYTES {
        return Err(LineError::new(format!(
            "transcoded video exceeds limit: {size} > {MAX_VIDEO_BYTES}"
        )));
    }
    Ok(size)
}
