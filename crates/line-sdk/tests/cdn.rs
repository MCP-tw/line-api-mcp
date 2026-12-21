use std::io::{self, Write};

use flate2::write::GzEncoder;
use flate2::Compression;
use line_android::config::AndroidConfig;
use line_android::transport::Response;
use line_sdk::cdn::{fetch, fetch_product_info, Http};
use serde_json::{json, Map, Value};

struct Gzipped(Vec<u8>);

impl Http for Gzipped {
    fn get(&self, _: &str, headers: &[(&str, &str)]) -> io::Result<Response> {
        assert!(headers.contains(&("accept-encoding", "gzip")));
        let mut gz = GzEncoder::new(Vec::new(), Compression::default());
        gz.write_all(&self.0)?;
        Ok(Response {
            status: 200,
            headers: vec![("content-encoding".into(), "gzip".into())],
            content: gz.finish()?,
        })
    }
}

#[test]
fn gzip_answers_are_decoded() {
    let config = AndroidConfig::default();
    let meta = json!({"stickers": [{"id": 11}, {"id": 12}], "title": {"en": "Pack"}, "hasAnimation": true});
    let http = Gzipped(serde_json::to_vec(&meta).unwrap());
    let info = fetch_product_info(&http, &config, "100", 1, "").unwrap();
    assert_eq!(info.stickers, ["11", "12"]);
    assert!(info.has_animation);

    let png = b"\x89PNG\r\n\x1a\nimage".to_vec();
    let sticker: Map<String, Value> =
        serde_json::from_value(json!({"STKPKGID": "100", "STKID": "11", "STKVER": "1"})).unwrap();
    let (bytes, animated) = fetch(&Gzipped(png.clone()), &config, &sticker).unwrap();
    assert_eq!(bytes, png);
    assert!(!animated);
}
