use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use line_android::config::{AndroidTabletDevice, SQR_LP_PATH};
use line_android::transport::h2::{self, DuplexStream, H2Client, H2Conn};
use line_android::transport::{unwrap_result, Error, Response, Transport};
use line_core::thrift::{Fields, ThriftValue};
use serde_json::{json, Value};

const URL: &str = "https://legy.line-apps.com";
const T: Option<Duration> = Some(Duration::from_secs(5));

fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn unhex(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().unwrap()).unwrap()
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

fn replay(server: &Value) -> (TcpStream, JoinHandle<Vec<u8>>) {
    let steps: Vec<(usize, Vec<u8>)> = server
        .as_array()
        .unwrap()
        .iter()
        .map(|s| (s["after"].as_u64().unwrap() as usize, unhex(&s["send"])))
        .collect();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    let (mut sock, _) = listener.accept().unwrap();
    let handle = thread::spawn(move || {
        sock.set_read_timeout(Some(Duration::from_secs(10)))
            .unwrap();
        let mut received = Vec::new();
        let mut buf = vec![0u8; 65536];
        for (after, data) in steps {
            while received.len() < after {
                match sock.read(&mut buf) {
                    Ok(n) if n > 0 => received.extend_from_slice(&buf[..n]),
                    _ => return received,
                }
            }
            sock.write_all(&data).unwrap();
        }
        while let Ok(n) = sock.read(&mut buf) {
            if n == 0 {
                break;
            }
            received.extend_from_slice(&buf[..n]);
        }
        received
    });
    (client, handle)
}

fn client_over(sock: TcpStream, headers: Vec<(String, String)>) -> H2Client {
    let sock = Mutex::new(Some(sock));
    H2Client::with_connector(
        headers,
        Box::new(move |host, _| {
            let tcp = sock.lock().unwrap().take().expect("one connection");
            H2Conn::with_wire(host, Box::new(tcp))
        }),
    )
}

fn resp(r: std::io::Result<Response>) -> Value {
    match r {
        Ok(r) => json!({"status": r.status, "headers": r.headers, "body": hex::encode(&r.content)}),
        Err(e) => json!({"error": e.to_string()}),
    }
}

fn recv(d: &DuplexStream) -> Value {
    json!({"recv": d.recv(Some(Duration::from_secs(2))).map(hex::encode)})
}

fn assert_bytes(got: &[u8], want: &[u8]) {
    let at = got
        .iter()
        .zip(want)
        .position(|(a, b)| a != b)
        .unwrap_or(got.len().min(want.len()));
    assert!(
        got == want,
        "client bytes differ at {at} (got {}, want {} bytes)",
        got.len(),
        want.len()
    );
}

#[test]
fn preface_and_header_order() {
    let fx = fixture("transport_h2.json");
    assert_eq!(
        hex::encode([h2::preface_settings(), h2::window_update()].concat()),
        fx["preface"].as_str().unwrap()
    );
    let input: Vec<(String, String)> = [
        ("user-agent", "UA"),
        ("x-line-access", "T"),
        ("X-Line-Application", "A"),
        ("x-lal", "zh_TW"),
        ("x-lpv", "1"),
        ("content-type", "application/x-thrift"),
        ("accept-encoding", "gzip"),
        ("x-lai", "5"),
        ("X-LAI", "6"),
    ]
    .iter()
    .map(|(k, v)| (k.to_string(), v.to_string()))
    .collect();
    assert_eq!(h2::ordered_headers(&input, &[]), pairs(&fx["ordered"]));
    let own: Vec<(String, String)> = [("user-agent", "UA"), ("x-line-access", "T"), ("x-lai", "5")]
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect();
    assert_eq!(
        h2::ordered_headers(&own, &["x-line-access"]),
        pairs(&fx["ordered_own_first"])
    );
}

