use base64::{engine::general_purpose::STANDARD as B64, Engine};
use line_core::thrift::compact::{self, CompactReader, CompactWriter};
use line_core::thrift::{binary, CompactType, Fields, MessageType, ThriftError, ThriftValue};
use serde_json::Value;

fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn tbinary(v: &Value) -> CompactType {
    CompactType::from_tbinary(v.as_u64().unwrap() as u8).unwrap()
}

fn value(ftype: u64, v: &Value) -> ThriftValue {
    match ftype {
        2 => ThriftValue::Bool(v.as_bool().unwrap()),
        3 => ThriftValue::Byte(v.as_i64().unwrap() as i8),
        4 => ThriftValue::Double(v.as_f64().unwrap()),
        6 => ThriftValue::I16(v.as_i64().unwrap() as i16),
        8 => ThriftValue::I32(v.as_i64().unwrap() as i32),
        10 => ThriftValue::I64(v.as_i64().unwrap()),
        11 => ThriftValue::String(v.as_str().unwrap_or_default().to_string()),
        12 => ThriftValue::Struct(params(v)),
        13 => {
            let entries = v[2]["map"]
                .as_array()
                .unwrap()
                .iter()
                .map(|kv| {
                    (
                        value(v[0].as_u64().unwrap(), &kv[0]),
                        value(v[1].as_u64().unwrap(), &kv[1]),
                    )
                })
                .collect();
            ThriftValue::Map(tbinary(&v[0]), tbinary(&v[1]), entries)
        }
        14 | 15 => {
            let items = v[1]
                .as_array()
                .unwrap()
                .iter()
                .map(|i| value(v[0].as_u64().unwrap(), i))
                .collect();
            if ftype == 14 {
                ThriftValue::Set(tbinary(&v[0]), items)
            } else {
                ThriftValue::List(tbinary(&v[0]), items)
            }
        }
        _ => panic!("type {ftype}"),
    }
}

fn params(v: &Value) -> Fields {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            (
                p[1].as_i64().unwrap() as i16,
                value(p[0].as_u64().unwrap(), &p[2]),
            )
        })
        .collect()
}

fn to_json(v: &ThriftValue) -> Value {
    match v {
        ThriftValue::Bool(b) => Value::from(*b),
        ThriftValue::Byte(n) => Value::from(*n),
        ThriftValue::I16(n) => Value::from(*n),
        ThriftValue::I32(n) => Value::from(*n),
        ThriftValue::I64(n) => Value::from(*n),
        ThriftValue::Double(n) => Value::from(*n),
        ThriftValue::String(s) => Value::from(s.as_str()),
        ThriftValue::Binary(b) => serde_json::json!({"bytes": hex::encode(b)}),
        ThriftValue::List(_, items) | ThriftValue::Set(_, items) => {
            items.iter().map(to_json).collect()
        }
        ThriftValue::Map(_, _, entries) => {
            serde_json::json!({"map": entries.iter().map(|(k, v)| vec![to_json(k), to_json(v)]).collect::<Vec<_>>()})
        }
        ThriftValue::Struct(fields) => fields_json(fields),
    }
}

fn fields_json(fields: &Fields) -> Value {
    serde_json::json!({"map": fields.iter().map(|(id, v)| vec![Value::from(*id), to_json(v)]).collect::<Vec<_>>()})
}

