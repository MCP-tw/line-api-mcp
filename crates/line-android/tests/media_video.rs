use image::DynamicImage;
use line_android::media::os::MediaBackend;
use line_android::media::video::{self, AudioTrack, TranscodeSpec, VideoInfo};
use line_android::media::{image as img, mp4, MediaError};
use serde_json::{json, Value};

fn fixture() -> Value {
    serde_json::from_str::<Value>(include_str!("../../../fixtures/media.json")).unwrap()["video"]
        .clone()
}

fn file(name: &str) -> Vec<u8> {
    std::fs::read(format!(
        "{}/../../fixtures/media/{name}",
        env!("CARGO_MANIFEST_DIR")
    ))
    .unwrap()
}

fn info_json(i: &VideoInfo) -> Value {
    json!({
        "width": i.width, "height": i.height, "rotation": i.rotation, "duration_ms": i.duration_ms,
        "bitrate": i.bitrate, "fps": i.fps,
        "audio": i.audio.as_ref().map(|a| json!({"bitrate": a.bitrate, "sample_rate": a.sample_rate, "channels": a.channels})),
    })
}

fn info_from(v: &Value) -> VideoInfo {
    VideoInfo {
        width: v["width"].as_u64().unwrap() as u32,
        height: v["height"].as_u64().unwrap() as u32,
        rotation: v["rotation"].as_u64().unwrap() as u32,
        duration_ms: v["duration_ms"].as_u64(),
        bitrate: v["bitrate"].as_u64(),
        fps: v["fps"].as_u64().map(|f| f as u32),
        audio: v["audio"].as_object().map(|a| AudioTrack {
            bitrate: a["bitrate"].as_u64(),
            sample_rate: a["sample_rate"].as_u64().map(|r| r as u32),
            channels: a["channels"].as_u64().map(|c| c as u32),
        }),
    }
}

fn spec_json(s: &TranscodeSpec, keyframe_interval: u32) -> Value {
    json!({
        "width": s.width, "height": s.height, "fps": s.fps, "bitrate": s.bitrate, "gop": s.gop,
        "keyframe_interval": keyframe_interval, "profile": video::PROFILE, "level": video::LEVEL,
        "pix_fmt": video::PIXEL_FORMAT,
        "audio": s.audio.as_ref().map(|a| json!({"bitrate": a.bitrate, "sample_rate": a.sample_rate, "channels": a.channels})),
    })
}

#[test]
fn policy_matches_python() {
    for case in fixture()["policy"].as_array().unwrap() {
        let raw = case[0].as_str();
        let map: serde_json::Map<String, Value> = video::policy_map(raw)
            .into_iter()
            .map(|(k, v)| (k, Value::String(v)))
            .collect();
        assert_eq!(Value::Object(map), case[1], "{raw:?}");
        let p = video::policy(raw);
        let got = json!({"width": p.width, "height": p.height, "bitrate": p.bitrate, "fps": p.fps,
                         "profile": p.profile, "level": p.level, "iframe_interval": p.iframe_interval});
        assert_eq!(got, case[2], "{raw:?}");
    }
}

#[test]
fn target_size_matches_python() {
    for c in fixture()["target_size"].as_array().unwrap() {
        let n = |i: usize| c[i].as_i64().unwrap();
        let got = video::target_size(
            n(0) as u32,
            n(1) as u32,
            n(2) as i32,
            n(3) as i32,
            n(4) as i32,
        );
        assert_eq!(json!([got.0, got.1]), c[5], "{c}");
    }
}

#[test]
fn transcode_spec_matches_ffmpeg_arguments() {
    for case in fixture()["spec"].as_array().unwrap() {
        let policy = video::policy(case["policy"].as_str());
        let spec = video::transcode_spec(&info_from(&case["info"]), &policy);
        assert_eq!(
            spec_json(&spec, spec.keyframe_interval),
            case["spec"],
            "{case}"
        );
    }
}

