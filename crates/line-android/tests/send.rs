mod common;

use common::{Account, Reply, ME};
use line_core::thrift::compact::CompactReader;
use line_core::thrift::ThriftValue;
use serde_json::json;

const FRIEND: &str = "u1111111111111111111111111111111f";

fn s(v: &str) -> ThriftValue {
    ThriftValue::String(v.into())
}

fn b(v: &str) -> ThriftValue {
    ThriftValue::Binary(v.into())
}

#[test]
fn plain_location_goes_out_on_send_message() {
    let a = Account::new(vec![Reply::success(ThriftValue::Struct(vec![
        (4, s("700100")),
        (5, ThriftValue::I64(1_766_000_000_123)),
    ]))]);
    let talk = a.talk();
    let location = json!({"title": "Taipei 101", "address": "No. 7, Xinyi Rd", "latitude": 25.033964, "longitude": 121.564468});
    let sent = talk.send_location(FRIEND, location).unwrap();
    assert_eq!(sent["id"], "700100");
    let request = &a.rpc.sent()[0];
    assert_eq!(request.method, "sendMessage");
    let mut reader = CompactReader::new(&request.body);
    let (name, _, _) = reader.read_message_begin().unwrap();
    assert_eq!(name, "sendMessage");
    let args = reader.read_struct().unwrap();
    let ThriftValue::Struct(message) = &args[1].1 else {
        panic!("no message struct");
    };
    let field = |id: i16| {
        message
            .iter()
            .find(|(f, _)| *f == id)
            .map(|(_, v)| v.clone())
    };
    assert_eq!(field(1), Some(b(ME)));
    assert_eq!(field(2), Some(b(FRIEND)));
    assert_eq!(field(15), Some(ThriftValue::I32(15)));
    assert_eq!(field(10), None);
    assert_eq!(
        field(11),
        Some(ThriftValue::Struct(vec![
            (1, b("Taipei 101")),
            (2, b("No. 7, Xinyi Rd")),
            (3, ThriftValue::Double(25.033964)),
            (4, ThriftValue::Double(121.564468)),
        ]))
    );
    let ids: Vec<i16> = message.iter().map(|(f, _)| *f).collect();
    assert!(ids.windows(2).all(|w| w[0] < w[1]), "{ids:?}");
}

#[test]
fn location_is_refused_in_square_chats() {
    let a = Account::new(Vec::new());
    let err = a
        .talk()
        .send_location(
            "m1111111111111111111111111111111f",
            json!({"latitude": 1.0, "longitude": 2.0}),
        )
        .unwrap_err();
    assert_eq!(err.to_string(), "locations are not sent to Square chats");
    assert!(a.rpc.sent().is_empty());
}
