use std::path::Path;

use image::{DynamicImage, RgbaImage};
use windows::core::{Interface, GUID, HSTRING};
use windows::Win32::Media::MediaFoundation::*;
use windows::Win32::System::Com::StructuredStorage::PROPVARIANT;
use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};

use super::scratch::{failed, Scratch};
use super::MediaBackend;
use crate::media::video::{AudioSpec, AudioTrack, TranscodeSpec, VideoInfo};
use crate::media::{mp4, MediaError};

const ANY_STREAM: u32 = MF_SOURCE_READER_ANY_STREAM.0 as u32;
const ALL_STREAMS: u32 = MF_SOURCE_READER_ALL_STREAMS.0 as u32;
const MEDIA_SOURCE: u32 = MF_SOURCE_READER_MEDIASOURCE.0 as u32;
const SECOND: i64 = 10_000_000;
const PACKED: [&GUID; 3] = [
    &MF_MT_FRAME_SIZE,
    &MF_MT_FRAME_RATE,
    &MF_MT_PIXEL_ASPECT_RATIO,
];
const AAC_BYTE_RATES: [u32; 4] = [12_000, 16_000, 20_000, 24_000];
const AAC_SAMPLE_RATES: [u32; 2] = [44_100, 48_000];

pub struct System;

fn mf(step: &'static str) -> impl Fn(windows::core::Error) -> MediaError {
    move |e| MediaError::Failed(format!("Media Foundation failed at {step}: {e}"))
}

fn start() -> Result<(), MediaError> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        MFStartup(MF_VERSION, MFSTARTUP_FULL).map_err(mf("MFStartup"))
    }
}

fn pack(hi: u32, lo: u32) -> u64 {
    (u64::from(hi) << 32) | u64::from(lo)
}

fn unpack(v: u64) -> (u32, u32) {
    ((v >> 32) as u32, v as u32)
}

fn attributes(values: &[(&GUID, u32)]) -> Result<IMFAttributes, MediaError> {
    unsafe {
        let mut attrs = None;
        MFCreateAttributes(&mut attrs, values.len() as u32).map_err(mf("MFCreateAttributes"))?;
        let attrs = attrs.ok_or_else(|| failed("no attributes"))?;
        for (key, value) in values {
            attrs.SetUINT32(*key, *value).map_err(mf("SetUINT32"))?;
        }
        Ok(attrs)
    }
}

fn media_type(
    major: &GUID,
    subtype: &GUID,
    values: &[(&GUID, u64)],
) -> Result<IMFMediaType, MediaError> {
    unsafe {
        let t = MFCreateMediaType().map_err(mf("MFCreateMediaType"))?;
        t.SetGUID(&MF_MT_MAJOR_TYPE, major).map_err(mf("SetGUID"))?;
        t.SetGUID(&MF_MT_SUBTYPE, subtype).map_err(mf("SetGUID"))?;
        for (key, value) in values {
            match u32::try_from(*value) {
                Ok(v) if !PACKED.contains(key) => t.SetUINT32(*key, v),
                _ => t.SetUINT64(*key, *value),
            }
            .map_err(mf("set media type attribute"))?;
        }
        Ok(t)
    }
}

struct Source {
    reader: IMFSourceReader,
    video: Option<u32>,
    audio: Option<u32>,
}

impl Source {
    fn open(path: &Path) -> Result<Self, MediaError> {
        let attrs = attributes(&[(&MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, 1)])?;
        let reader =
            unsafe { MFCreateSourceReaderFromURL(&HSTRING::from(path.as_os_str()), &attrs) }
                .map_err(mf("MFCreateSourceReaderFromURL"))?;
        let (mut video, mut audio) = (None, None);
        for index in 0.. {
            let major = match unsafe { reader.GetNativeMediaType(index, 0) } {
                Ok(t) => unsafe { t.GetMajorType() }.map_err(mf("GetMajorType"))?,
                Err(e) if e.code() == MF_E_INVALIDSTREAMNUMBER => break,
                Err(_) => continue,
            };
            if major == MFMediaType_Video && video.is_none() {
                video = Some(index);
            } else if major == MFMediaType_Audio && audio.is_none() {
                audio = Some(index);
            }
        }
        let source = Self {
            reader,
            video,
            audio,
        };
        source.select(&[video, audio])?;
        Ok(source)
    }

