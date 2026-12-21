use line_core::qr::{render_text, EcLevel, QrCode};
use serde_json::Value;

fn fixture() -> Value {
    let path = format!("{}/../../fixtures/qr.json", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[test]
fn matrices_match_python_qrcode() {
    for case in fixture()["matrices"].as_array().unwrap() {
        let text = case["text"].as_str().unwrap();
        let ec = if case["ec"] == "L" {
            EcLevel::L
        } else {
            EcLevel::M
        };
        let qr = QrCode::encode(text.as_bytes(), ec).unwrap();
        let rows: Vec<String> = qr
            .rows()
            .map(|r| r.iter().map(|&d| if d { '1' } else { '0' }).collect())
            .collect();
        let expected: Vec<String> = serde_json::from_value(case["rows"].clone()).unwrap();
        assert_eq!(rows, expected, "{text:?} {}", case["ec"]);
    }
}

#[test]
fn text_matches_render_qr_text() {
    for case in fixture()["text"].as_array().unwrap() {
        let out = render_text(
            case["text"].as_str().unwrap(),
            case["theme"].as_str().unwrap(),
        )
        .unwrap();
        assert_eq!(out, case["out"].as_str().unwrap(), "{}", case["text"]);
    }
}

#[test]
fn overflow_is_an_error() {
    assert!(QrCode::encode(&vec![b'a'; 3000], EcLevel::L).is_err());
}
