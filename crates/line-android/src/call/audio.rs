use std::fs::File;
use std::io::{BufWriter, Seek, SeekFrom, Write};
use std::path::Path;

use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::{DecoderOptions, CODEC_TYPE_NULL};
use symphonia::core::errors::Error as DecodeError;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

use super::opus::{Decoder, SAMPLE_RATE};
use super::Error;

fn audio_err(e: impl std::fmt::Display) -> Error {
    Error::Audio(e.to_string())
}

pub fn downmix(interleaved: &[i16], channels: usize) -> Vec<i16> {
    if channels <= 1 {
        return interleaved.to_vec();
    }
    interleaved
        .chunks_exact(channels)
        .map(|f| {
            let sum: i32 = f.iter().map(|&s| i32::from(s)).sum();
            (f64::from(sum) / channels as f64).round() as i16
        })
        .collect()
}

pub fn resample_linear(samples: &[i16], from: u32, to: u32) -> Vec<i16> {
    if from == to || from == 0 {
        return samples.to_vec();
    }
    let ratio = f64::from(to) / f64::from(from);
    let frames = (samples.len() as f64 * ratio).floor() as usize;
    (0..frames)
        .map(|f| {
            let src = f as f64 / ratio;
            let i = src.floor() as usize;
            let t = src - i as f64;
            let a = f64::from(samples.get(i).copied().unwrap_or(0));
            let b = samples.get(i + 1).map_or(a, |&b| f64::from(b));
            (a + (b - a) * t) as i16
        })
        .collect()
}

pub fn load(path: &Path) -> Result<Vec<i16>, Error> {
    let file = File::open(path)?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        hint.with_extension(ext);
    }
    let probed = symphonia::default::get_probe()
        .format(
            &hint,
            mss,
            &FormatOptions::default(),
            &MetadataOptions::default(),
        )
        .map_err(audio_err)?;
    let mut format = probed.format;
    let track = format
        .tracks()
        .iter()
        .find(|t| t.codec_params.codec != CODEC_TYPE_NULL)
        .ok_or_else(|| Error::Audio("no audio track".into()))?;
    let track_id = track.id;
    let mut rate = track.codec_params.sample_rate.unwrap_or(SAMPLE_RATE as u32);
    let mut decoder = symphonia::default::get_codecs()
        .make(&track.codec_params, &DecoderOptions::default())
        .map_err(audio_err)?;
    let mut mono = Vec::new();
    loop {
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(DecodeError::IoError(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => break,
            Err(DecodeError::ResetRequired) => break,
            Err(e) => return Err(audio_err(e)),
        };
        if packet.track_id() != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(DecodeError::DecodeError(_)) => continue,
            Err(e) => return Err(audio_err(e)),
        };
        let spec = *decoded.spec();
        rate = spec.rate;
        let mut buf = SampleBuffer::<i16>::new(decoded.capacity() as u64, spec);
        buf.copy_interleaved_ref(decoded);
        mono.extend(downmix(buf.samples(), spec.channels.count()));
    }
    if mono.is_empty() {
        return Err(Error::Audio("audio file has no samples".into()));
    }
    Ok(resample_linear(&mono, rate, SAMPLE_RATE as u32))
}

pub fn wav_header(samples: u32) -> [u8; 44] {
    let data = samples * 2;
    let mut h = [0u8; 44];
    h[..4].copy_from_slice(b"RIFF");
    h[4..8].copy_from_slice(&(36 + data).to_le_bytes());
    h[8..16].copy_from_slice(b"WAVEfmt ");
    h[16..20].copy_from_slice(&16u32.to_le_bytes());
    h[20..22].copy_from_slice(&1u16.to_le_bytes());
    h[22..24].copy_from_slice(&1u16.to_le_bytes());
    h[24..28].copy_from_slice(&(SAMPLE_RATE as u32).to_le_bytes());
    h[28..32].copy_from_slice(&(SAMPLE_RATE as u32 * 2).to_le_bytes());
    h[32..34].copy_from_slice(&2u16.to_le_bytes());
    h[34..36].copy_from_slice(&16u16.to_le_bytes());
    h[36..40].copy_from_slice(b"data");
    h[40..44].copy_from_slice(&data.to_le_bytes());
    h
}

fn ogg_crc(data: &[u8]) -> u32 {
    data.iter().fold(0u32, |crc, &b| {
        (0..8).fold(crc ^ (u32::from(b) << 24), |c, _| {
            if c & 0x8000_0000 != 0 {
                (c << 1) ^ 0x04c1_1db7
            } else {
                c << 1
            }
        })
    })
}

