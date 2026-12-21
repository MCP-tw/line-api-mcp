use line_android::media::java::{self, ListItem};
use line_android::media::mime;
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/media.json")).unwrap()
}

fn strs(v: &Value) -> Vec<String> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|s| s.as_str().unwrap().to_string())
        .collect()
}

#[test]
fn string_hash_matches_java() {
    for case in fixture()["java"]["string_hash"].as_array().unwrap() {
        assert_eq!(
            i64::from(java::string_hash(case[0].as_str().unwrap())),
            case[1].as_i64().unwrap(),
            "{case}"
        );
    }
}

#[test]
fn hashmap_order_matches_java() {
    for case in fixture()["java"]["hashmap_order"].as_array().unwrap() {
        assert_eq!(
            java::hashmap_order(&strs(&case[0])).unwrap(),
            strs(&case[1])
        );
    }
    let crowded: Vec<String> = (0..8)
        .map(|i: usize| {
            (0..3)
                .map(|b| if i >> b & 1 == 1 { "Aa" } else { "BB" })
                .collect()
        })
        .collect();
    assert!(java::hashmap_order(&crowded).is_err());
}

#[test]
fn list_hash_matches_java() {
    for case in fixture()["java"]["list_hash"].as_array().unwrap() {
        let items: Vec<ListItem<'_>> = case[0]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| match v {
                Value::Bool(b) => ListItem::Bool(*b),
                Value::String(s) => ListItem::Str(s),
                Value::Number(n) => ListItem::Int(n.as_i64().unwrap() as i32),
                _ => ListItem::Null,
            })
            .collect();
        assert_eq!(
            i64::from(java::list_hash(&items)),
            case[1].as_i64().unwrap(),
            "{case}"
        );
    }
}

#[test]
fn org_json_quoting_and_split() {
    for case in fixture()["java"]["org_json_string"].as_array().unwrap() {
        assert_eq!(
            java::json_string(case[0].as_str().unwrap()),
            case[1].as_str().unwrap()
        );
    }
    for case in fixture()["java"]["split"].as_array().unwrap() {
        assert_eq!(java::split(case[0].as_str().unwrap(), "."), strs(&case[1]));
    }
}

#[test]
fn number_parsing_follows_java() {
    assert_eq!(java::parse_int("+15"), Some(15));
    assert_eq!(java::parse_int("2147483648"), None);
    assert_eq!(java::parse_int(" 1"), None);
    assert_eq!(java::parse_double(" 2.5 "), Some(2.5));
    assert_eq!(java::parse_double("1e1"), Some(10.0));
    assert_eq!(java::parse_double(".5f"), Some(0.5));
    assert!(java::parse_double("NaN").unwrap().is_nan());
    assert_eq!(java::parse_double("-Infinity"), Some(f64::NEG_INFINITY));
    assert_eq!(java::parse_double("."), None);
    assert_eq!(java::parse_double("abc"), None);
}

#[test]
fn mime_table_matches_android() {
    let expected: serde_json::Map<String, Value> =
        serde_json::from_str(include_str!("../../../fixtures/mime.json")).unwrap();
    assert_eq!(mime::table().len(), expected.len());
    for (ext, m) in &expected {
        assert_eq!(mime::from_extension(ext), m.as_str(), "{ext}");
    }
    assert_eq!(mime::from_extension("PDF"), Some("application/pdf"));
    assert_eq!(mime::from_extension("nope"), None);
}