#[test]
fn client_frames_match_h2pool() {
    let fx = fixture("transport_h2.json");
    let sc = &fx["client"];
    let (sock, server) = replay(&sc["server"]);
    let base = vec![
        ("user-agent".to_string(), "Line/26.19.0".to_string()),
        ("x-lpv".to_string(), "1".to_string()),
    ];
    let c = client_over(sock, base);
    let big_request: String = (0..7500).map(|i| format!("{i:04x}")).collect();
    let upload: Vec<u8> = (0..40000u32).map(|i| (i * 31 % 251) as u8).collect();
    let thrift = b"\x82\x21\x01\x0agetProfile\x00";
    let own = [
        ("x-line-access", "TOKEN"),
        ("x-lai", "5"),
        ("Content-Type", "application/x-thrift"),
    ];
    let push_headers = [
        ("x-lai", "1"),
        ("content-type", "application/octet-stream"),
        ("x-line-access", "TOKEN"),
        ("user-agent", "Line/26.19.0"),
    ];
    let push = format!("{URL}/PUSH/1/subs?m=20");
    let mut results = vec![
        resp(c.post(&format!("{URL}/S4"), thrift, &own, T)),
        resp(c.post(&format!("{URL}/S4"), thrift, &own, T)),
        resp(c.post(
            &format!("{URL}/RE4?x=1"),
            b"body-3",
            &[
                ("x-line-access", "TOKEN"),
                ("x-big", &big_request),
                ("Connection", "keep-alive"),
                ("x-space", "  padded  "),
            ],
            T,
        )),
        resp(c.post(
            &format!("{URL}/upload"),
            &upload,
            &[("x-line-access", "TOKEN")],
            T,
        )),
        resp(c.get(
            &format!("{URL}/r/talk/m/1"),
            &[("User-Agent", "Line/26.19.0"), ("Accept-Encoding", "gzip")],
            T,
        )),
        resp(c.post_exact(
            &format!("{URL}/oa/r/talk/m/copy.obs"),
            b"{}",
            &[
                ("X-Obs-Params", "e30="),
                ("Content-Type", "application/json"),
                ("content-length", "2"),
                ("accept-encoding", "gzip"),
            ],
            T,
        )),
    ];
    let d = c
        .open_duplex(&push, &push_headers, Duration::from_secs(3))
        .unwrap();
    results.push(json!({"status": d.status}));
    d.send(b"ping-1").unwrap();
    results.push(recv(&d));
    d.send(b"bye").unwrap();
    results.push(recv(&d));
    results.push(recv(&d));
    d.close();
    results.push(json!({"closed": true}));
    let d = c
        .open_duplex(&push, &push_headers, Duration::from_secs(3))
        .unwrap();
    results.push(json!({"status": d.status}));
    d.close();
    results.push(json!({"closed": true}));
    results.push(resp(c.post(
        &format!("{URL}/S4"),
        b"x",
        &[("x-line-access", "TOKEN")],
        T,
    )));
    results.push(resp(c.post(&format!("{URL}/S5"), b"", &[], T)));
    c.close();
    for (got, want) in results.iter().zip(sc["results"].as_array().unwrap()) {
        assert_eq!(got, want);
    }
    assert_bytes(&server.join().unwrap(), &unhex(&sc["client"]));
}

#[test]
fn goaway_fails_open_streams() {
    let fx = fixture("transport_h2.json");
    let sc = &fx["goaway"];
    let (sock, server) = replay(&sc["server"]);
    let c = client_over(
        sock,
        vec![
            ("user-agent".into(), "Line/26.19.0".into()),
            ("x-lpv".into(), "1".into()),
        ],
    );
    let got = resp(c.post(&format!("{URL}/S4"), b"x", &[], T));
    assert_eq!(got, sc["results"][0]);
    c.close();
    assert_bytes(&server.join().unwrap(), &unhex(&sc["client"]));
}

fn value(ftype: u64, v: &Value) -> ThriftValue {
    match ftype {
        8 => ThriftValue::I32(v.as_i64().unwrap() as i32),
        11 => ThriftValue::String(v.as_str().unwrap().to_string()),
        12 => ThriftValue::Struct(params(v)),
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
        ThriftValue::Bool(b) => json!(b),
        ThriftValue::Byte(n) => json!(n),
        ThriftValue::I16(n) => json!(n),
        ThriftValue::I32(n) => json!(n),
        ThriftValue::I64(n) => json!(n),
        ThriftValue::Double(n) => json!(n),
        ThriftValue::String(s) => json!({"bytes": hex::encode(s)}),
        ThriftValue::Binary(b) => json!({"bytes": hex::encode(b)}),
        ThriftValue::List(_, items) | ThriftValue::Set(_, items) => {
            items.iter().map(to_json).collect()
        }
        ThriftValue::Map(_, _, entries) => {
            json!({"map": entries.iter().map(|(k, v)| vec![to_json(k), to_json(v)]).collect::<Vec<_>>()})
        }
        ThriftValue::Struct(fields) => {
            json!({"map": fields.iter().map(|(id, v)| vec![json!(id), to_json(v)]).collect::<Vec<_>>()})
        }
    }
}