    fn select(&self, streams: &[Option<u32>]) -> Result<(), MediaError> {
        unsafe {
            self.reader
                .SetStreamSelection(ALL_STREAMS, false)
                .map_err(mf("SetStreamSelection"))?;
            for stream in streams.iter().flatten() {
                self.reader
                    .SetStreamSelection(*stream, true)
                    .map_err(mf("SetStreamSelection"))?;
            }
        }
        Ok(())
    }

    fn video(&self) -> Result<u32, MediaError> {
        self.video.ok_or_else(|| failed("no video track"))
    }

    fn native(&self, stream: u32) -> Result<IMFMediaType, MediaError> {
        unsafe { self.reader.GetNativeMediaType(stream, 0) }.map_err(mf("GetNativeMediaType"))
    }

    fn set_output(
        &self,
        stream: u32,
        t: &IMFMediaType,
        step: &'static str,
    ) -> Result<(), MediaError> {
        unsafe {
            if let Ok(rotation) = self.native(stream)?.GetUINT32(&MF_MT_VIDEO_ROTATION) {
                t.SetUINT32(&MF_MT_VIDEO_ROTATION, rotation)
                    .map_err(mf(step))?;
            }
            self.reader.SetCurrentMediaType(stream, None, t)
        }
        .map_err(mf(step))
    }

    fn rotation(&self) -> u32 {
        let ccw = self
            .video
            .and_then(|v| self.native(v).ok())
            .and_then(|t| unsafe { t.GetUINT32(&MF_MT_VIDEO_ROTATION) }.ok())
            .unwrap_or(0);
        (360 - ccw % 360) % 360
    }

    fn duration_us(&self) -> u64 {
        unsafe {
            self.reader
                .GetPresentationAttribute(MEDIA_SOURCE, &MF_PD_DURATION)
        }
        .ok()
        .and_then(|v| u64::try_from(&v).ok())
        .map_or(0, |hns| hns / 10)
    }

    fn read(&self, stream: u32) -> Result<(u32, Read), MediaError> {
        let (mut actual, mut flags, mut sample) = (0u32, 0u32, None);
        unsafe {
            self.reader.ReadSample(
                stream,
                0,
                Some(&mut actual),
                Some(&mut flags),
                None,
                Some(&mut sample),
            )
        }
        .map_err(mf("ReadSample"))?;
        let read = if flags & MF_SOURCE_READERF_ERROR.0 as u32 != 0 {
            return Err(failed(format!(
                "Media Foundation failed at ReadSample: stream {actual} error"
            )));
        } else if flags & MF_SOURCE_READERF_ENDOFSTREAM.0 as u32 != 0 {
            Read::End
        } else {
            sample.map_or(Read::Gap, Read::Sample)
        };
        Ok((actual, read))
    }
}

enum Read {
    Sample(IMFSample),
    Gap,
    End,
}

struct Layout {
    rows: usize,
    pitch: isize,
    x: usize,
    y: usize,
    width: usize,
    height: usize,
}

