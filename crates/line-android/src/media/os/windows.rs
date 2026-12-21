use std::path::Path;

use image::{DynamicImage, RgbaImage};
use windows::core::{GUID, HSTRING};
use windows::Win32::Media::MediaFoundation::*;
use windows::Win32::System::Com::StructuredStorage::PROPVARIANT;
use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};

use super::scratch::{failed, Scratch};
use super::MediaBackend;
use crate::media::video::{AudioSpec, TranscodeSpec, VideoInfo};
use crate::media::{video::AudioTrack, MediaError};

const VIDEO: u32 = MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32;
const AUDIO: u32 = MF_SOURCE_READER_FIRST_AUDIO_STREAM.0 as u32;
const MEDIA_SOURCE: u32 = MF_SOURCE_READER_MEDIASOURCE.0 as u32;
const AAC_BYTE_RATES: [u32; 4] = [12_000, 16_000, 20_000, 24_000];
const AAC_SAMPLE_RATES: [u32; 2] = [44_100, 48_000];

pub struct System;

fn mf(e: windows::core::Error) -> MediaError {
    MediaError::Failed(format!("Media Foundation failed: {e}"))
}

fn start() -> Result<(), MediaError> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        MFStartup(MF_VERSION, MFSTARTUP_FULL).map_err(mf)
    }
}

fn pack(hi: u32, lo: u32) -> u64 {
    (u64::from(hi) << 32) | u64::from(lo)
}

fn unpack(v: u64) -> (u32, u32) {
    ((v >> 32) as u32, v as u32)
}

fn reader(path: &Path) -> Result<IMFSourceReader, MediaError> {
    unsafe {
        let mut attrs = None;
        MFCreateAttributes(&mut attrs, 1).map_err(mf)?;
        let attrs = attrs.ok_or_else(|| failed("no attributes"))?;
        attrs
            .SetUINT32(&MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, 1)
            .map_err(mf)?;
        MFCreateSourceReaderFromURL(&HSTRING::from(path.as_os_str()), &attrs).map_err(mf)
    }
}

fn media_type(major: &GUID, subtype: &GUID) -> Result<IMFMediaType, MediaError> {
    unsafe {
        let t = MFCreateMediaType().map_err(mf)?;
        t.SetGUID(&MF_MT_MAJOR_TYPE, major).map_err(mf)?;
        t.SetGUID(&MF_MT_SUBTYPE, subtype).map_err(mf)?;
        Ok(t)
    }
}

fn set(t: &IMFMediaType, key: &GUID, value: u32) -> Result<(), MediaError> {
    unsafe { t.SetUINT32(key, value).map_err(mf) }
}

fn set64(t: &IMFMediaType, key: &GUID, value: u64) -> Result<(), MediaError> {
    unsafe { t.SetUINT64(key, value).map_err(mf) }
}

fn has_stream(reader: &IMFSourceReader, stream: u32) -> bool {
    unsafe { reader.GetNativeMediaType(stream, 0).is_ok() }
}

fn rotation(reader: &IMFSourceReader) -> u32 {
    let ccw = unsafe {
        reader
            .GetNativeMediaType(VIDEO, 0)
            .and_then(|t| t.GetUINT32(&MF_MT_VIDEO_ROTATION))
    }
    .unwrap_or(0);
    (360 - ccw % 360) % 360
}

fn duration_us(reader: &IMFSourceReader) -> u64 {
    unsafe { reader.GetPresentationAttribute(MEDIA_SOURCE, &MF_PD_DURATION) }
        .ok()
        .and_then(|v| u64::try_from(&v).ok())
        .map_or(0, |hns| hns / 10)
}

enum Read {
    Sample(IMFSample),
    Gap,
    End,
}

fn read(reader: &IMFSourceReader, stream: u32) -> Result<Read, MediaError> {
    let mut flags = 0u32;
    let mut sample = None;
    unsafe { reader.ReadSample(stream, 0, None, Some(&mut flags), None, Some(&mut sample)) }
        .map_err(mf)?;
    if flags & MF_SOURCE_READERF_ENDOFSTREAM.0 as u32 != 0 {
        return Ok(Read::End);
    }
    Ok(sample.map_or(Read::Gap, Read::Sample))
}

fn sample_bytes(sample: &IMFSample) -> Result<Vec<u8>, MediaError> {
    unsafe {
        let buffer = sample.ConvertToContiguousBuffer().map_err(mf)?;
        let mut ptr = std::ptr::null_mut();
        let mut len = 0u32;
        buffer.Lock(&mut ptr, None, Some(&mut len)).map_err(mf)?;
        let bytes = std::slice::from_raw_parts(ptr, len as usize).to_vec();
        buffer.Unlock().map_err(mf)?;
        Ok(bytes)
    }
}

