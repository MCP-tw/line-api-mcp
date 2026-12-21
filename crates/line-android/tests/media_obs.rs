use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use line_android::media::obs::{self, Identity, Relay};
use line_android::media::MediaError;
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str::<Value>(include_str!("../../../fixtures/media.json")).unwrap()["obs"]
        .clone()
}

fn pattern(n: usize) -> Vec<u8> {
    (0..n).map(|i| ((i * 7 + 3) % 251) as u8).collect()
}

fn pairs(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            (
                p[0].as_str().unwrap().to_string(),
                p[1].as_str().unwrap().to_string(),
            )
        })
        .collect()
}

fn plain(message: &str) -> String {
    let mut out = String::new();
    let mut depth = 0;
    for c in message.chars() {
        match c {
            '(' => depth += 1,
            ')' if depth > 0 => depth -= 1,
            c if depth == 0 => out.push(c),
            _ => {}
        }
    }
    out.replace(" ;", ";").replace(" :", ":").replace("  ", " ")
}

const CHAT: &str = "u0123456789abcdef0123456789abcdef";

#[test]
fn params_match_python() {
    let fx = fixture();
    let built = [
        (
            "v1_image",
            obs::v1_image_params("42", CHAT, 42, 70, false, 1234),
        ),
        (
            "v1_image_original",
            obs::v1_image_params("42.original", CHAT, 42, 70, true, 10),
        ),
        (
            "v1_audio",
            obs::v1_audio_params("voice_7.aac", CHAT, 7, 2000, 55),
        ),
        (
            "v1_video",
            obs::v1_video_params("x.mp4", CHAT, 42, Some(1000), 10),
        ),
        (
            "v1_video_no_duration",
            obs::v1_video_params("x.mp4", CHAT, 42, None, 10),
        ),
        ("v1_file", obs::v1_file_params("a b/c.pdf", CHAT, 7, 10)),
        ("v2", obs::v2_params("42", 1032)),
        ("v2_hash", obs::v2_params("hash", 96)),
    ];
    for (name, params) in built {
        let case = &fx["params"][name];
        let entries: Vec<(String, Option<String>)> = case["entries"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| {
                (
                    e[0].as_str().unwrap().to_string(),
                    e[1].as_str().map(str::to_string),
                )
            })
            .collect();
        let ours: Vec<(String, Option<String>)> = params
            .iter()
            .map(|(k, v)| (k.to_string(), v.clone()))
            .collect();
        assert_eq!(ours, entries, "{name}");
        assert_eq!(
            obs::params_json(&params).unwrap(),
            case["json"].as_str().unwrap(),
            "{name}"
        );
    }
}