impl Layout {
    fn current(source: &Source, stream: u32, bytes_per_pixel: usize) -> Result<Self, MediaError> {
        let t = unsafe { source.reader.GetCurrentMediaType(stream) }
            .map_err(mf("GetCurrentMediaType"))?;
        let (w, h) =
            unpack(unsafe { t.GetUINT64(&MF_MT_FRAME_SIZE) }.map_err(mf("MF_MT_FRAME_SIZE"))?);
        let pitch = unsafe { t.GetUINT32(&MF_MT_DEFAULT_STRIDE) }
            .map_or((w as usize * bytes_per_pixel) as isize, |s| {
                s as i32 as isize
            });
        let mut area = [0u8; 16];
        let (x, y, width, height) =
            match unsafe { t.GetBlob(&MF_MT_MINIMUM_DISPLAY_APERTURE, &mut area, None) } {
                Ok(()) => (
                    i16::from_le_bytes([area[2], area[3]]).max(0) as usize,
                    i16::from_le_bytes([area[6], area[7]]).max(0) as usize,
                    i32::from_le_bytes(area[8..12].try_into().expect("4 bytes")) as usize,
                    i32::from_le_bytes(area[12..16].try_into().expect("4 bytes")) as usize,
                ),
                Err(_) => (0, 0, w as usize, h as usize),
            };
        Ok(Self {
            rows: h as usize,
            pitch,
            x,
            y,
            width,
            height,
        })
    }
}

fn copy_rows(
    sample: &IMFSample,
    fallback_pitch: isize,
    regions: &[(usize, usize, usize, usize)],
) -> Result<Vec<u8>, MediaError> {
    unsafe {
        let buffer = sample
            .ConvertToContiguousBuffer()
            .map_err(mf("ConvertToContiguousBuffer"))?;
        let two_d = buffer.cast::<IMF2DBuffer>().ok();
        let (mut scan0, mut pitch, mut rows) = (std::ptr::null_mut(), 0i32, usize::MAX);
        match &two_d {
            Some(b) => b
                .Lock2D(&mut scan0, &mut pitch)
                .map_err(mf("IMF2DBuffer::Lock2D"))?,
            None => {
                let mut length = 0u32;
                buffer
                    .Lock(&mut scan0, None, Some(&mut length))
                    .map_err(mf("IMFMediaBuffer::Lock"))?;
                pitch = fallback_pitch as i32;
                rows = length as usize / pitch.unsigned_abs().max(1) as usize;
                if pitch < 0 && rows > 0 {
                    scan0 = scan0.add((rows - 1) * pitch.unsigned_abs() as usize);
                }
            }
        }
        let fits = regions.iter().all(|&(first, count, skip, bytes)| {
            first + count <= rows && skip + bytes <= pitch.unsigned_abs() as usize
        });
        let copied = if fits {
            let mut out = Vec::new();
            for &(first, count, skip, bytes) in regions {
                for row in first..first + count {
                    let start = scan0.offset(row as isize * pitch as isize).add(skip);
                    out.extend_from_slice(std::slice::from_raw_parts(start, bytes));
                }
            }
            Ok(out)
        } else {
            Err(failed(format!(
                "Media Foundation frame layout: pitch {pitch}, {rows} rows, regions {regions:?}"
            )))
        };
        match &two_d {
            Some(b) => b.Unlock2D().map_err(mf("IMF2DBuffer::Unlock2D"))?,
            None => buffer.Unlock().map_err(mf("IMFMediaBuffer::Unlock"))?,
        }
        copied
    }
}

fn nv12(sample: &IMFSample, l: &Layout) -> Result<Vec<u8>, MediaError> {
    copy_rows(
        sample,
        l.pitch,
        &[
            (l.y, l.height, l.x, l.width),
            (l.rows + l.y / 2, l.height / 2, l.x & !1, l.width),
        ],
    )
}

fn bgra(sample: &IMFSample, l: &Layout) -> Result<Vec<u8>, MediaError> {
    copy_rows(sample, l.pitch, &[(l.y, l.height, l.x * 4, l.width * 4)])
}

fn rotate(src: &[u8], w: usize, h: usize, unit: usize, degrees: u32) -> Vec<u8> {
    if degrees == 0 {
        return src.to_vec();
    }
    let mut out = vec![0u8; w * h * unit];
    let ow = if degrees == 180 { w } else { h };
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
    let mut out = rotate(&src[..luma], w, h, 1, degrees);
    out.extend(rotate(
        &src[luma..luma + luma / 2],
        w / 2,
        h / 2,
        2,
        degrees,
    ));
    out
}