fn rotate_plane(src: &[u8], w: usize, h: usize, unit: usize, degrees: u32) -> Vec<u8> {
    let mut out = vec![0u8; w * h * unit];
    let (ow, _) = if degrees == 180 { (w, h) } else { (h, w) };
    for y in 0..h {
        for x in 0..w {
            let (nx, ny) = match degrees {
                90 => (h - 1 - y, x),
                180 => (w - 1 - x, h - 1 - y),
                _ => (y, w - 1 - x),
            };
            let s = (y * w + x) * unit;
            let d = (ny * ow + nx) * unit;
            out[d..d + unit].copy_from_slice(&src[s..s + unit]);
        }
    }
    out
}

fn rotate_nv12(src: &[u8], w: usize, h: usize, degrees: u32) -> Vec<u8> {
    let luma = w * h;
    let mut out = rotate_plane(&src[..luma], w, h, 1, degrees);
    out.extend(rotate_plane(
        &src[luma..luma + luma / 2],
        w / 2,
        h / 2,
        2,
        degrees,
    ));
    out
}

fn rotated_sample(
    sample: &IMFSample,
    w: u32,
    h: u32,
    degrees: u32,
) -> Result<IMFSample, MediaError> {
    let data = rotate_nv12(&sample_bytes(sample)?, w as usize, h as usize, degrees);
    unsafe {
        let buffer = MFCreateMemoryBuffer(data.len() as u32).map_err(mf)?;
        let mut ptr = std::ptr::null_mut();
        buffer.Lock(&mut ptr, None, None).map_err(mf)?;
        std::ptr::copy_nonoverlapping(data.as_ptr(), ptr, data.len());
        buffer.Unlock().map_err(mf)?;
        buffer.SetCurrentLength(data.len() as u32).map_err(mf)?;
        let out = MFCreateSample().map_err(mf)?;
        out.AddBuffer(&buffer).map_err(mf)?;
        out.SetSampleTime(sample.GetSampleTime().map_err(mf)?)
            .map_err(mf)?;
        out.SetSampleDuration(sample.GetSampleDuration().unwrap_or(0))
            .map_err(mf)?;
        Ok(out)
    }
}

fn nearest(values: &[u32], wanted: u32) -> u32 {
    *values
        .iter()
        .min_by_key(|v| v.abs_diff(wanted))
        .expect("non-empty")
}

fn audio_types(
    reader: &IMFSourceReader,
    spec: &AudioSpec,
) -> Result<(IMFMediaType, IMFMediaType), MediaError> {
    let native = unsafe { reader.GetNativeMediaType(AUDIO, 0) }.map_err(mf)?;
    let source_rate =
        unsafe { native.GetUINT32(&MF_MT_AUDIO_SAMPLES_PER_SECOND) }.unwrap_or(48_000);
    let source_channels = unsafe { native.GetUINT32(&MF_MT_AUDIO_NUM_CHANNELS) }.unwrap_or(2);
    let rate = nearest(&AAC_SAMPLE_RATES, spec.sample_rate.unwrap_or(source_rate));
    let channels = spec.channels.unwrap_or(source_channels).clamp(1, 2);
    let pcm = media_type(&MFMediaType_Audio, &MFAudioFormat_PCM)?;
    set(&pcm, &MF_MT_AUDIO_BITS_PER_SAMPLE, 16)?;
    set(&pcm, &MF_MT_AUDIO_SAMPLES_PER_SECOND, rate)?;
    set(&pcm, &MF_MT_AUDIO_NUM_CHANNELS, channels)?;
    set(&pcm, &MF_MT_AUDIO_BLOCK_ALIGNMENT, 2 * channels)?;
    set(&pcm, &MF_MT_AUDIO_AVG_BYTES_PER_SECOND, 2 * channels * rate)?;
    unsafe { reader.SetCurrentMediaType(AUDIO, None, &pcm) }.map_err(mf)?;
    let aac = media_type(&MFMediaType_Audio, &MFAudioFormat_AAC)?;
    set(&aac, &MF_MT_AUDIO_BITS_PER_SAMPLE, 16)?;
    set(&aac, &MF_MT_AUDIO_SAMPLES_PER_SECOND, rate)?;
    set(&aac, &MF_MT_AUDIO_NUM_CHANNELS, channels)?;
    set(
        &aac,
        &MF_MT_AUDIO_AVG_BYTES_PER_SECOND,
        nearest(&AAC_BYTE_RATES, (spec.bitrate / 8) as u32),
    )?;
    Ok((pcm, aac))
}

