#![allow(deprecated)]

use std::ffi::c_void;
use std::path::Path;
use std::time::Duration;

use image::{DynamicImage, RgbaImage};
use objc2::rc::{autoreleasepool, Retained};
use objc2::runtime::{AnyObject, ProtocolObject};
use objc2_av_foundation::{
    AVAssetReader, AVAssetReaderOutput, AVAssetReaderStatus, AVAssetReaderTrackOutput,
    AVAssetReaderVideoCompositionOutput, AVAssetTrack, AVAssetWriter, AVAssetWriterInput,
    AVAssetWriterStatus, AVFileType, AVFileTypeAppleM4A, AVFileTypeMPEG4, AVMediaType,
    AVMediaTypeAudio, AVMediaTypeVideo, AVMutableVideoComposition,
    AVMutableVideoCompositionInstruction, AVMutableVideoCompositionLayerInstruction, AVURLAsset,
    AVVideoAllowFrameReorderingKey, AVVideoAverageBitRateKey, AVVideoCodecKey,
    AVVideoCodecTypeH264, AVVideoCompressionPropertiesKey, AVVideoExpectedSourceFrameRateKey,
    AVVideoHeightKey, AVVideoMaxKeyFrameIntervalDurationKey, AVVideoMaxKeyFrameIntervalKey,
    AVVideoProfileLevelH264Baseline31, AVVideoProfileLevelKey, AVVideoScalingModeKey,
    AVVideoScalingModeResize, AVVideoWidthKey,
};
use objc2_core_foundation::{CGAffineTransform, CGSize};
use objc2_core_media::{kCMTimePositiveInfinity, kCMTimeZero, CMTime, CMTimeFlags, CMTimeRange};
use objc2_core_video::{
    CVPixelBufferGetBaseAddress, CVPixelBufferGetBytesPerRow, CVPixelBufferGetHeight,
    CVPixelBufferGetWidth, CVPixelBufferLockBaseAddress, CVPixelBufferLockFlags,
    CVPixelBufferUnlockBaseAddress,
};
use objc2_foundation::{ns_string, NSArray, NSDictionary, NSError, NSNumber, NSString, NSURL};

use super::scratch::{failed, Scratch};
use super::MediaBackend;
use crate::media::video::{AudioSpec, TranscodeSpec, VideoInfo};
use crate::media::MediaError;

const PIXEL_420V: i64 = 0x3432_3076;
const PIXEL_BGRA: i64 = 0x4247_5241;
const FORMAT_LPCM: i64 = 0x6C70_636D;
const FORMAT_AAC: i64 = 0x6161_6320;
const DEFAULT_SAMPLE_RATE: u32 = 44_100;
const DEFAULT_CHANNELS: u32 = 2;

pub struct System;

type Settings = Retained<NSDictionary<NSString, AnyObject>>;

fn settings(pairs: &[(&NSString, Retained<AnyObject>)]) -> Settings {
    let keys: Vec<&NSString> = pairs.iter().map(|(k, _)| *k).collect();
    let values: Vec<Retained<AnyObject>> = pairs.iter().map(|(_, v)| v.clone()).collect();
    NSDictionary::from_retained_objects(&keys, &values)
}

fn int(v: impl Into<i64>) -> Retained<AnyObject> {
    NSNumber::numberWithLongLong(v.into()).into()
}

fn flag(v: bool) -> Retained<AnyObject> {
    NSNumber::numberWithBool(v).into()
}

fn object<T: objc2::Message>(v: &T) -> Retained<AnyObject>
where
    Retained<T>: Into<Retained<AnyObject>>,
{
    v.retain().into()
}

