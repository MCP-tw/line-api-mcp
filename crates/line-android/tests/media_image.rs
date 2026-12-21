use image::ImageFormat;
use line_android::media::image::{self as img, exif};
use line_android::media::MediaError;
use serde_json::Value;
use sha2::{Digest, Sha256};

fn fixture() -> Value {
    serde_json::from_str::<Value>(include_str!("../../../fixtures/media.json")).unwrap()["image"]
        .clone()
}

fn file(name: &str) -> Vec<u8> {
    std::fs::read(format!(
        "{}/../../fixtures/media/{name}",
        env!("CARGO_MANIFEST_DIR")
    ))
    .unwrap()
}

fn sha(data: &[u8]) -> String {
    hex::encode(Sha256::digest(data))
}

fn format_name(f: ImageFormat) -> &'static str {
    match f {
        ImageFormat::Jpeg => "JPEG",
        ImageFormat::Png => "PNG",
        ImageFormat::Gif => "GIF",
        ImageFormat::Bmp => "BMP",
        ImageFormat::WebP => "WEBP",
        _ => "?",
    }
}

fn check(out: &[u8], want: &Value, label: &str) {
    let decoded = image::load_from_memory(out).unwrap();
    assert_eq!(
        format_name(image::guess_format(out).unwrap()),
        want["format"],
        "{label}"
    );
    assert_eq!(
        [decoded.width(), decoded.height()],
        [
            want["size"][0].as_u64().unwrap() as u32,
            want["size"][1].as_u64().unwrap() as u32
        ],
        "{label}"
    );
    let has_exif = out.windows(4).any(|w| w == b"Exif");
    assert_eq!(has_exif, want["exif"].as_bool().unwrap(), "{label}");
    let p = decoded.to_rgb8();
    let px = p.get_pixel(5.min(p.width() - 1), 5.min(p.height() - 1));
    for (c, w) in px.0.iter().zip(want["pixel"].as_array().unwrap()) {
        assert!(
            (i64::from(*c) - w.as_i64().unwrap()).abs() <= 12,
            "{label}: {px:?} vs {}",
            want["pixel"]
        );
    }
}

#[test]
fn sizes_match_android() {
    let fx = fixture();
    for c in fx["sample_size"].as_array().unwrap() {
        let v: Vec<u64> = c
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_u64().unwrap())
            .collect();
        assert_eq!(
            u64::from(img::sample_size(v[0] as u32, v[1] as u32, v[2])),
            v[3],
            "{c}"
        );
    }
    for c in fx["scaled_size"].as_array().unwrap() {
        let got = img::scaled_size(
            c[0].as_u64().unwrap() as u32,
            c[1].as_u64().unwrap() as u32,
            c[2].as_u64().unwrap(),
        );
        assert_eq!(
            [u64::from(got.0), u64::from(got.1)],
            [c[3][0].as_u64().unwrap(), c[3][1].as_u64().unwrap()],
            "{c}"
        );
    }
}

#[test]
fn pipelines_match_python() {
    for case in fixture()["cases"].as_array().unwrap() {
        let name = case["file"].as_str().unwrap();
        let data = file(name);
        let reencoded = image::guess_format(&data).is_ok_and(|f| f == ImageFormat::WebP);
        let outputs = [
            (
                "standard",
                img::standard(&data, img::MEDIUM_MAX_DIM, img::MEDIUM_QUALITY),
            ),
            ("original", img::original(&data, img::MEDIUM_QUALITY)),
            ("thumbnail", img::thumbnail(&data)),
        ];
        for (key, out) in outputs {
            let want = &case[key];
            let label = format!("{name} {key}");
            match out {
                Ok(out) => {
                    check(&out, want, &label);
                    if key == "original" {
                        assert_eq!(out == data, want["identical"].as_bool().unwrap(), "{label}");
                        if !reencoded {
                            assert_eq!(sha(&out), want["sha256"].as_str().unwrap(), "{label}");
                        }
                    }
                }
                Err(MediaError::Unsupported(m)) => {
                    assert_eq!(m, want["message"].as_str().unwrap(), "{label}")
                }
                Err(e) => panic!("{label}: {e}"),
            }
        }
        if let Some(info) = case.get("content_info") {
            let stored = img::original(&data, img::MEDIUM_QUALITY).unwrap();
            let ours = img::content_info(&data, stored.len()).unwrap();
            if reencoded {
                let size = |s: &str| s.replace(|c: char| c.is_ascii_digit(), "");
                assert_eq!(size(&ours), size(info.as_str().unwrap()), "{name}");
            } else {
                assert_eq!(ours, info.as_str().unwrap(), "{name}");
            }
        }
    }
}

#[test]
fn exif_strip_is_byte_identical() {
    for case in fixture()["strip"].as_array().unwrap() {
        let out = exif::strip_private(&file(case["file"].as_str().unwrap()));
        assert_eq!(out.len() as u64, case["len"].as_u64().unwrap());
        assert_eq!(
            sha(&out),
            case["sha256"].as_str().unwrap(),
            "{}",
            case["file"]
        );
    }
}

#[test]
fn video_thumbnail_fits_on_white() {
    let frame = image::load_from_memory(&file("frame_1920x1080.png")).unwrap();
    check(
        &img::video_thumbnail(frame, 480),
        &fixture()["video_thumbnail"],
        "video thumbnail",
    );
}

#[test]
fn undecodable_input_is_rejected() {
    assert!(matches!(
        img::standard(b"not an image", 1280, 70),
        Err(MediaError::Invalid(_))
    ));
}