#[test]
fn probe_matches_ffprobe() {
    for case in fixture()["probe"].as_array().unwrap() {
        let data = file(case["file"].as_str().unwrap());
        let got = mp4::probe(&data).map(|i| info_json(&i));
        assert_eq!(got.unwrap_or(Value::Null), case["info"], "{}", case["file"]);
    }
}

#[test]
fn density_and_fit_match_python() {
    let fx = fixture();
    for c in fx["dimension_px"].as_array().unwrap() {
        assert_eq!(
            u64::from(video::dimension_px(
                c[0].as_f64().unwrap(),
                c[1].as_u64().unwrap() as u32
            )),
            c[2].as_u64().unwrap(),
            "{c}"
        );
    }
    for c in fx["fit_within"].as_array().unwrap() {
        let n = |i: usize| c[i].as_u64().unwrap() as u32;
        let got = img::fit_within(n(0), n(1), n(2), n(2));
        assert_eq!(json!([got.0, got.1]), c[3], "{c}");
    }
    assert_eq!(video::MAX_BYTES as u64, fx["max_bytes"].as_u64().unwrap());
    assert_eq!(video::THUMBNAIL_DP, fx["thumb_dp"].as_f64().unwrap());
}

struct Stub(Vec<u8>);

impl MediaBackend for Stub {
    fn probe(&self, _: &[u8]) -> Result<VideoInfo, MediaError> {
        Ok(VideoInfo {
            width: 0,
            ..VideoInfo::default()
        })
    }

    fn transcode_video(&self, _: &[u8], _: &TranscodeSpec) -> Result<Vec<u8>, MediaError> {
        Ok(self.0.clone())
    }

    fn frame(&self, _: &[u8], _: f64) -> Result<DynamicImage, MediaError> {
        Ok(DynamicImage::new_rgb8(1920, 1080))
    }
}

#[test]
fn transcode_moves_moov_first_and_probe_rejects_non_video() {
    let clip = file("land_audio.mp4");
    let info = mp4::probe(&clip).unwrap();
    let out = video::transcode(&clip, &info, &video::policy(None), &Stub(clip.clone())).unwrap();
    assert_eq!(Some(out.data.clone()), mp4::faststart(&clip));
    assert_eq!((out.spec.width, out.spec.height), (960, 540));
    let err = video::probe(b"RIFF....AVI ", &Stub(Vec::new())).unwrap_err();
    assert_eq!(err.to_string(), "no video track with a size: not a video");
    assert!(video::probe(&file("voice.m4a"), &Stub(Vec::new())).is_err());
    let (thumb, px) = video::thumbnail(
        &file("portrait_silent.mp4"),
        Some(1000),
        320,
        &Stub(Vec::new()),
    )
    .unwrap();
    let decoded = image::load_from_memory(&thumb).unwrap();
    assert_eq!((px, decoded.width(), decoded.height()), (480, 480, 270));
    let (cover, _) =
        video::thumbnail(&file("cover.mp4"), Some(1000), 160, &Stub(Vec::new())).unwrap();
    assert_eq!(image::load_from_memory(&cover).unwrap().width(), 64);
}

mod system {
    use super::*;
    use line_android::media::os;

    fn transcoded(name: &str) -> (Value, VideoInfo, video::Transcoded) {
        let case = fixture()["probe"]
            .as_array()
            .unwrap()
            .iter()
            .find(|c| c["file"] == name)
            .unwrap()
            .clone();
        let data = file(name);
        let info = video::probe(&data, os::system()).unwrap();
        let out = video::transcode(&data, &info, &video::policy(None), os::system()).unwrap();
        (case, info, out)
    }