#[test]
fn headers_and_bodies_match_python() {
    let fx = fixture();
    let id = Identity {
        token: "T",
        app: "APP",
        ua: "UA",
    };
    let (name, value) = obs::group_meta("0", 3, 1, false);
    let meta = vec![(name, value)];
    assert_eq!(
        obs::upload_headers(r#"{"a":"b"}"#, "image/jpeg", "zh-Hant_TW", &id, &meta),
        pairs(&fx["upload_headers"])
    );
    let src_headers = vec![
        ("X-Line-Access".to_string(), "T/K".to_string()),
        ("X-Talk-Meta".to_string(), "M".to_string()),
    ];
    let src_params: Vec<(String, String)> = [
        ("srcSvcCode", "talk"),
        ("srcOid", "SRC/1"),
        ("srcSid", "emi"),
    ]
    .map(|(k, v)| (k.into(), v.into()))
    .to_vec();
    let dst_headers = vec![("X-Line-Access".to_string(), "T/K".to_string())];
    let dst_params = vec![("dstSvcCode".to_string(), "talk".to_string())];
    let body = obs::copy_body(
        "talk",
        "emi",
        "SRC/1",
        &Relay {
            headers: &src_headers,
            params: &src_params,
        },
        &Relay {
            headers: &dst_headers,
            params: &dst_params,
        },
    );
    assert_eq!(body, fx["copy_body"].as_str().unwrap());
    let copy_meta = vec![("X-Talk-Meta".to_string(), "M".to_string())];
    assert_eq!(
        obs::copy_headers(77, &id, &copy_meta),
        pairs(&fx["copy_headers"])
    );
}

#[test]
fn talk_and_group_meta_match_python() {
    let fx = fixture();
    for case in fx["talk_meta"].as_array().unwrap() {
        assert_eq!(
            obs::talk_meta(case[0].as_str().unwrap()),
            case[1].as_str().unwrap()
        );
    }
    for case in fx["group_meta"].as_array().unwrap() {
        let got = obs::group_meta(
            case[0].as_str().unwrap(),
            case[1].as_u64().unwrap() as u32,
            case[2].as_u64().unwrap() as u32,
            case[3].as_bool().unwrap(),
        );
        assert_eq!(vec![got], pairs(&case[4]));
    }
    let raw = BASE64.decode(obs::talk_meta("123")).unwrap();
    assert!(String::from_utf8(raw)
        .unwrap()
        .starts_with(r#"{"message":""#));
}

#[test]
fn obs_token_and_lifetime_match_python() {
    let fx = fixture();
    for case in fx["obs_token"].as_array().unwrap() {
        let got = obs::parse_obs_token(case[0].as_str().unwrap());
        match (&case[1]["ok"], got) {
            (Value::Array(ok), Ok((ttl, token))) => {
                assert_eq!(ttl, ok[0].as_u64());
                assert_eq!(token, ok[1].as_str().unwrap());
            }
            (Value::Null, Err(MediaError::Failed(m))) => {
                assert_eq!(m, case[1]["message"].as_str().unwrap())
            }
            (want, got) => panic!("{want:?} vs {got:?}"),
        }
    }
    for case in fx["token_lifetime"].as_array().unwrap() {
        assert_eq!(
            obs::token_lifetime(case[0].as_i64().unwrap()),
            case[1].as_f64().unwrap()
        );
    }
}

#[test]
fn media_paths_match_python() {
    for case in fixture()["paths"].as_array().unwrap() {
        let m = &case["input"];
        let meta = m["contentMetadata"]
            .as_object()
            .cloned()
            .unwrap_or_default();
        let got = obs::media_path(
            m["id"].as_str().unwrap(),
            m["contentType"].as_i64().unwrap() as i32,
            &meta,
            case["preview"].as_bool().unwrap(),
        );
        match (case.get("ok"), got) {
            (Some(ok), Ok(path)) => assert_eq!(path, ok.as_str().unwrap(), "{case}"),
            (None, Err(e)) => assert_eq!(
                e.to_string(),
                plain(case["message"].as_str().unwrap()),
                "{case}"
            ),
            (want, got) => panic!("{case}: {want:?} vs {got:?}"),
        }
    }
}

#[test]
fn names_paths_and_whitelist_match_python() {
    let fx = fixture();
    for case in fx["content_type"].as_array().unwrap() {
        assert_eq!(
            obs::content_type(case[0].as_str().unwrap(), case[1].as_str().unwrap()),
            case[2].as_str().unwrap(),
            "{case}"
        );
    }
    for case in fx["upload_path"].as_array().unwrap() {
        assert_eq!(
            obs::v1_upload_path(case[0].as_str().unwrap()),
            case[1].as_str().unwrap()
        );
    }
    for case in fx["file_extension"].as_array().unwrap() {
        assert_eq!(
            obs::file_extension(case[0].as_str().unwrap()),
            case[1].as_str().unwrap()
        );
    }
    for case in fx["whitelist"].as_array().unwrap() {
        let got = obs::whitelist_allows(
            case[0].as_str().unwrap(),
            case[1].as_str().unwrap(),
            case[2].as_bool().unwrap(),
        );
        assert_eq!(got, case[3].as_bool().unwrap(), "{case}");
    }
    assert_eq!(
        obs::v2_upload_path("emv", "OID__ud-hash"),
        "/r/talk/emv/OID__ud-hash"
    );
    let reqid = obs::v2_reqid(uuid::Uuid::new_v4());
    assert!(reqid.starts_with("reqid-") && reqid.len() == 42 && reqid.as_bytes()[20] == b'4');
}

#[test]
fn hashes_match_python() {
    let fx = fixture();
    for case in fx["sampled_hash"].as_array().unwrap() {
        let data = hex::decode(case[0].as_str().unwrap()).unwrap();
        assert_eq!(obs::sampled_hash(&data).as_deref(), case[1].as_str());
    }
    for case in fx["file_hash"].as_array().unwrap() {
        assert_eq!(
            obs::file_hash(&hex::decode(case[0].as_str().unwrap()).unwrap()),
            case[1].as_str().unwrap()
        );
    }
    let size = fx["chunk_hashes"]["size"].as_u64().unwrap() as usize;
    let hashes = obs::chunk_hashes(&pattern(size + 32));
    use sha2::{Digest, Sha256};
    assert_eq!(
        hex::encode(Sha256::digest(hashes)),
        fx["chunk_hashes"]["sha256"].as_str().unwrap()
    );
}
