use std::f64::consts::PI;
use std::fs;

use line_android::call::audio::{load, ogg_page, wav_header, Recorder};
use line_android::call::opus::{Decoder, Encoder, FRAME_SAMPLES};
use line_android::media::pcm::{downmix, resample_linear};

fn tone(n: usize) -> Vec<i16> {
    (0..n)
        .map(|i| ((i as f64 * 2.0 * PI * 440.0 / 48_000.0).sin() * 8000.0) as i16)
        .collect()
}

#[test]
fn resample_matches_linear_interpolation() {
    assert_eq!(resample_linear(&[0, 100], 1, 2), [0, 50, 100, 100]);
    assert_eq!(resample_linear(&[0, 10, 20, 30], 2, 1), [0, 20]);
    assert_eq!(resample_linear(&[5, 6], 48_000, 48_000), [5, 6]);
    assert_eq!(downmix(&[100, 201, -3, -4], 2), [151, -4]);
}

#[test]
fn opus_round_trips_a_frame() {
    let mut enc = Encoder::new().unwrap();
    let mut dec = Decoder::new().unwrap();
    let pcm = tone(FRAME_SAMPLES * 5);
    for frame in pcm.as_chunks::<FRAME_SAMPLES>().0 {
        let packet = enc.encode(frame).unwrap();
        assert!(!packet.is_empty() && packet.len() < 400);
        assert_eq!(dec.decode(&packet).unwrap().len(), FRAME_SAMPLES);
    }
}

#[test]
fn wav_files_load_resampled_to_48k_mono() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("in.wav");
    let samples: Vec<i16> = (0..16_000).map(|i| (i % 200) as i16).collect();
    let mut bytes = wav_header(0).to_vec();
    bytes[22..24].copy_from_slice(&2u16.to_le_bytes());
    bytes[24..28].copy_from_slice(&16_000u32.to_le_bytes());
    bytes[28..32].copy_from_slice(&64_000u32.to_le_bytes());
    bytes[32..34].copy_from_slice(&4u16.to_le_bytes());
    bytes[40..44].copy_from_slice(&((samples.len() * 4) as u32).to_le_bytes());
    bytes[4..8].copy_from_slice(&((36 + samples.len() * 4) as u32).to_le_bytes());
    for s in &samples {
        bytes.extend_from_slice(&s.to_le_bytes());
        bytes.extend_from_slice(&s.to_le_bytes());
    }
    fs::write(&path, bytes).unwrap();
    let out = load(&path).unwrap();
    assert_eq!(out.len(), 48_000);
    assert_eq!(&out[..3], &[0, 0, 0]);
    assert_eq!(out[3], 1);
}

fn recorded(name: &str) -> Vec<u8> {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join(name);
    let mut rec = Recorder::create(&path).unwrap();
    let mut enc = Encoder::new().unwrap();
    for frame in tone(FRAME_SAMPLES * 3).as_chunks::<FRAME_SAMPLES>().0 {
        let mut payload = vec![0];
        payload.extend(enc.encode(frame).unwrap());
        rec.push(&payload).unwrap();
    }
    rec.finish().unwrap();
    fs::read(path).unwrap()
}

#[test]
fn records_wav() {
    let wav = recorded("out.wav");
    assert_eq!(&wav[..4], b"RIFF");
    assert_eq!(wav.len(), 44 + FRAME_SAMPLES * 3 * 2);
    assert_eq!(
        u32::from_le_bytes(wav[40..44].try_into().unwrap()),
        (FRAME_SAMPLES * 6) as u32
    );
}

#[test]
fn records_ogg_opus() {
    let ogg = recorded("out.ogg");
    assert_eq!(&ogg[..4], b"OggS");
    assert_eq!(&ogg[28..36], b"OpusHead");
    assert_eq!(ogg.windows(8).filter(|w| w == b"OpusTags").count(), 1);
    assert_eq!(ogg.windows(4).filter(|w| w == b"OggS").count(), 6);
    let page = ogg_page(0, 0, 0, 0, b"");
    assert_eq!(page.len(), 28);
}