fn memory_sample(data: &[u8], time: i64, duration: i64) -> Result<IMFSample, MediaError> {
    unsafe {
        let buffer = MFCreateMemoryBuffer(data.len() as u32).map_err(mf("MFCreateMemoryBuffer"))?;
        let mut ptr = std::ptr::null_mut();
        buffer
            .Lock(&mut ptr, None, None)
            .map_err(mf("IMFMediaBuffer::Lock"))?;
        std::ptr::copy_nonoverlapping(data.as_ptr(), ptr, data.len());
        buffer.Unlock().map_err(mf("IMFMediaBuffer::Unlock"))?;
        buffer
            .SetCurrentLength(data.len() as u32)
            .map_err(mf("SetCurrentLength"))?;
        let sample = MFCreateSample().map_err(mf("MFCreateSample"))?;
        sample.AddBuffer(&buffer).map_err(mf("AddBuffer"))?;
        sample.SetSampleTime(time).map_err(mf("SetSampleTime"))?;
        sample
            .SetSampleDuration(duration)
            .map_err(mf("SetSampleDuration"))?;
        Ok(sample)
    }
}

fn nearest(values: &[u32], wanted: u32) -> u32 {
    *values
        .iter()
        .min_by_key(|v| v.abs_diff(wanted))
        .expect("non-empty")
}

fn audio_types(
    source: &Source,
    stream: u32,
    spec: &AudioSpec,
) -> Result<(IMFMediaType, IMFMediaType), MediaError> {
    let native = source.native(stream)?;
    let source_rate =
        unsafe { native.GetUINT32(&MF_MT_AUDIO_SAMPLES_PER_SECOND) }.unwrap_or(48_000);
    let source_channels = unsafe { native.GetUINT32(&MF_MT_AUDIO_NUM_CHANNELS) }.unwrap_or(2);
    let rate = nearest(&AAC_SAMPLE_RATES, spec.sample_rate.unwrap_or(source_rate));
    let channels = spec.channels.unwrap_or(source_channels).clamp(1, 2);
    let pcm = media_type(
        &MFMediaType_Audio,
        &MFAudioFormat_PCM,
        &[
            (&MF_MT_AUDIO_BITS_PER_SAMPLE, 16),
            (&MF_MT_AUDIO_SAMPLES_PER_SECOND, rate.into()),
            (&MF_MT_AUDIO_NUM_CHANNELS, channels.into()),
            (&MF_MT_AUDIO_BLOCK_ALIGNMENT, (2 * channels).into()),
            (
                &MF_MT_AUDIO_AVG_BYTES_PER_SECOND,
                (2 * channels * rate).into(),
            ),
        ],
    )?;
    source.set_output(stream, &pcm, "SetCurrentMediaType(audio PCM)")?;
    let aac = media_type(
        &MFMediaType_Audio,
        &MFAudioFormat_AAC,
        &[
            (&MF_MT_AUDIO_BITS_PER_SAMPLE, 16),
            (&MF_MT_AUDIO_SAMPLES_PER_SECOND, rate.into()),
            (&MF_MT_AUDIO_NUM_CHANNELS, channels.into()),
            (
                &MF_MT_AUDIO_AVG_BYTES_PER_SECOND,
                nearest(&AAC_BYTE_RATES, (spec.bitrate / 8) as u32).into(),
            ),
        ],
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
                .map_err(mf("MFCreateSinkWriterFromURL"))?;
        Ok(Self {
            sink,
            lanes: Vec::new(),
        })
    }

    fn add(
        &mut self,
        stream: u32,
        output: &IMFMediaType,
        input: &IMFMediaType,
        params: Option<&IMFAttributes>,
        what: &'static str,
    ) -> Result<(), MediaError> {
        unsafe {
            let index = self.sink.AddStream(output).map_err(mf(what))?;
            self.sink
                .SetInputMediaType(index, input, params)
                .map_err(mf(what))?;
            self.lanes.push((stream, index));
        }
        Ok(())
    }

    fn run(
        self,
        source: &Source,
        mut map: impl FnMut(u32, IMFSample) -> Result<Option<IMFSample>, MediaError>,
    ) -> Result<(), MediaError> {
        unsafe { self.sink.BeginWriting() }.map_err(mf("BeginWriting"))?;
        let mut open = self.lanes.clone();
        while !open.is_empty() {
            let (stream, read) = source.read(ANY_STREAM)?;
            let Some(&(_, index)) = open.iter().find(|(s, _)| *s == stream) else {
                continue;
            };
            match read {
                Read::Sample(sample) => {
                    if let Some(sample) = map(stream, sample)? {
                        unsafe { self.sink.WriteSample(index, &sample) }
                            .map_err(mf("WriteSample"))?;
                    }
                }
                Read::Gap => {}
                Read::End => open.retain(|(s, _)| *s != stream),
            }
        }
        unsafe { self.sink.Finalize() }.map_err(mf("Finalize"))
    }
}