struct Writer {
    sink: IMFSinkWriter,
    lanes: Vec<(u32, u32)>,
}

impl Writer {
    fn new(dst: &Path) -> Result<Self, MediaError> {
        let sink =
            unsafe { MFCreateSinkWriterFromURL(&HSTRING::from(dst.as_os_str()), None, None) }
                .map_err(mf)?;
        Ok(Self {
            sink,
            lanes: Vec::new(),
        })
    }

    fn add(
        &mut self,
        source_stream: u32,
        output: &IMFMediaType,
        input: &IMFMediaType,
    ) -> Result<(), MediaError> {
        unsafe {
            let index = self.sink.AddStream(output).map_err(mf)?;
            self.sink
                .SetInputMediaType(index, input, None)
                .map_err(mf)?;
            self.lanes.push((source_stream, index));
        }
        Ok(())
    }

    fn run(
        self,
        reader: &IMFSourceReader,
        mut map: impl FnMut(u32, IMFSample) -> Result<IMFSample, MediaError>,
    ) -> Result<(), MediaError> {
        unsafe { self.sink.BeginWriting() }.map_err(mf)?;
        for &(stream, index) in &self.lanes {
            loop {
                match read(reader, stream)? {
                    Read::Sample(sample) => {
                        unsafe { self.sink.WriteSample(index, &map(stream, sample)?) }
                            .map_err(mf)?
                    }
                    Read::Gap => {}
                    Read::End => break,
                }
            }
        }
        unsafe { self.sink.Finalize() }.map_err(mf)
    }
}