fn constant<T: ?Sized>(v: Option<&'static T>) -> Result<&'static T, MediaError> {
    v.ok_or_else(|| failed("AVFoundation constant unavailable"))
}

fn ns_error(e: Option<Retained<NSError>>, what: &str) -> MediaError {
    let detail = e
        .map(|e| e.localizedDescription().to_string())
        .unwrap_or_else(|| "unknown error".into());
    MediaError::Failed(format!("{what} failed: {detail}"))
}

fn url(path: &Path) -> Retained<NSURL> {
    NSURL::fileURLWithPath(&NSString::from_str(&path.to_string_lossy()))
}

struct Source {
    asset: Retained<AVURLAsset>,
}

impl Source {
    fn open(path: &Path) -> Self {
        Self {
            asset: unsafe { AVURLAsset::URLAssetWithURL_options(&url(path), None) },
        }
    }

    fn track(
        &self,
        kind: Option<&'static AVMediaType>,
    ) -> Result<Option<Retained<AVAssetTrack>>, MediaError> {
        Ok(unsafe { self.asset.tracksWithMediaType(constant(kind)?) }.firstObject())
    }

    fn reader(&self) -> Result<Retained<AVAssetReader>, MediaError> {
        unsafe { AVAssetReader::assetReaderWithAsset_error(&self.asset) }
            .map_err(|e| ns_error(Some(e), "AVAssetReader"))
    }

    fn video_output(
        &self,
        track: &AVAssetTrack,
        pixel_format: i64,
        fps: Option<u32>,
    ) -> Retained<AVAssetReaderOutput> {
        unsafe {
            let (transform, size) = upright(track.preferredTransform(), track.naturalSize());
            let layer = AVMutableVideoCompositionLayerInstruction::videoCompositionLayerInstructionWithAssetTrack(track);
            layer.setTransform_atTime(transform, kCMTimeZero);
            let instruction = AVMutableVideoCompositionInstruction::videoCompositionInstruction();
            instruction.setTimeRange(CMTimeRange::new(kCMTimeZero, self.asset.duration()));
            instruction.setLayerInstructions(&NSArray::from_retained_slice(&[
                Retained::into_super(layer),
            ]));
            let composition = AVMutableVideoComposition::videoComposition();
            composition.setRenderSize(size);
            composition.setInstructions(&NSArray::from_retained_slice(&[
                ProtocolObject::from_retained(instruction),
            ]));
            let source_frame = track.minFrameDuration();
            let frame = match fps {
                Some(fps) => CMTime::new(1, fps as i32),
                None if source_frame.flags.contains(CMTimeFlags::Valid)
                    && source_frame.value > 0 =>
                {
                    source_frame
                }
                None => CMTime::new(1, 30),
            };
            composition.setFrameDuration(frame);
            let output = AVAssetReaderVideoCompositionOutput::assetReaderVideoCompositionOutputWithVideoTracks_videoSettings(
                &NSArray::from_slice(&[track]),
                Some(&settings(&[(ns_string!("PixelFormatType"), int(pixel_format))])),
            );
            output.setVideoComposition(Some(&composition));
            Retained::into_super(output)
        }
    }
}

fn upright(t: CGAffineTransform, size: CGSize) -> (CGAffineTransform, CGSize) {
    let corners = [
        (0.0, 0.0),
        (size.width, 0.0),
        (0.0, size.height),
        (size.width, size.height),
    ];
    let points = corners.map(|(x, y)| (t.a * x + t.c * y + t.tx, t.b * x + t.d * y + t.ty));
    let (min_x, max_x) = points.iter().fold((f64::MAX, f64::MIN), |(lo, hi), p| {
        (lo.min(p.0), hi.max(p.0))
    });
    let (min_y, max_y) = points.iter().fold((f64::MAX, f64::MIN), |(lo, hi), p| {
        (lo.min(p.1), hi.max(p.1))
    });
    let fixed = CGAffineTransform {
        tx: t.tx - min_x,
        ty: t.ty - min_y,
        ..t
    };
    (
        fixed,
        CGSize {
            width: (max_x - min_x).round(),
            height: (max_y - min_y).round(),
        },
    )
}

fn audio_output(track: &AVAssetTrack, rate: u32, channels: u32) -> Retained<AVAssetReaderOutput> {
    let pcm = settings(&[
        (ns_string!("AVFormatIDKey"), int(FORMAT_LPCM)),
        (ns_string!("AVSampleRateKey"), int(rate)),
        (ns_string!("AVNumberOfChannelsKey"), int(channels)),
        (ns_string!("AVLinearPCMBitDepthKey"), int(16)),
        (ns_string!("AVLinearPCMIsFloatKey"), flag(false)),
        (ns_string!("AVLinearPCMIsBigEndianKey"), flag(false)),
        (ns_string!("AVLinearPCMIsNonInterleaved"), flag(false)),
    ]);
    unsafe {
        Retained::into_super(
            AVAssetReaderTrackOutput::assetReaderTrackOutputWithTrack_outputSettings(
                track,
                Some(&pcm),
            ),
        )
    }
}

#[repr(C)]
struct StreamDescription {
    sample_rate: f64,
    format: u32,
    flags: u32,
    bytes_per_packet: u32,
    frames_per_packet: u32,
    bytes_per_frame: u32,
    channels: u32,
    bits_per_channel: u32,
    reserved: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct ValueRange {
    min: f64,
    max: f64,
}

#[link(name = "AudioToolbox", kind = "framework")]
extern "C" {
    fn AudioConverterNew(
        from: *const StreamDescription,
        to: *const StreamDescription,
        out: *mut *mut c_void,
    ) -> i32;
    fn AudioConverterGetPropertyInfo(
        converter: *mut c_void,
        id: u32,
        size: *mut u32,
        writable: *mut u8,
    ) -> i32;
    fn AudioConverterGetProperty(
        converter: *mut c_void,
        id: u32,
        size: *mut u32,
        data: *mut c_void,
    ) -> i32;
    fn AudioConverterDispose(converter: *mut c_void) -> i32;
}

const APPLICABLE_ENCODE_BITRATES: u32 = u32::from_be_bytes(*b"aebr");

fn aac_bitrates(rate: u32, channels: u32) -> Vec<ValueRange> {
    let pcm = StreamDescription {
        sample_rate: f64::from(rate),
        format: FORMAT_LPCM as u32,
        flags: 0xC,
        bytes_per_packet: 2 * channels,
        frames_per_packet: 1,
        bytes_per_frame: 2 * channels,
        channels,
        bits_per_channel: 16,
        reserved: 0,
    };
    let aac = StreamDescription {
        sample_rate: f64::from(rate),
        format: FORMAT_AAC as u32,
        flags: 0,
        bytes_per_packet: 0,
        frames_per_packet: 1024,
        bytes_per_frame: 0,
        channels,
        bits_per_channel: 0,
        reserved: 0,
    };
    unsafe {
        let mut converter = std::ptr::null_mut();
        if AudioConverterNew(&pcm, &aac, &mut converter) != 0 {
            return Vec::new();
        }
        let mut size = 0u32;
        let mut ranges = Vec::new();
        if AudioConverterGetPropertyInfo(
            converter,
            APPLICABLE_ENCODE_BITRATES,
            &mut size,
            std::ptr::null_mut(),
        ) == 0
        {
            ranges = vec![ValueRange::default(); size as usize / size_of::<ValueRange>()];
            if AudioConverterGetProperty(
                converter,
                APPLICABLE_ENCODE_BITRATES,
                &mut size,
                ranges.as_mut_ptr().cast(),
            ) != 0
            {
                ranges.clear();
            }
        }
        AudioConverterDispose(converter);
        ranges
    }
}

fn encodable_bitrate(wanted: u64, rate: u32, channels: u32) -> u64 {
    let wanted = wanted as f64;
    let ranges = aac_bitrates(rate, channels);
    if ranges.iter().any(|r| r.min <= wanted && wanted <= r.max) {
        return wanted as u64;
    }
    let below = ranges
        .iter()
        .filter(|r| r.max <= wanted)
        .map(|r| r.max)
        .fold(None, |m: Option<f64>, v| Some(m.map_or(v, |m| m.max(v))));
    let lowest = ranges
        .iter()
        .map(|r| r.min)
        .fold(None, |m: Option<f64>, v| Some(m.map_or(v, |m| m.min(v))));
    below.or(lowest).map_or(wanted as u64, |v| v as u64)
}

fn aac_settings(spec: &AudioSpec) -> (u32, u32, Settings) {
    let rate = spec.sample_rate.unwrap_or(DEFAULT_SAMPLE_RATE);
    let channels = spec.channels.unwrap_or(DEFAULT_CHANNELS);
    let bitrate = encodable_bitrate(spec.bitrate, rate, channels);
    let aac = settings(&[
        (ns_string!("AVFormatIDKey"), int(FORMAT_AAC)),
        (ns_string!("AVSampleRateKey"), int(rate)),
        (ns_string!("AVNumberOfChannelsKey"), int(channels)),
        (ns_string!("AVEncoderBitRateKey"), int(bitrate as i64)),
    ]);
    (rate, channels, aac)
}

fn h264_settings(spec: &TranscodeSpec) -> Result<Settings, MediaError> {
    let mut compression = vec![
        (
            constant(unsafe { AVVideoAverageBitRateKey })?,
            int(spec.bitrate as i64),
        ),
        (
            constant(unsafe { AVVideoProfileLevelKey })?,
            object(constant(unsafe { AVVideoProfileLevelH264Baseline31 })?),
        ),
        (
            constant(unsafe { AVVideoMaxKeyFrameIntervalKey })?,
            int(spec.gop),
        ),
        (
            constant(unsafe { AVVideoMaxKeyFrameIntervalDurationKey })?,
            int(spec.keyframe_interval),
        ),
        (
            constant(unsafe { AVVideoAllowFrameReorderingKey })?,
            flag(false),
        ),
    ];
    if let Some(fps) = spec.fps {
        compression.push((
            constant(unsafe { AVVideoExpectedSourceFrameRateKey })?,
            int(fps),
        ));
    }
    Ok(settings(&[
        (
            constant(unsafe { AVVideoCodecKey })?,
            object(constant(unsafe { AVVideoCodecTypeH264 })?),
        ),
        (constant(unsafe { AVVideoWidthKey })?, int(spec.width)),
        (constant(unsafe { AVVideoHeightKey })?, int(spec.height)),
        (
            constant(unsafe { AVVideoScalingModeKey })?,
            object(constant(unsafe { AVVideoScalingModeResize })?),
        ),
        (
            constant(unsafe { AVVideoCompressionPropertiesKey })?,
            settings(&compression).into(),
        ),
    ]))
}

struct Lane {
    output: Retained<AVAssetReaderOutput>,
    input: Retained<AVAssetWriterInput>,
    done: bool,
}

struct Job {
    reader: Retained<AVAssetReader>,
    writer: Retained<AVAssetWriter>,
    lanes: Vec<Lane>,
}

impl Job {
    fn new(
        source: &Source,
        dst: &Path,
        file_type: Option<&'static AVFileType>,
    ) -> Result<Self, MediaError> {
        let writer = unsafe {
            AVAssetWriter::assetWriterWithURL_fileType_error(&url(dst), constant(file_type)?)
        }
        .map_err(|e| ns_error(Some(e), "AVAssetWriter"))?;
        unsafe { writer.setShouldOptimizeForNetworkUse(false) };
        Ok(Self {
            reader: source.reader()?,
            writer,
            lanes: Vec::new(),
        })
    }

    fn lane(
        &mut self,
        output: Retained<AVAssetReaderOutput>,
        kind: Option<&'static AVMediaType>,
        settings: &Settings,
    ) -> Result<(), MediaError> {
        unsafe {
            let input = AVAssetWriterInput::assetWriterInputWithMediaType_outputSettings(
                constant(kind)?,
                Some(settings),
            );
            input.setExpectsMediaDataInRealTime(false);
            if !self.reader.canAddOutput(&output) || !self.writer.canAddInput(&input) {
                return Err(failed(
                    "AVFoundation cannot use these output settings for this file",
                ));
            }
            self.reader.addOutput(&output);
            self.writer.addInput(&input);
            self.lanes.push(Lane {
                output,
                input,
                done: false,
            });
        }
        Ok(())
    }

    fn run(mut self, dst: &Path) -> Result<Vec<u8>, MediaError> {
        unsafe {
            if !self.writer.startWriting() {
                return Err(ns_error(self.writer.error(), "AVAssetWriter"));
            }
            if !self.reader.startReading() {
                return Err(ns_error(self.reader.error(), "AVAssetReader"));
            }
            self.writer.startSessionAtSourceTime(kCMTimeZero);
            while self.lanes.iter().any(|l| !l.done) {
                let progressed = autoreleasepool(|_| self.pump())?;
                if self.reader.status() == AVAssetReaderStatus::Failed {
                    self.writer.cancelWriting();
                    return Err(ns_error(self.reader.error(), "AVAssetReader"));
                }
                if !progressed {
                    std::thread::sleep(Duration::from_millis(1));
                }
            }
            if !self.writer.finishWriting()
                || self.writer.status() != AVAssetWriterStatus::Completed
            {
                return Err(ns_error(self.writer.error(), "AVAssetWriter"));
            }
        }
        Scratch::read(dst)
    }

    unsafe fn pump(&mut self) -> Result<bool, MediaError> {
        let mut progressed = false;
        for lane in self.lanes.iter_mut().filter(|l| !l.done) {
            while lane.input.isReadyForMoreMediaData() {
                progressed = true;
                match lane.output.copyNextSampleBuffer() {
                    Some(buffer) => {
                        if !lane.input.appendSampleBuffer(&buffer) {
                            return Err(ns_error(self.writer.error(), "AVAssetWriter"));
                        }
                    }
                    None => {
                        lane.input.markAsFinished();
                        lane.done = true;
                        break;
                    }
                }
            }
        }
        Ok(progressed)
    }
}

impl MediaBackend for System {
    fn probe(&self, _: &[u8]) -> Result<VideoInfo, MediaError> {
        Err(MediaError::Unsupported(
            "not an MP4 or QuickTime video".into(),
        ))
    }

    fn transcode_video(&self, data: &[u8], spec: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source.mp4", data)?);
        let dst = scratch.path("out.mp4");
        let video = source
            .track(unsafe { AVMediaTypeVideo })?
            .ok_or_else(|| failed("no video track"))?;
        let mut job = Job::new(&source, &dst, unsafe { AVFileTypeMPEG4 })?;
        job.lane(
            source.video_output(&video, PIXEL_420V, spec.fps),
            unsafe { AVMediaTypeVideo },
            &h264_settings(spec)?,
        )?;
        if let (Some(audio), Some(track)) =
            (&spec.audio, source.track(unsafe { AVMediaTypeAudio })?)
        {
            let (rate, channels, aac) = aac_settings(audio);
            job.lane(
                audio_output(&track, rate, channels),
                unsafe { AVMediaTypeAudio },
                &aac,
            )?;
        }
        job.run(&dst)
    }

    fn transcode_audio(&self, data: &[u8], spec: &AudioSpec) -> Result<Vec<u8>, MediaError> {
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source.m4a", data)?);
        let dst = scratch.path("out.m4a");
        let track = source
            .track(unsafe { AVMediaTypeAudio })?
            .ok_or_else(|| failed("no audio track"))?;
        let mut job = Job::new(&source, &dst, unsafe { AVFileTypeAppleM4A })?;
        let (rate, channels, aac) = aac_settings(spec);
        job.lane(
            audio_output(&track, rate, channels),
            unsafe { AVMediaTypeAudio },
            &aac,
        )?;
        job.run(&dst)
    }

    fn frame(&self, data: &[u8], seconds: f64) -> Result<DynamicImage, MediaError> {
        let scratch = Scratch::new()?;
        let source = Source::open(&scratch.file("source.mp4", data)?);
        let video = source
            .track(unsafe { AVMediaTypeVideo })?
            .ok_or_else(|| failed("no video track"))?;
        let reader = source.reader()?;
        let output = source.video_output(&video, PIXEL_BGRA, None);
        unsafe {
            reader.setTimeRange(CMTimeRange::new(
                CMTime::with_seconds(seconds, 600),
                kCMTimePositiveInfinity,
            ));
            reader.addOutput(&output);
            if !reader.startReading() {
                return Err(ns_error(reader.error(), "AVAssetReader"));
            }
            let buffer = output
                .copyNextSampleBuffer()
                .ok_or_else(|| ns_error(reader.error(), "reading a video frame"))?;
            let pixels = buffer
                .image_buffer()
                .ok_or_else(|| failed("no image in the video frame"))?;
            CVPixelBufferLockBaseAddress(&pixels, CVPixelBufferLockFlags::ReadOnly);
            let (w, h, row) = (
                CVPixelBufferGetWidth(&pixels),
                CVPixelBufferGetHeight(&pixels),
                CVPixelBufferGetBytesPerRow(&pixels),
            );
            let base = CVPixelBufferGetBaseAddress(&pixels).cast::<u8>();
            let bgra = std::slice::from_raw_parts(base, row * h);
            let image = RgbaImage::from_fn(w as u32, h as u32, |x, y| {
                let p = y as usize * row + x as usize * 4;
                image::Rgba([bgra[p + 2], bgra[p + 1], bgra[p], 255])
            });
            CVPixelBufferUnlockBaseAddress(&pixels, CVPixelBufferLockFlags::ReadOnly);
            reader.cancelReading();
            Ok(DynamicImage::ImageRgba8(image))
        }
    }
}
