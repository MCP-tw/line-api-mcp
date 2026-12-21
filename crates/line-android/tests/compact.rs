use line_android::compact::{self, CompactReply};
use serde_json::Value;
use std::collections::BTreeMap;

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/android_compact.json")).unwrap()
}

fn meta(v: &Value) -> Option<BTreeMap<String, String>> {
    serde_json::from_value(v.clone()).unwrap()
}

fn unhex(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().unwrap()).unwrap()
}

#[test]
fn text_and_mid_encoding_match_python() {
    let fx = fixture();
    for c in fx["text_cases"].as_array().unwrap() {
        assert_eq!(
            hex::encode(compact::encode_text(c["text"].as_str().unwrap())),
            c["encoded_hex"]
        );
    }
    for c in fx["to_type_cases"].as_array().unwrap() {
        let to = c["to"].as_str().unwrap();
        assert_eq!(u64::from(compact::to_type(to)), c["to_type"]);
        assert_eq!(
            hex::encode(compact::mid_bytes(to).unwrap()),
            c["mid_bytes_hex"]
        );
    }
}

#[test]
fn classify_matches_python() {
    for c in fixture()["classify_cases"].as_array().unwrap() {
        assert_eq!(
            i64::from(compact::classify(&c["msg"]).unwrap()),
            c["expected"],
            "{}",
            c["name"]
        );
    }
}

#[test]
fn bodies_match_python() {
    let fx = fixture();
    for c in fx["text_v2_cases"].as_array().unwrap() {
        let body = compact::text_v2_body(
            c["seq"].as_i64().unwrap() as i32,
            c["to"].as_str().unwrap(),
            c["text"].as_str().unwrap(),
            meta(&c["meta"]).as_ref(),
        )
        .unwrap();
        assert_eq!(hex::encode(body), c["body_hex"]);
    }
    for c in fx["e2ee_cases"].as_array().unwrap() {
        let chunks: Vec<Vec<u8>> = c["chunks_hex"]
            .as_array()
            .unwrap()
            .iter()
            .map(unhex)
            .collect();
        let body = compact::e2ee_body(
            c["type_id"].as_u64().unwrap() as u8,
            c["seq"].as_i64().unwrap() as i32,
            c["to"].as_str().unwrap(),
            meta(&c["meta"]).as_ref(),
            &chunks,
        )
        .unwrap();
        assert_eq!(hex::encode(body), c["body_hex"]);
    }
}

#[test]
fn replies_match_python() {
    for c in fixture()["reply_cases"].as_array().unwrap() {
        let parsed = compact::parse_reply(&unhex(&c["hex"])).unwrap();
        let p = &c["parsed"];
        let expected = if p["ok"].as_bool().unwrap() {
            CompactReply::Ok {
                id: p["id"].as_str().unwrap().to_string(),
                created_time: p["createdTime"].as_i64().unwrap(),
            }
        } else {
            CompactReply::Err {
                code: p["code"].as_i64().unwrap() as i32,
            }
        };
        assert_eq!(parsed, expected);
    }
}

#[test]
fn malformed_chat_ids_are_errors_like_python() {
    for c in fixture()["mid_bytes_cases"].as_array().unwrap() {
        let to = c["to"].as_str().unwrap();
        let got = compact::mid_bytes(to).ok().map(hex::encode);
        assert_eq!(got.as_deref(), c["mid_bytes_hex"].as_str(), "{to:?}");
    }
}
