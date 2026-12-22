mod aac;
mod h264;
mod mux;
mod picture;

use std::ops::ControlFlow;

use image::{DynamicImage, RgbImage};
use openh264::formats::YUVSource;

use super::MediaBackend;
use crate::media::mp4::{self, boxes, Stream};
use crate::media::video::{TranscodeSpec, VideoInfo};
use crate::media::MediaError;
use aac::Aac;
use h264::{Packet, H264};
use mux::{Mp4, Track};
use picture::Picture;

const TIMESCALE: u32 = 90_000;
const DEFAULT_FPS: f64 = 30.0;

pub struct System;

fn failed(e: impl std::fmt::Display) -> MediaError {
    MediaError::Failed(e.to_string())
}

fn video(data: &[u8]) -> Result<Stream<'_>, MediaError> {
    mp4::stream(data, b"vide")
        .filter(|s| !s.samples.is_empty())
        .ok_or_else(|| failed("no readable video track"))
}

fn frame_rate(stream: &Stream<'_>) -> f64 {
    let ticks: u64 = stream.samples.iter().map(|s| u64::from(s.duration)).sum();
    if ticks == 0 {
        return DEFAULT_FPS;
    }
    stream.samples.len() as f64 * f64::from(stream.timescale) / ticks as f64
}

struct Frames {
    fps: Option<f64>,
    next: u64,
    times: Vec<u32>,
}

impl Frames {
    fn take(&mut self, seconds: f64) -> bool {
        let time = match self.fps {
            Some(fps) => {
                let slot = (seconds * fps + 1e-6) as u64;
                if slot < self.next {
                    return false;
                }
                self.next = slot + 1;
                slot as f64 / fps
            }
            None => seconds,
        };
        self.times.push(if self.times.is_empty() {
            0
        } else {
            (time * f64::from(TIMESCALE)).round() as u32
        });
        true
    }
}

fn interleave(
    mut out: Mp4,
    video: &[Packet],
    times: &[u32],
    last: u32,
    audio: Option<&Aac>,
) -> Vec<u8> {
    let mut sound = audio.map_or(&[][..], |a| &a.packets);
    let mut sound_time = 0u64;
    let mut push_sound = |out: &mut Mp4, until: u64| {
        let Some(a) = audio else { return };
        while let Some((packet, rest)) = sound
            .split_first()
            .filter(|_| sound_time * u64::from(TIMESCALE) < until * u64::from(a.rate))
        {
            out.push(1, packet, a.frame, true);
            sound_time += u64::from(a.frame);
            sound = rest;
        }
    };
    let mut boundary = 0;
    for (i, packet) in video.iter().enumerate() {
        let time = times[i];
        if time >= boundary {
            boundary = time + TIMESCALE / 2;
            push_sound(&mut out, u64::from(boundary));
        }
        let duration = times.get(i + 1).map_or(last, |next| next - time);
        out.push(0, &packet.data, duration, packet.sync);
    }
    push_sound(&mut out, u64::MAX / u64::from(TIMESCALE));
    out.finish()
}

impl MediaBackend for System {
    fn probe(&self, _: &[u8]) -> Result<VideoInfo, MediaError> {
        Err(MediaError::Unsupported(
            "not an MP4 or QuickTime video".into(),
        ))
    }

    fn transcode_video(&self, data: &[u8], spec: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        let stream = video(data)?;
        let fps = spec.fps.map_or_else(|| frame_rate(&stream), f64::from);
        let mut encoder = H264::new(spec, fps as f32)?;
        let mut frames = Frames {
            fps: spec.fps.map(f64::from),
            next: 0,
            times: Vec::new(),
        };
        let mut packets = Vec::new();
        h264::decode(&stream, 0, |time, yuv| {
            let shown = time >= 0 && stream.length.is_none_or(|l| time < l);
            let seconds = (time + stream.delay) as f64 / f64::from(stream.timescale);
            if shown && frames.take(seconds) {
                let (width, height) = (spec.width as usize, spec.height as usize);
                let picture = Picture::upright(yuv, stream.rotation, width, height);
                packets.push(encoder.encode(&picture)?);
            }
            Ok(ControlFlow::Continue(()))
        })?;
        if packets.is_empty() {
            return Err(failed("no frame could be decoded"));
        }
        let audio = match (&spec.audio, mp4::stream(data, b"soun")) {
            (Some(audio), Some(sound)) => Some(aac::transcode(data, &sound, audio)?),
            _ => None,
        };
        let color = boxes(stream.entry, 78, stream.entry.len())
            .find(|(k, ..)| k == b"colr")
            .map_or(&[][..], |(_, a, b)| &stream.entry[a - 8..b]);
        let size = (spec.width as u16, spec.height as u16);
        let mut tracks = vec![Track::video(
            size,
            TIMESCALE,
            &encoder.configuration(),
            color,
        )];
        tracks.extend(audio.as_ref().map(Track::audio));
        let last = (f64::from(TIMESCALE) / fps).round() as u32;
        Ok(interleave(
            Mp4::new(tracks),
            &packets,
            &frames.times,
            last,
            audio.as_ref(),
        ))
    }

    fn frame(&self, data: &[u8], seconds: f64) -> Result<DynamicImage, MediaError> {
        let stream = video(data)?;
        let target = (seconds * f64::from(stream.timescale)).round() as i64;
        let first = stream
            .samples
            .iter()
            .rposition(|s| s.sync && s.time <= target)
            .unwrap_or(0);
        let mut image = None;
        h264::decode(&stream, first, |time, yuv| {
            if time < target {
                return Ok(ControlFlow::Continue(()));
            }
            let (width, height) = yuv.dimensions();
            let mut rgb = vec![0; yuv.rgb8_len()];
            yuv.write_rgb8(&mut rgb);
            image = RgbImage::from_raw(width as u32, height as u32, rgb);
            Ok(ControlFlow::Break(()))
        })?;
        let image = DynamicImage::ImageRgb8(image.ok_or_else(|| failed("no video frame"))?);
        Ok(match stream.rotation {
            90 => image.rotate90(),
            180 => image.rotate180(),
            270 => image.rotate270(),
            _ => image,
        })
    }
}
