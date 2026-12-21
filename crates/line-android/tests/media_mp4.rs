use line_android::media::mp4;
use serde_json::Value;
use sha2::{Digest, Sha256};

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/media.json")).unwrap()
}

fn file(name: &str) -> Vec<u8> {
    std::fs::read(format!(
        "{}/../../fixtures/media/{name}",
        env!("CARGO_MANIFEST_DIR")
    ))
    .unwrap()
}

#[test]
fn audio_duration_and_faststart_match_python() {
    for case in fixture()["mp4"]["cases"].as_array().unwrap() {
        let data = hex::decode(case["hex"].as_str().unwrap()).unwrap();
        let name = &case["name"];
        assert_eq!(
            mp4::audio_duration_ms(&data),
            case["audio_info"]["duration_ms"].as_u64(),
            "{name}"
        );
        let fast = mp4::faststart(&data).map(hex::encode);
        assert_eq!(fast.as_deref(), case["faststart_hex"].as_str(), "{name}");
    }
}

#[test]
fn clips_match_python() {
    for case in fixture()["video"]["probe"].as_array().unwrap() {
        let name = case["file"].as_str().unwrap();
        let data = file(name);
        assert_eq!(
            mp4::audio_duration_ms(&data),
            case["audio_info"]["duration_ms"].as_u64(),
            "{name}"
        );
        let fast = mp4::faststart(&data).map(|f| hex::encode(Sha256::digest(f)));
        assert_eq!(fast.as_deref(), case["faststart_sha256"].as_str(), "{name}");
    }
}

#[test]
fn cover_art_is_found() {
    let clip = file("cover.mp4");
    let cover = mp4::cover(&clip).unwrap();
    let image = image::load_from_memory(cover).unwrap();
    assert_eq!((image.width(), image.height()), (64, 48));
    assert!(mp4::cover(&file("land_audio.mp4")).is_none());
}
