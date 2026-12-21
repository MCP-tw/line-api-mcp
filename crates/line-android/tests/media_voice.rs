use line_android::media::{mp4, voice, MediaError};

fn file(name: &str) -> Vec<u8> {
    std::fs::read(format!(
        "{}/../../fixtures/media/{name}",
        env!("CARGO_MANIFEST_DIR")
    ))
    .unwrap()
}

#[test]
fn voice_keeps_duration_and_moves_moov_first() {
    let data = file("voice.m4a");
    let v = voice::prepare(&data).unwrap();
    assert_eq!(v.duration_ms, 1564);
    assert_eq!(Some(v.data), mp4::faststart(&data));
    assert_eq!(voice::name(42), "voice_42.aac");
}

#[test]
fn non_audio_files_are_refused() {
    for name in ["land_audio.mp4", "small_640x480.jpg"] {
        assert!(
            matches!(voice::prepare(&file(name)), Err(MediaError::Unsupported(_))),
            "{name}"
        );
    }
}