#[test]
fn compact_writer_matches_python() {
    let fx = fixture("thrift_compact.json");

    let mut w = CompactWriter::new();
    w.write_message_begin("getProfile", MessageType::Call, 1);
    w.write_struct_begin();
    w.write_field_begin(CompactType::I32, 1);
    w.write_i32(2);
    w.write_field_begin(CompactType::I64, 2);
    w.write_i64(-123456789012345);
    w.write_bool_field(3, true);
    w.write_bool_field(4, false);
    w.write_field_begin(CompactType::Binary, 5);
    w.write_string("你好 LINE");
    w.write_field_begin(CompactType::Binary, 25);
    w.write_binary(&[0x00, 0x01, 0xFE, 0xFF]);
    w.write_field_begin(CompactType::I16, 26);
    w.write_i16(-32000);
    w.write_field_begin(CompactType::Byte, 27);
    w.write_byte(-5);
    w.write_field_begin(CompactType::Double, 28);
    w.write_double(std::f64::consts::PI);
    w.write_field_begin(CompactType::List, 29);
    w.write_list_begin(CompactType::I32, 3);
    for x in [0, -1, 150] {
        w.write_i32(x);
    }
    w.write_field_begin(CompactType::Map, 30);
    w.write_map_begin(CompactType::Binary, CompactType::I32, 2);
    w.write_string("a");
    w.write_i32(1);
    w.write_string("b");
    w.write_i32(-2);
    w.write_field_stop();
    w.write_struct_end();
    assert_eq!(hex::encode(w.as_bytes()), fx["complex_message_hex"]);

    let mut r = CompactReader::new(w.as_bytes());
    let (name, mtype, seq) = r.read_message_begin().unwrap();
    assert_eq!(
        (name.as_str(), mtype, seq),
        ("getProfile", MessageType::Call, 1)
    );
    assert_eq!(r.read_struct().unwrap().len(), 11);

    let sync = compact::write_request(
        "sync",
        &[(
            1,
            ThriftValue::Struct(vec![
                (1, ThriftValue::I64(12345)),
                (2, ThriftValue::I32(100)),
                (3, ThriftValue::I64(0)),
                (4, ThriftValue::I64(99)),
                (
                    6,
                    ThriftValue::Map(
                        CompactType::I32,
                        CompactType::I64,
                        vec![(ThriftValue::I32(1), ThriftValue::I64(500))],
                    ),
                ),
            ]),
        )],
        1,
    );
    assert_eq!(hex::encode(sync), fx["write_request_sync_hex"]);

    let mut w2 = CompactWriter::new();
    w2.write_list_begin(CompactType::I32, 16);
    for i in 0..16 {
        w2.write_i32(i);
    }
    assert_eq!(hex::encode(w2.as_bytes()), fx["large_list_hex"]);
}

#[test]
fn compact_read_response_matches_python() {
    for case in fixture("thrift_compact.json")["replies"]
        .as_array()
        .unwrap()
    {
        let data = hex::decode(case["hex"].as_str().unwrap()).unwrap();
        let decoded = &case["decoded"];
        match compact::read_response(&data) {
            Ok(fields) => assert_eq!(fields_json(&fields)["map"], decoded["fields"]),
            Err(ThriftError::Exception { message, code }) => {
                assert_eq!(message, decoded["exception"]["message"]);
                assert_eq!(code, decoded["exception"]["code"]);
            }
            Err(e) => panic!("{e}"),
        }
    }
}

#[test]
fn binary_write_request_matches_python() {
    for case in fixture("thrift_binary.json")["requests"]
        .as_array()
        .unwrap()
    {
        let bytes = binary::write_request(
            case["method"].as_str().unwrap(),
            &params(&case["params"]),
            case["seqid"].as_i64().unwrap() as i32,
        );
        assert_eq!(hex::encode(bytes), case["hex"], "{}", case["method"]);
    }
}

#[test]
fn binary_fields_match_talk_meta_message() {
    for case in fixture("thrift_binary.json")["talk_meta"]
        .as_array()
        .unwrap()
    {
        let id = case["message_id"].as_str().unwrap();
        let mut fields = vec![(4, ThriftValue::String(id.into()))];
        if case["platform"] == "android" {
            fields.extend([
                (5, ThriftValue::I64(0)),
                (6, ThriftValue::I64(0)),
                (14, ThriftValue::Bool(false)),
                (19, ThriftValue::Byte(0)),
                (27, ThriftValue::List(CompactType::Struct, vec![])),
            ]);
        }
        let mut buf = Vec::new();
        binary::write_fields(&mut buf, &fields);
        buf.push(0);

        let outer = B64.decode(case["value"].as_str().unwrap()).unwrap();
        let json: Value = serde_json::from_slice(&outer).unwrap();
        assert_eq!(
            B64.decode(json["message"].as_str().unwrap()).unwrap(),
            buf,
            "{id}"
        );
    }
}

#[test]
fn compact_bools_in_collections_take_one_byte() {
    let bools = |b: &[bool]| b.iter().map(|&b| ThriftValue::Bool(b)).collect::<Vec<_>>();
    let fields: Fields = vec![
        (
            1,
            ThriftValue::List(CompactType::BoolTrue, bools(&[false, true])),
        ),
        (
            2,
            ThriftValue::Set(CompactType::BoolTrue, bools(&[false, true])),
        ),
        (
            3,
            ThriftValue::Map(
                CompactType::BoolTrue,
                CompactType::BoolTrue,
                vec![
                    (ThriftValue::Bool(false), ThriftValue::Bool(true)),
                    (ThriftValue::Bool(true), ThriftValue::Bool(false)),
                ],
            ),
        ),
        (4, ThriftValue::I32(7)),
    ];
    let mut w = CompactWriter::new();
    w.write_value(&ThriftValue::Struct(fields.clone()));
    let bytes = w.into_bytes();
    assert_eq!(hex::encode(&bytes), "192100011a2100011b021100010100150e00");
    assert_eq!(CompactReader::new(&bytes).read_struct().unwrap(), fields);
}
