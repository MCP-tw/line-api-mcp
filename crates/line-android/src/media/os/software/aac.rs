use std::io::Cursor;

use fdk_aac::enc::{
    AudioObjectType, BitRate, ChannelMode, Encoder, EncoderParams, InfoStruct, Transport,
};
use symphonia::core::probe::Hint;

use super::failed;
use crate::media::mp4::Stream;
use crate::media::pcm::{self, Pcm};
use crate::media::video::AudioSpec;
use crate::media::MediaError;

pub struct Aac {
    pub packets: Vec<Vec<u8>>,
    pub rate: u32,
    pub channels: u32,
    pub bitrate: u32,
    pub config: Vec<u8>,
    pub delay: u32,
    pub frame: u32,
    pub length: u64,
}

fn mix(audio: Pcm, channels: usize) -> Pcm {
    if audio.channels == channels {
        return audio;
    }
    let mono = pcm::downmix(&audio.samples, audio.channels);
    Pcm {
        samples: mono
            .iter()
            .flat_map(|s| std::iter::repeat_n(*s, channels))
            .collect(),
        channels,
        rate: audio.rate,
    }
}

fn resample(audio: Pcm, rate: u32) -> Vec<i16> {
    if audio.rate == rate {
        return audio.samples;
    }
    let lanes: Vec<Vec<i16>> = (0..audio.channels)
        .map(|c| {
            let lane: Vec<i16> = audio
                .samples
                .iter()
                .skip(c)
                .step_by(audio.channels)
                .copied()
                .collect();
            pcm::resample_linear(&lane, audio.rate, rate)
        })
        .collect();
    (0..lanes[0].len())
        .flat_map(|i| lanes.iter().map(move |lane| lane[i]))
        .collect()
}

fn align(samples: &mut Vec<i16>, stream: &Stream<'_>, rate: u32, channels: usize) {
    let frames = |ticks: i64| {
        (ticks.unsigned_abs() * u64::from(rate) / u64::from(stream.timescale)) as usize * channels
    };
    let start = stream.samples.first().map_or(0, |s| s.time);
    if start < 0 {
        samples.drain(..frames(start).min(samples.len()));
    }
    if let Some(length) = stream.length {
        samples.truncate(frames(length));
    }
    let silence = frames(stream.delay + start.max(0));
    samples.splice(..0, std::iter::repeat_n(0, silence));
}

pub fn transcode(data: &[u8], stream: &Stream<'_>, spec: &AudioSpec) -> Result<Aac, MediaError> {
    let audio = pcm::decode(Box::new(Cursor::new(data.to_vec())), &Hint::new()).map_err(|e| {
        MediaError::Unsupported(format!(
            "the sound of this video could not be read: {e}: send the video as a file instead"
        ))
    })?;
    let rate = spec.sample_rate.unwrap_or(audio.rate);
    let channels = spec.channels.unwrap_or(audio.channels as u32).clamp(1, 2);
    let mut samples = resample(mix(audio, channels as usize), rate);
    align(&mut samples, stream, rate, channels as usize);

    let encoder = Encoder::new(EncoderParams {
        bit_rate: BitRate::Cbr(spec.bitrate as u32),
        sample_rate: rate,
        transport: Transport::Raw,
        channels: if channels == 1 {
            ChannelMode::Mono
        } else {
            ChannelMode::Stereo
        },
        audio_object_type: AudioObjectType::Mpeg4LowComplexity,
    })
    .map_err(failed)?;
    let InfoStruct {
        maxOutBufBytes: max_packet,
        frameLength: frame,
        nDelay: delay,
        confBuf: config,
        confSize: config_size,
        ..
    } = encoder.info().map_err(failed)?;
    let length = samples.len() / channels as usize;
    let step = (frame * channels) as usize;
    samples.resize((length + delay as usize).div_ceil(frame as usize) * step, 0);
    let mut packets = Vec::new();
    let mut packet = vec![0; max_packet as usize];
    for input in samples.chunks_exact(step) {
        let size = encoder
            .encode(input, &mut packet)
            .map_err(failed)?
            .output_size;
        if size > 0 {
            packets.push(packet[..size].to_vec());
        }
    }
    Ok(Aac {
        packets,
        rate,
        channels,
        bitrate: spec.bitrate as u32,
        config: config[..config_size as usize].to_vec(),
        delay,
        frame,
        length: length as u64,
    })
}
