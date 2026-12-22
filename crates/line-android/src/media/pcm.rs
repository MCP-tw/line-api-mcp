use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::{DecoderOptions, CODEC_TYPE_NULL};
use symphonia::core::errors::Error;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::{MediaSource, MediaSourceStream};
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

pub struct Pcm {
    pub samples: Vec<i16>,
    pub channels: usize,
    pub rate: u32,
}

pub fn decode(source: Box<dyn MediaSource>, hint: &Hint) -> Result<Pcm, String> {
    let probed = symphonia::default::get_probe()
        .format(
            hint,
            MediaSourceStream::new(source, Default::default()),
            &FormatOptions::default(),
            &MetadataOptions::default(),
        )
        .map_err(|e| e.to_string())?;
    let mut format = probed.format;
    let track = format
        .tracks()
        .iter()
        .find(|t| t.codec_params.codec != CODEC_TYPE_NULL)
        .ok_or("no audio track")?;
    let track_id = track.id;
    let mut decoder = symphonia::default::get_codecs()
        .make(&track.codec_params, &DecoderOptions::default())
        .map_err(|e| e.to_string())?;
    let mut pcm = Pcm {
        samples: Vec::new(),
        channels: 0,
        rate: 0,
    };
    loop {
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(Error::IoError(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => break,
            Err(Error::ResetRequired) => break,
            Err(e) => return Err(e.to_string()),
        };
        if packet.track_id() != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(Error::DecodeError(_)) => continue,
            Err(e) => return Err(e.to_string()),
        };
        let spec = *decoded.spec();
        (pcm.rate, pcm.channels) = (spec.rate, spec.channels.count());
        let mut buf = SampleBuffer::<i16>::new(decoded.capacity() as u64, spec);
        buf.copy_interleaved_ref(decoded);
        pcm.samples.extend_from_slice(buf.samples());
    }
    if pcm.samples.is_empty() {
        return Err("audio file has no samples".into());
    }
    Ok(pcm)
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