impl MediaBackend for System {
    fn probe(&self, data: &[u8]) -> Result<VideoInfo, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let reader = reader(&scratch.file("source", data)?)?;
        let native = unsafe { reader.GetNativeMediaType(VIDEO, 0) }.map_err(mf)?;
        let (width, height) = unpack(unsafe { native.GetUINT64(&MF_MT_FRAME_SIZE) }.map_err(mf)?);
        let fps = unsafe { native.GetUINT64(&MF_MT_FRAME_RATE) }
            .ok()
            .map(unpack)
            .filter(|(_, d)| *d > 0)
            .map(|(n, d)| (f64::from(n) / f64::from(d)).round() as u32);
        let dur_us = duration_us(&reader);
        let audio = unsafe { reader.GetNativeMediaType(AUDIO, 0) }
            .ok()
            .map(|t| unsafe {
                AudioTrack {
                    bitrate: t
                        .GetUINT32(&MF_MT_AUDIO_AVG_BYTES_PER_SECOND)
                        .ok()
                        .map(|b| u64::from(b) * 8),
                    sample_rate: t.GetUINT32(&MF_MT_AUDIO_SAMPLES_PER_SECOND).ok(),
                    channels: t.GetUINT32(&MF_MT_AUDIO_NUM_CHANNELS).ok(),
                }
            });
        Ok(VideoInfo {
            width,
            height,
            rotation: rotation(&reader),
            duration_ms: (dur_us > 0).then(|| (dur_us + 500) / 1000),
            bitrate: (dur_us > 0).then(|| data.len() as u64 * 8_000_000 / dur_us),
            fps,
            audio,
        })
    }

    fn transcode_video(&self, data: &[u8], spec: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let reader = reader(&scratch.file("source.mp4", data)?)?;
        let dst = scratch.path("out.mp4");
        let quarter = matches!(spec.rotation, 90 | 270);
        let (dw, dh) = if quarter {
            (spec.height, spec.width)
        } else {
            (spec.width, spec.height)
        };
        let native = unsafe { reader.GetNativeMediaType(VIDEO, 0) }.map_err(mf)?;
        let source_rate = unsafe { native.GetUINT64(&MF_MT_FRAME_RATE) }
            .map(unpack)
            .unwrap_or((30, 1));
        let rate = spec.fps.map_or(source_rate, |f| (f, 1));
        let decoded = media_type(&MFMediaType_Video, &MFVideoFormat_NV12)?;
        set64(&decoded, &MF_MT_FRAME_SIZE, pack(dw, dh))?;
        set64(&decoded, &MF_MT_FRAME_RATE, pack(rate.0, rate.1))?;
        unsafe { reader.SetCurrentMediaType(VIDEO, None, &decoded) }.map_err(mf)?;
        let input = media_type(&MFMediaType_Video, &MFVideoFormat_NV12)?;
        set64(&input, &MF_MT_FRAME_SIZE, pack(spec.width, spec.height))?;
        set64(&input, &MF_MT_FRAME_RATE, pack(rate.0, rate.1))?;
        set64(&input, &MF_MT_PIXEL_ASPECT_RATIO, pack(1, 1))?;
        set(
            &input,
            &MF_MT_INTERLACE_MODE,
            MFVideoInterlace_Progressive.0 as u32,
        )?;
        let h264 = media_type(&MFMediaType_Video, &MFVideoFormat_H264)?;
        set64(&h264, &MF_MT_FRAME_SIZE, pack(spec.width, spec.height))?;
        set64(&h264, &MF_MT_FRAME_RATE, pack(rate.0, rate.1))?;
        set64(&h264, &MF_MT_PIXEL_ASPECT_RATIO, pack(1, 1))?;
        set(
            &h264,
            &MF_MT_INTERLACE_MODE,
            MFVideoInterlace_Progressive.0 as u32,
        )?;
        set(&h264, &MF_MT_AVG_BITRATE, spec.bitrate as u32)?;
        set(
            &h264,
            &MF_MT_MPEG2_PROFILE,
            eAVEncH264VProfile_Base.0 as u32,
        )?;
        set(&h264, &MF_MT_MPEG2_LEVEL, eAVEncH264VLevel3_1.0 as u32)?;
        set(&h264, &MF_MT_MAX_KEYFRAME_SPACING, spec.gop)?;
        let mut writer = Writer::new(&dst)?;
        writer.add(VIDEO, &h264, &input)?;
        if let Some(audio) = spec.audio.as_ref().filter(|_| has_stream(&reader, AUDIO)) {
            let (pcm, aac) = audio_types(&reader, audio)?;
            writer.add(AUDIO, &aac, &pcm)?;
        }
        writer.run(&reader, |stream, sample| match spec.rotation {
            90 | 180 | 270 if stream == VIDEO => rotated_sample(&sample, dw, dh, spec.rotation),
            _ => Ok(sample),
        })?;
        Scratch::read(&dst)
    }

    fn transcode_audio(&self, data: &[u8], spec: &AudioSpec) -> Result<Vec<u8>, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let reader = reader(&scratch.file("source.m4a", data)?)?;
        let dst = scratch.path("out.m4a");
        let (pcm, aac) = audio_types(&reader, spec)?;
        let mut writer = Writer::new(&dst)?;
        writer.add(AUDIO, &aac, &pcm)?;
        writer.run(&reader, |_, sample| Ok(sample))?;
        Scratch::read(&dst)
    }

    fn frame(&self, data: &[u8], seconds: f64) -> Result<DynamicImage, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let reader = reader(&scratch.file("source.mp4", data)?)?;
        let degrees = rotation(&reader);
        let rgb = media_type(&MFMediaType_Video, &MFVideoFormat_RGB32)?;
        unsafe { reader.SetCurrentMediaType(VIDEO, None, &rgb) }.map_err(mf)?;
        let current = unsafe { reader.GetCurrentMediaType(VIDEO) }.map_err(mf)?;
        let (w, h) = unpack(unsafe { current.GetUINT64(&MF_MT_FRAME_SIZE) }.map_err(mf)?);
        let position = PROPVARIANT::from((seconds * 10_000_000.0) as i64);
        unsafe { reader.SetCurrentPosition(&GUID::zeroed(), &position) }.map_err(mf)?;
        let sample = loop {
            match read(&reader, VIDEO)? {
                Read::Sample(s) => break s,
                Read::Gap => {}
                Read::End => return Err(failed("no video frame")),
            }
        };
        let bgra = sample_bytes(&sample)?;
        let stride = bgra.len() / h as usize;
        let upright = rotate_plane(
            &(0..h as usize)
                .flat_map(|y| bgra[y * stride..y * stride + w as usize * 4].to_vec())
                .collect::<Vec<u8>>(),
            w as usize,
            h as usize,
            4,
            degrees,
        );
        let (ow, oh) = if matches!(degrees, 90 | 270) {
            (h, w)
        } else {
            (w, h)
        };
        let image = RgbaImage::from_fn(ow, oh, |x, y| {
            let p = (y * ow + x) as usize * 4;
            image::Rgba([upright[p + 2], upright[p + 1], upright[p], 255])
        });
        Ok(DynamicImage::ImageRgba8(image))
    }
}