    fn check(name: &str) {
        let (_, info, out) = transcoded(name);
        let format = mp4::video_format(&out.data).unwrap();
        assert_eq!(format.codec, "avc1", "{name}");
        assert_eq!((format.profile, format.level), (66, 31), "{name}");
        assert_eq!(
            (format.width, format.height, format.rotation),
            (out.spec.width, out.spec.height, 0),
            "{name}"
        );
        let fps = out.spec.fps.or(info.fps).unwrap();
        let frames = format.frames as i64;
        assert!(
            (frames - i64::from(fps)).abs() <= 2,
            "{name}: {frames} frames at {fps} fps"
        );
        let sync = format.sync_samples.unwrap_or_default();
        assert_eq!(sync.first(), Some(&1), "{name}");
        assert!(
            sync.windows(2).all(|w| w[1] - w[0] <= out.spec.gop),
            "{name}: {sync:?}"
        );
        let top: Vec<[u8; 4]> = mp4::boxes(&out.data, 0, out.data.len())
            .map(|(k, ..)| k)
            .collect();
        assert!(
            top.iter().position(|k| k == b"moov") < top.iter().position(|k| k == b"mdat"),
            "{name}"
        );
        let probed = mp4::probe(&out.data).unwrap();
        assert!(
            probed.bitrate.unwrap() < out.spec.bitrate * 2 + 200_000,
            "{name}: {probed:?}"
        );
        match (&out.spec.audio, mp4::audio_format(&out.data)) {
            (Some(spec), Some((codec, track))) => {
                assert_eq!(codec, "mp4a", "{name}");
                assert_eq!(track.sample_rate, spec.sample_rate, "{name}");
                assert_eq!(track.channels, spec.channels, "{name}");
            }
            (None, None) => {}
            (spec, got) => panic!("{name}: {spec:?} vs {got:?}"),
        }
    }

    fn assert_similar(name: &str, frame: &image::RgbImage, want: &Value) {
        let (w, h) = (frame.width() as usize, frame.height() as usize);
        let mut grid = [[0u64; 3]; 16];
        for (x, y, p) in frame.enumerate_pixels() {
            let cell = &mut grid[(y as usize * 4 / h) * 4 + x as usize * 4 / w];
            for (sum, v) in cell.iter_mut().zip(p.0) {
                *sum += u64::from(v);
            }
        }
        let per_cell = (w * h / 16) as u64;
        for (cell, want_cell) in grid.iter().zip(want.as_array().unwrap()) {
            for (sum, v) in cell.iter().zip(want_cell.as_array().unwrap()) {
                let diff = (sum / per_cell) as i64 - v.as_i64().unwrap();
                assert!(diff.abs() <= 64, "{name}: {grid:?} vs {want}");
            }
        }
    }

    #[test]
    fn transcodes_landscape_with_audio() {
        check("land_audio.mp4");
    }

    #[test]
    fn transcodes_rotated_upright() {
        let (case, _, out) = transcoded("rot90.mp4");
        assert_eq!((out.spec.width, out.spec.height), (540, 960));
        let frame = os::system().frame(&out.data, 0.0).unwrap().to_rgb8();
        assert_similar("rot90.mp4 transcoded", &frame, &case["frame_grid"]);
        check("rot90.mp4");
    }

    #[test]
    fn transcodes_portrait_and_quicktime() {
        check("portrait_silent.mp4");
        check("mono.mov");
    }

    #[test]
    fn reordered_frames_keep_their_order() {
        let data = file("bframes.mp4");
        let info = video::probe(&data, os::system()).unwrap();
        let out = video::transcode(&data, &info, &video::policy(None), os::system()).unwrap();
        let brightness: Vec<u8> = [0.0, 0.2, 0.4, 0.6, 0.8]
            .iter()
            .map(|t| {
                let frame = os::system().frame(&out.data, *t).unwrap();
                frame.to_luma8().get_pixel(160, 90).0[0]
            })
            .collect();
        assert!(
            brightness.windows(2).all(|w| w[1] > w[0] + 15),
            "{brightness:?}"
        );
    }

    #[test]
    fn frames_are_upright_and_similar() {
        for case in fixture()["probe"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|c| !c["frame_size"].is_null())
        {
            let name = case["file"].as_str().unwrap();
            let data = file(name);
            let frame = video::frame(&data, mp4::probe(&data).unwrap().duration_ms, os::system())
                .unwrap()
                .to_rgb8();
            assert_eq!(
                json!([frame.width(), frame.height()]),
                case["frame_size"],
                "{name}"
            );
            assert_similar(name, &frame, &case["frame_grid"]);
        }
    }
}