impl MediaBackend for System {
    fn probe(&self, data: &[u8]) -> Result<VideoInfo, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source", data)?)?;
        let native = source.native(source.video()?)?;
        let (width, height) =
            unpack(unsafe { native.GetUINT64(&MF_MT_FRAME_SIZE) }.map_err(mf("MF_MT_FRAME_SIZE"))?);
        let fps = unsafe { native.GetUINT64(&MF_MT_FRAME_RATE) }
            .ok()
            .map(unpack)
            .filter(|(_, d)| *d > 0)
            .map(|(n, d)| (f64::from(n) / f64::from(d)).round() as u32);
        let dur_us = source.duration_us();
        let audio = source
            .audio
            .and_then(|a| source.native(a).ok())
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
            rotation: source.rotation(),
            duration_ms: (dur_us > 0).then(|| (dur_us + 500) / 1000),
            bitrate: (dur_us > 0).then(|| data.len() as u64 * 8_000_000 / dur_us),
            fps,
            audio,
        })
    }

    fn transcode_video(&self, data: &[u8], spec: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source.mp4", data)?)?;
        let dst = scratch.path("out.mp4");
        let video = source.video()?;
        let (dw, dh) = if matches!(spec.rotation, 90 | 270) {
            (spec.height, spec.width)
        } else {
            (spec.width, spec.height)
        };
        let source_rate = unsafe { source.native(video)?.GetUINT64(&MF_MT_FRAME_RATE) }
            .map(unpack)
            .ok()
            .filter(|(n, d)| *n > 0 && *d > 0)
            .unwrap_or((30, 1));
        let rate = spec.fps.map_or(source_rate, |f| (f, 1));
        let progressive = MFVideoInterlace_Progressive.0 as u64;
        let decoded = media_type(
            &MFMediaType_Video,
            &MFVideoFormat_NV12,
            &[
                (&MF_MT_FRAME_SIZE, pack(dw, dh)),
                (&MF_MT_INTERLACE_MODE, progressive),
            ],
        )?;
        source.set_output(video, &decoded, "SetCurrentMediaType(video NV12)")?;
        let frame = [
            (&MF_MT_FRAME_SIZE, pack(spec.width, spec.height)),
            (&MF_MT_FRAME_RATE, pack(rate.0, rate.1)),
            (&MF_MT_PIXEL_ASPECT_RATIO, pack(1, 1)),
            (&MF_MT_INTERLACE_MODE, progressive),
        ];
        let input = media_type(
            &MFMediaType_Video,
            &MFVideoFormat_NV12,
            &[&frame[..], &[(&MF_MT_DEFAULT_STRIDE, spec.width.into())]].concat(),
        )?;
        let h264 = media_type(
            &MFMediaType_Video,
            &MFVideoFormat_H264,
            &[
                &frame[..],
                &[
                    (&MF_MT_AVG_BITRATE, spec.bitrate),
                    (&MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_Base.0 as u64),
                    (&MF_MT_MPEG2_LEVEL, eAVEncH264VLevel3_1.0 as u64),
                    (&MF_MT_MAX_KEYFRAME_SPACING, spec.gop.into()),
                ],
            ]
            .concat(),
        )?;
        let params = attributes(&[(&CODECAPI_AVEncMPVGOPSize, spec.gop)])?;
        let mut writer = Writer::new(&dst)?;
        writer.add(video, &h264, &input, Some(&params), "H.264 encoder setup")?;
        let audio = source.audio.zip(spec.audio.as_ref());
        source.select(&[Some(video), audio.map(|(a, _)| a)])?;
        if let Some((stream, audio)) = audio {
            let (pcm, aac) = audio_types(&source, stream, audio)?;
            writer.add(stream, &aac, &pcm, None, "AAC encoder setup")?;
        }
        let (w, h) = (dw as usize, dh as usize);
        let mut last_slot = None;
        writer.run(&source, |stream, sample| {
            if stream != video {
                return Ok(Some(sample));
            }
            let time = unsafe { sample.GetSampleTime() }.map_err(mf("GetSampleTime"))?;
            let (time, duration) = match spec.fps {
                Some(fps) => {
                    let fps = i64::from(fps);
                    let slot = (time * fps + 10_000) / SECOND;
                    if last_slot.is_some_and(|last| slot <= last) {
                        return Ok(None);
                    }
                    last_slot = Some(slot);
                    (slot * SECOND / fps, SECOND / fps)
                }
                None => (time, unsafe { sample.GetSampleDuration() }.unwrap_or(0)),
            };
            let layout = Layout::current(&source, video, 1)?;
            if (layout.width, layout.height) != (w, h) {
                return Err(failed(format!(
                    "Media Foundation decoded {}x{} instead of {w}x{h}",
                    layout.width, layout.height
                )));
            }
            let pixels = rotate_nv12(&nv12(&sample, &layout)?, w, h, spec.rotation);
            memory_sample(&pixels, time, duration).map(Some)
        })?;
        Scratch::read(&dst)
    }

    fn frame(&self, data: &[u8], seconds: f64) -> Result<DynamicImage, MediaError> {
        start()?;
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source.mp4", data)?)?;
        let video = source.video()?;
        source.select(&[Some(video)])?;
        let degrees = mp4::probe(data).map_or_else(|| source.rotation(), |i| i.rotation);
        let rgb = media_type(&MFMediaType_Video, &MFVideoFormat_RGB32, &[])?;
        source.set_output(video, &rgb, "SetCurrentMediaType(video RGB32)")?;
        let target = (seconds * SECOND as f64) as i64;
        let position = PROPVARIANT::from(target);
        unsafe { source.reader.SetCurrentPosition(&GUID::zeroed(), &position) }
            .map_err(mf("SetCurrentPosition"))?;
        let mut last = None;
        let sample = loop {
            match source.read(video)?.1 {
                Read::Sample(s) => {
                    let end = unsafe {
                        s.GetSampleTime().unwrap_or(0) + s.GetSampleDuration().unwrap_or(0)
                    };
                    if end > target {
                        break s;
                    }
                    last = Some(s);
                }
                Read::Gap => {}
                Read::End => break last.ok_or_else(|| failed("no video frame"))?,
            }
        };
        let layout = Layout::current(&source, video, 4)?;
        let (w, h) = (layout.width as u32, layout.height as u32);
        let (nw, nh) = unpack(
            unsafe { source.native(video)?.GetUINT64(&MF_MT_FRAME_SIZE) }
                .map_err(mf("MF_MT_FRAME_SIZE"))?,
        );
        let degrees = if matches!(degrees, 90 | 270) && nw != nh && (w, h) == (nh, nw) {
            0
        } else {
            degrees
        };
        let upright = rotate(&bgra(&sample, &layout)?, w as usize, h as usize, 4, degrees);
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