pub fn ogg_page(
    header_type: u8,
    granule: u64,
    serial: u32,
    sequence: u32,
    packet: &[u8],
) -> Vec<u8> {
    let mut lacing = vec![255u8; packet.len() / 255];
    lacing.push((packet.len() % 255) as u8);
    let mut page = Vec::with_capacity(27 + lacing.len() + packet.len());
    page.extend_from_slice(b"OggS");
    page.push(0);
    page.push(header_type);
    page.extend_from_slice(&granule.to_le_bytes());
    page.extend_from_slice(&serial.to_le_bytes());
    page.extend_from_slice(&sequence.to_le_bytes());
    page.extend_from_slice(&[0; 4]);
    page.push(lacing.len() as u8);
    page.extend_from_slice(&lacing);
    page.extend_from_slice(packet);
    let crc = ogg_crc(&page);
    page[22..26].copy_from_slice(&crc.to_le_bytes());
    page
}

const OPUS_PRE_SKIP: u16 = 312;

fn opus_head() -> Vec<u8> {
    let mut h = b"OpusHead".to_vec();
    h.push(1);
    h.push(1);
    h.extend_from_slice(&OPUS_PRE_SKIP.to_le_bytes());
    h.extend_from_slice(&(SAMPLE_RATE as u32).to_le_bytes());
    h.extend_from_slice(&0i16.to_le_bytes());
    h.push(0);
    h
}

fn opus_tags() -> Vec<u8> {
    let vendor = b"line-android";
    let mut t = b"OpusTags".to_vec();
    t.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
    t.extend_from_slice(vendor);
    t.extend_from_slice(&0u32.to_le_bytes());
    t
}

enum Sink {
    Wav {
        samples: u32,
    },
    Ogg {
        serial: u32,
        sequence: u32,
        granule: u64,
    },
}

pub struct Recorder {
    out: BufWriter<File>,
    sink: Sink,
    decoder: Decoder,
}

impl Recorder {
    pub fn create(path: &Path) -> Result<Self, Error> {
        let ogg = path
            .extension()
            .and_then(|e| e.to_str())
            .is_some_and(|e| e.eq_ignore_ascii_case("ogg") || e.eq_ignore_ascii_case("opus"));
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        let mut out = BufWriter::new(File::create(path)?);
        let sink = if ogg {
            let serial = super::planet::crypto::random_u32();
            out.write_all(&ogg_page(2, 0, serial, 0, &opus_head()))?;
            out.write_all(&ogg_page(0, 0, serial, 1, &opus_tags()))?;
            Sink::Ogg {
                serial,
                sequence: 2,
                granule: 0,
            }
        } else {
            out.write_all(&wav_header(0))?;
            Sink::Wav { samples: 0 }
        };
        Ok(Self {
            out,
            sink,
            decoder: Decoder::new()?,
        })
    }

    pub fn push(&mut self, payload: &[u8]) -> Result<(), Error> {
        let stripped = payload.get(1..).filter(|p| !p.is_empty());
        let (packet, pcm) = match stripped.map(|p| (p, self.decoder.decode(p))) {
            Some((p, Ok(pcm))) => (p, pcm),
            _ => match self.decoder.decode(payload) {
                Ok(pcm) => (payload, pcm),
                Err(_) => return Ok(()),
            },
        };
        match &mut self.sink {
            Sink::Wav { samples } => {
                let bytes: Vec<u8> = pcm.iter().flat_map(|s| s.to_le_bytes()).collect();
                self.out.write_all(&bytes)?;
                *samples += pcm.len() as u32;
            }
            Sink::Ogg {
                serial,
                sequence,
                granule,
            } => {
                *granule += pcm.len() as u64;
                self.out
                    .write_all(&ogg_page(0, *granule, *serial, *sequence, packet))?;
                *sequence += 1;
            }
        }
        Ok(())
    }

    pub fn finish(mut self) -> Result<(), Error> {
        match self.sink {
            Sink::Wav { samples } => {
                self.out.seek(SeekFrom::Start(0))?;
                self.out.write_all(&wav_header(samples))?;
            }
            Sink::Ogg {
                serial,
                sequence,
                granule,
            } => self
                .out
                .write_all(&ogg_page(4, granule, serial, sequence, &[]))?,
        }
        self.out.flush()?;
        Ok(())
    }
}
