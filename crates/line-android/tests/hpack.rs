use line_android::transport::hpack::{Decoder, Encoder};
use serde_json::Value;

fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn pairs(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|h| {
            (
                h[0].as_str().unwrap().to_string(),
                h[1].as_str().unwrap().to_string(),
            )
        })
        .collect()
}

#[test]
fn encoder_matches_okhttp_encoder() {
    let fx = fixture("transport_hpack.json");
    let mut enc = Encoder::default();
    for step in fx["encoder"].as_array().unwrap() {
        if let Some(size) = step["table_size"].as_u64() {
            enc.set_header_table_size(size as usize);
            continue;
        }
        let out = enc.encode(&pairs(&step["headers"]));
        assert_eq!(
            hex::encode(out),
            step["out"].as_str().unwrap(),
            "{:?}",
            step["headers"]
        );
    }
    assert_eq!(enc.header_table_size(), 4096);
}

#[test]
fn decoder_reads_python_hpack_blocks() {
    let fx = fixture("transport_hpack.json");
    let mut dec = Decoder::default();
    for case in fx["decoder"].as_array().unwrap() {
        let headers = dec
            .decode(&hex::decode(case["bytes"].as_str().unwrap()).unwrap())
            .unwrap();
        let headers: Vec<(String, String)> = headers
            .into_iter()
            .map(|(n, v)| (String::from_utf8(n).unwrap(), String::from_utf8(v).unwrap()))
            .collect();
        assert_eq!(headers, pairs(&case["headers"]));
    }
}

#[test]
fn decoder_reads_own_encoder_output() {
    let mut enc = Encoder::default();
    let mut dec = Decoder::default();
    let sets = [
        vec![
            (":method", "POST"),
            (":path", "/S4"),
            ("x-line-access", "TOKEN"),
            ("x-unicode", "你好"),
        ],
        vec![
            (":method", "POST"),
            (":path", "/S4"),
            ("x-line-access", "TOKEN"),
            ("x-unicode", "再見"),
        ],
    ];
    for set in sets {
        let decoded = dec.decode(&enc.encode(&set)).unwrap();
        let expected: Vec<(Vec<u8>, Vec<u8>)> = set
            .iter()
            .map(|(n, v)| (n.as_bytes().to_vec(), v.as_bytes().to_vec()))
            .collect();
        assert_eq!(decoded, expected);
    }
}

#[test]
fn decoder_rejects_bad_input() {
    let mut dec = Decoder::default();
    assert!(dec.decode(&[0x80]).is_err());
    assert!(dec.decode(&[0xff, 0xff]).is_err());
    assert!(dec.decode(&[0x3f, 0xe1, 0x7f]).is_err());
    assert!(dec.decode(&[0x40, 0x81, 0x00, 0x00]).is_err());
}
