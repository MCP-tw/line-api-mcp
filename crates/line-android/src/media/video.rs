use image::DynamicImage;

use super::os::MediaBackend;
use super::{image as img, java, mp4, MediaError};

pub const POLICY_KEY: &str = "function.video.transcoding.policy";
pub const MAX_BYTES: usize = 209_715_200;
pub const AUDIO_MAX_BITRATE: u64 = 96_000;
pub const AUDIO_MAX_SAMPLE_RATE: u32 = 48_000;
pub const AUDIO_MAX_CHANNELS: u32 = 2;
pub const PROFILE: &str = "baseline";
pub const LEVEL: &str = "3.1";
pub const PIXEL_FORMAT: &str = "yuv420p";
pub const DENSITY_ENV: &str = "LINE_ANDROID_DENSITY_DPI";
pub const THUMBNAIL_DP: f64 = 240.0;

pub const V2_OFF: &str = "LINE for Android chose flow V2 for this chat's video, which is not sent: the message needs a \
    preview made at 240dp in pixels, a size that depends on the device's screen density. This client sends no density \
    to LINE and the APK cannot decide it: set LINE_ANDROID_DENSITY_DPI to the presented device's densityDpi to send \
    flow V2 videos, or send it as a file instead.";

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct AudioTrack {
    pub bitrate: Option<u64>,
    pub sample_rate: Option<u32>,
    pub channels: Option<u32>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct VideoInfo {
    pub width: u32,
    pub height: u32,
    pub rotation: u32,
    pub duration_ms: Option<u64>,
    pub bitrate: Option<u64>,
    pub fps: Option<u32>,
    pub audio: Option<AudioTrack>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Policy {
    pub width: i32,
    pub height: i32,
    pub bitrate: i32,
    pub fps: i32,
    pub profile: i32,
    pub level: i32,
    pub iframe_interval: i32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AudioSpec {
    pub bitrate: u64,
    pub sample_rate: Option<u32>,
    pub channels: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TranscodeSpec {
    pub width: u32,
    pub height: u32,
    pub rotation: u32,
    pub fps: Option<u32>,
    pub bitrate: u64,
    pub gop: u32,
    pub keyframe_interval: u32,
    pub audio: Option<AudioSpec>,
}

pub struct Transcoded {
    pub data: Vec<u8>,
    pub spec: TranscodeSpec,
}

fn put(map: &mut Vec<(String, String)>, key: &str, value: String) {
    match map.iter_mut().find(|(k, _)| k == key) {
        Some(slot) => slot.1 = value,
        None => map.push((key.to_string(), value)),
    }
}

fn get<'a>(map: &'a [(String, String)], key: &str) -> Option<&'a str> {
    map.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

pub fn policy_map(raw: Option<&str>) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let Some(raw) = raw.filter(|r| !r.trim().is_empty()) else {
        return out;
    };
    let parts: Vec<&str> = raw.split(',').collect();
    if parts.len() <= 1 {
        return out;
    }
    for part in parts {
        let kv: Vec<&str> = part.split('=').collect();
        if kv.len() > 1 {
            let (k, v) = (kv[0].trim(), kv[1].trim());
            if !k.is_empty() && !v.is_empty() {
                put(&mut out, k, v.to_string());
            }
        }
    }
    if let Some(b) = get(&out, "bitrate") {
        let bps = java::parse_double(b).map_or(0, |d| (d * 1_000_000.0) as i32);
        put(&mut out, "bitrate", bps.to_string());
    }
    if let Some(p) = get(&out, "profile") {
        let code = match p.to_lowercase().as_str() {
            "base" => 1,
            "main" => 2,
            "high" => 8,
            _ => 0,
        };
        put(&mut out, "profile", code.to_string());
    }
    out
}

pub fn policy(raw: Option<&str>) -> Policy {
    let map = policy_map(raw);
    let value = |key: &str, default: i32| {
        get(&map, key)
            .and_then(java::parse_int)
            .filter(|v| *v > 0)
            .unwrap_or(default)
    };
    let (mut width, mut height) = (value("width", 960), value("height", 540));
    if width < 640 || height < 480 {
        (width, height) = (960, 540);
    }
    let profile = value("profile", 1);
    let level = match profile {
        2 => 4096,
        8 => 2048,
        _ => 512,
    };
    Policy {
        width,
        height,
        bitrate: value("bitrate", 1_200_000),
        fps: value("fps", 30),
        profile,
        level,
        iframe_interval: value("ifameinterval", 1),
    }
}

pub fn target_size(w: u32, h: u32, rotation: i32, pw: i32, ph: i32) -> (u32, u32) {
    let (r0, r2) = (w as f32, h as f32);
    let (big, small) = if ph > pw {
        (ph as f32, pw as f32)
    } else {
        (pw as f32, ph as f32)
    };
    let ratio = r0 / r2;
    let mut cap_ratio = big / small;
    let (cap_w, cap_h) = if (ratio > 1.0 && cap_ratio < 1.0) || (ratio < 1.0 && cap_ratio > 1.0) {
        let (cw, ch) = (ph as f32, pw as f32);
        cap_ratio = cw / ch;
        (cw, ch)
    } else {
        (big, small)
    };
    let (mut ow, mut oh) = if r0 > cap_w || r2 > cap_h {
        if ratio > cap_ratio {
            ((cap_w + 0.5) as i32, (cap_w / ratio + 0.5) as i32)
        } else {
            ((ratio * cap_h + 0.5) as i32, (cap_h + 0.5) as i32)
        }
    } else {
        (r0 as i32, r2 as i32)
    };
    ow += ow.rem_euclid(2);
    oh += oh.rem_euclid(2);
    if matches!(rotation.rem_euclid(360), 90 | 270) {
        (ow, oh) = (oh, ow);
    }
    (ow as u32, oh as u32)
}

pub fn transcode_spec(info: &VideoInfo, policy: &Policy) -> TranscodeSpec {
    let (width, height) = target_size(
        info.width,
        info.height,
        info.rotation as i32,
        policy.width,
        policy.height,
    );
    let policy_fps = policy.fps as u32;
    let policy_bitrate = policy.bitrate as u64;
    let bitrate = info
        .bitrate
        .filter(|b| *b > 0)
        .map_or(policy_bitrate, |b| b.min(policy_bitrate));
    let source_fps = info.fps.filter(|f| *f > 0);
    let gop =
        (source_fps.unwrap_or(policy_fps).min(policy_fps) * policy.iframe_interval as u32).max(1);
    let audio = info.audio.as_ref().map(|a| AudioSpec {
        bitrate: a
            .bitrate
            .filter(|b| *b > 0)
            .unwrap_or(AUDIO_MAX_BITRATE)
            .min(AUDIO_MAX_BITRATE),
        sample_rate: a
            .sample_rate
            .filter(|r| *r > 0)
            .map(|r| r.min(AUDIO_MAX_SAMPLE_RATE)),
        channels: a
            .channels
            .filter(|c| *c > 0)
            .map(|c| c.min(AUDIO_MAX_CHANNELS)),
    });
    TranscodeSpec {
        width,
        height,
        rotation: info.rotation,
        fps: source_fps.filter(|f| *f > policy_fps).map(|_| policy_fps),
        bitrate,
        gop,
        keyframe_interval: policy.iframe_interval as u32,
        audio,
    }
}

pub fn probe(data: &[u8], backend: &dyn MediaBackend) -> Result<VideoInfo, MediaError> {
    let no_video = || MediaError::Unsupported("no video track with a size: not a video".into());
    if mp4::boxes(data, 0, data.len()).any(|(k, ..)| &k == b"moov") {
        return mp4::probe(data).ok_or_else(no_video);
    }
    let info = backend.probe(data).map_err(|e| {
        MediaError::Unsupported(format!("the file could not be read as a video: {e}"))
    })?;
    if info.width == 0 || info.height == 0 {
        return Err(no_video());
    }
    Ok(info)
}

pub fn transcode(
    data: &[u8],
    info: &VideoInfo,
    policy: &Policy,
    backend: &dyn MediaBackend,
) -> Result<Transcoded, MediaError> {
    let spec = transcode_spec(info, policy);
    let out = backend.transcode_video(data, &spec)?;
    let out = mp4::faststart(&out).unwrap_or(out);
    if out.len() > MAX_BYTES {
        return Err(MediaError::Unsupported(format!(
            "the transcoded video is {} bytes, over LINE for Android's {MAX_BYTES}-byte limit: the app fails the message",
            out.len()
        )));
    }
    Ok(Transcoded { data: out, spec })
}

pub fn density_dpi() -> Option<u32> {
    std::env::var(DENSITY_ENV)
        .ok()?
        .trim()
        .parse::<i64>()
        .ok()
        .filter(|v| *v > 0)
        .and_then(|v| u32::try_from(v).ok())
}

pub fn dimension_px(dp: f64, dpi: u32) -> u32 {
    let px = (dp * (f64::from(dpi) / 160.0) + 0.5) as u32;
    if px == 0 && dp > 0.0 {
        1
    } else {
        px
    }
}

pub fn frame(
    data: &[u8],
    duration_ms: Option<u64>,
    backend: &dyn MediaBackend,
) -> Result<DynamicImage, MediaError> {
    if let Some(cover) = mp4::cover(data) {
        if let Ok(image) = image::load_from_memory(cover) {
            return Ok(image);
        }
    }
    let at = duration_ms.unwrap_or(0) as f64 / 2000.0;
    backend.frame(data, mp4::sync_frame_seconds(data, at).unwrap_or(at))
}

pub fn thumbnail(
    data: &[u8],
    duration_ms: Option<u64>,
    dpi: u32,
    backend: &dyn MediaBackend,
) -> Result<(Vec<u8>, u32), MediaError> {
    let px = dimension_px(THUMBNAIL_DP, dpi);
    Ok((
        img::video_thumbnail(frame(data, duration_ms, backend)?, px),
        px,
    ))
}
