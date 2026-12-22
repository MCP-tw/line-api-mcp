use std::fs::File;
use std::io::{BufWriter, Seek, SeekFrom, Write};
use std::path::Path;

use symphonia::core::probe::Hint;

use super::opus::{Decoder, SAMPLE_RATE};
use super::Error;
use crate::media::pcm;

pub fn load(path: &Path) -> Result<Vec<i16>, Error> {
    let mut hint = Hint::new();
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        hint.with_extension(ext);
    }
    let audio = pcm::decode(Box::new(File::open(path)?), &hint).map_err(Error::Audio)?;
    Ok(pcm::resample_linear(
        &pcm::downmix(&audio.samples, audio.channels),
        audio.rate,
        SAMPLE_RATE as u32,
    ))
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