fn outcome(result: Result<Value, Error>) -> Value {
    match result {
        Ok(v) => v,
        Err(Error::Native(e)) => json!({"native": {
            "method": e.method, "code": e.code, "message": e.message, "status": e.status, "declared": e.declared,
            "local": e.local, "result_field": e.result_field, "str": e.to_string(),
        }}),
        Err(e) => json!({"io": e.to_string()}),
    }
}

#[test]
fn transport_requests_and_errors_match_python() {
    let fx = fixture("transport.json");
    let device = AndroidTabletDevice::default();
    assert_eq!(device.host(), fx["host"].as_str().unwrap());
    let base: Vec<(String, String)> = device
        .headers()
        .into_iter()
        .map(|(k, v)| (k.to_string(), v))
        .collect();
    assert_eq!(base, pairs(&fx["base_headers"]));
    let (sock, server) = replay(&fx["server"]);
    let t = Transport::with_client(device, client_over(sock, base));
    let refresh = Arc::new(Mutex::new(Vec::new()));
    let seen = refresh.clone();
    t.set_on_refresh_required(move |token| seen.lock().unwrap().push(token.map(str::to_string)));
    for (call, want) in fx["calls"]
        .as_array()
        .unwrap()
        .iter()
        .zip(fx["results"].as_array().unwrap())
    {
        let (path, method) = (call[1].as_str().unwrap(), call[2].as_str().unwrap());
        let headers: Vec<(&str, &str)> = call[4]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str().unwrap()))
            .collect();
        let before = refresh.lock().unwrap().len();
        let timeout = Some(Duration::from_secs(40));
        let mut got = outcome(if call[0] == "raw" {
            t.call_raw(path, &unhex(&call[3]), method, &headers, timeout)
                .map(|b| json!({"raw": hex::encode(b)}))
        } else {
            t.call(path, method, &params(&call[3]), &headers, timeout)
                .map(|v| json!({"ok": v.as_ref().map(to_json)}))
        });
        got["refresh"] = json!(refresh.lock().unwrap()[before..]);
        assert_eq!(&got, want, "{call}");
    }
    t.close();
    assert_bytes(&server.join().unwrap(), &unhex(&fx["client"]));
}

#[test]
fn read_timeouts() {
    assert_eq!(
        Transport::read_timeout("/S4", Some(Duration::from_secs(30))),
        Duration::from_secs(20)
    );
    assert_eq!(
        Transport::read_timeout(SQR_LP_PATH, Some(Duration::from_secs(160))),
        Duration::from_secs(160)
    );
    assert_eq!(
        Transport::read_timeout(SQR_LP_PATH, None),
        Duration::from_secs(30)
    );
}

#[test]
fn declared_exception() {
    let result = vec![(
        1,
        ThriftValue::Struct(vec![
            (1, ThriftValue::I32(20)),
            (2, ThriftValue::Binary(b"certificate invalid".to_vec())),
        ]),
    )];
    let e = unwrap_result("verifyCertificate", result).unwrap_err();
    assert_eq!(e.code, Some(20));
    assert!(e.message.contains("invalid") && e.declared && e.result_field == Some(1));
    assert_eq!(unwrap_result("void", vec![]).unwrap(), None);
}

#[test]
fn invalid_settings_fail_the_connection() {
    let settings = "000006040000000000000500000064";
    let (sock, server) = replay(&json!([{"after": 1, "send": settings}]));
    let c = client_over(sock, Vec::new());
    let got = resp(c.post(&format!("{URL}/S4"), b"x", &[], T));
    assert_eq!(got, json!({"error": "invalid SETTINGS value"}));
    c.close();
    server.join().unwrap();
}
