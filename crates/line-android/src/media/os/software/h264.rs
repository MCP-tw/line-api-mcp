use std::ops::ControlFlow;

use openh264::decoder::{DecodeOptions, DecodedYUV, Decoder, Flush};
use openh264::encoder::{
    BitRate, Encoder, EncoderConfig, FrameRate, IntraFramePeriod, Level, Profile, RateControlMode,
};
use openh264::OpenH264API;

use super::failed;
use super::picture::Picture;
use crate::media::mp4::{boxes, Stream};
use crate::media::video::TranscodeSpec;
use crate::media::MediaError;

const START_CODE: [u8; 4] = [0, 0, 0, 1];
const NAL_IDR: u8 = 5;
const NAL_SPS: u8 = 7;
const NAL_PPS: u8 = 8;

fn unit<'a>(d: &mut &'a [u8], width: usize) -> Option<&'a [u8]> {
    let (size, rest) = d.split_at_checked(width)?;
    let size = size.iter().fold(0, |n, b| (n << 8) | usize::from(*b));
    let (unit, rest) = rest.split_at_checked(size)?;
    *d = rest;
    Some(unit)
}

fn annex_b(mut d: &[u8], width: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(d.len() + 16);
    while let Some(nal) = unit(&mut d, width) {
        out.extend(START_CODE);
        out.extend(nal);
    }
    out
}

fn configuration(entry: &[u8]) -> Option<(usize, Vec<u8>)> {
    let (_, a, b) = boxes(entry, 78, entry.len()).find(|(k, ..)| k == b"avcC")?;
    let (head, mut rest) = entry[a..b].split_at_checked(5)?;
    let mut parameters = Vec::new();
    for mask in [0x1f, 0xff] {
        let (count, sets) = rest.split_first()?;
        rest = sets;
        for _ in 0..count & mask {
            parameters.extend(START_CODE);
            parameters.extend(unit(&mut rest, 2)?);
        }
    }
    Some((usize::from(head[4] & 3) + 1, parameters))
}

pub fn decode(
    stream: &Stream<'_>,
    first: usize,
    mut each: impl FnMut(i64, &DecodedYUV<'_>) -> Result<ControlFlow<()>, MediaError>,
) -> Result<(), MediaError> {
    let (width, parameters) = matches!(&stream.codec, b"avc1" | b"avc3")
        .then(|| configuration(stream.entry))
        .flatten()
        .ok_or_else(|| {
            MediaError::Unsupported(format!(
                "only H.264 videos can be converted on this system, not {}: send the video as a file instead",
                String::from_utf8_lossy(&stream.codec)
            ))
        })?;
    let samples = &stream.samples[first..];
    let mut times: Vec<i64> = samples.iter().map(|s| s.time).collect();
    times.sort_unstable();
    let mut times = times.into_iter();
    let mut decoder = Decoder::new().map_err(failed)?;
    let options = || DecodeOptions::new().flush_after_decode(Flush::NoFlush);
    decoder
        .decode_with_options(&parameters, options())
        .map_err(failed)?;
    for sample in samples {
        let packet = annex_b(sample.data, width);
        let frame = decoder
            .decode_with_options(&packet, options())
            .map_err(failed)?;
        if let Some(frame) = frame {
            if let Some(time) = times.next() {
                if each(time, &frame)?.is_break() {
                    return Ok(());
                }
            }
        }
    }
    for (frame, time) in decoder.flush_remaining().map_err(failed)?.iter().zip(times) {
        if each(time, frame)?.is_break() {
            break;
        }
    }
    Ok(())
}

pub struct Packet {
    pub data: Vec<u8>,
    pub sync: bool,
}

pub struct H264 {
    encoder: Encoder,
    sps: Vec<u8>,
    pps: Vec<u8>,
}

impl H264 {
    pub fn new(spec: &TranscodeSpec, fps: f32) -> Result<Self, MediaError> {
        let config = EncoderConfig::new()
            .profile(Profile::Baseline)
            .level(Level::Level_3_1)
            .rate_control_mode(RateControlMode::Bitrate)
            .bitrate(BitRate::from_bps(spec.bitrate as u32))
            .max_frame_rate(FrameRate::from_hz(fps))
            .intra_frame_period(IntraFramePeriod::from_num_frames(spec.gop))
            .skip_frames(false);
        Ok(Self {
            encoder: Encoder::with_api_config(OpenH264API::from_source(), config)
                .map_err(failed)?,
            sps: Vec::new(),
            pps: Vec::new(),
        })
    }

    pub fn encode(&mut self, picture: &Picture) -> Result<Packet, MediaError> {
        let stream = self.encoder.encode(picture).map_err(failed)?;
        let mut packet = Packet {
            data: Vec::new(),
            sync: false,
        };
        for layer in (0..stream.num_layers()).filter_map(|i| stream.layer(i)) {
            for nal in (0..layer.nal_count()).filter_map(|i| layer.nal_unit(i)) {
                let zeros = nal.iter().take_while(|b| **b == 0).count();
                let nal = &nal[(zeros + 1).min(nal.len())..];
                match nal.first().map(|b| b & 0x1f) {
                    Some(NAL_SPS) => self.sps = nal.to_vec(),
                    Some(NAL_PPS) => self.pps = nal.to_vec(),
                    Some(kind) => {
                        packet.sync |= kind == NAL_IDR;
                        packet.data.extend((nal.len() as u32).to_be_bytes());
                        packet.data.extend(nal);
                    }
                    None => {}
                }
            }
        }
        if packet.data.is_empty() || self.sps.len() < 4 {
            return Err(failed("the H.264 encoder produced no frame"));
        }
        Ok(packet)
    }

    pub fn configuration(&self) -> Vec<u8> {
        let mut out = vec![1, self.sps[1], self.sps[2], self.sps[3], 0xff, 0xe1];
        out.extend((self.sps.len() as u16).to_be_bytes());
        out.extend(&self.sps);
        out.push(1);
        out.extend((self.pps.len() as u16).to_be_bytes());
        out.extend(&self.pps);
        out
    }
}
