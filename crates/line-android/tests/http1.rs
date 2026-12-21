use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use line_android::transport::http1::Http1Client;
use line_android::transport::wire::Wire;
use serde_json::Value;

fn fixture(name: &str) -> Value {
    let path = format!("{}/../../fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn unhex(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().unwrap()).unwrap()
}

fn read_request(sock: &mut TcpStream) -> Vec<u8> {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 65536];
    loop {
        if let Some(end) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            let head = String::from_utf8_lossy(&buf[..end]).to_ascii_lowercase();
            let length: usize = head
                .lines()
                .find_map(|l| l.strip_prefix("content-length:"))
                .map_or(0, |v| v.trim().parse().unwrap());
            if buf.len() >= end + 4 + length {
                return buf;
            }
        }
        let n = sock.read(&mut chunk).unwrap();
        assert!(n > 0, "client closed early");
        buf.extend_from_slice(&chunk[..n]);
    }
}

#[test]
fn requests_and_responses_match_httpx() {
    let fx = fixture("transport_http1.json");
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let responses: Vec<Vec<u8>> = fx["responses"]
        .as_array()
        .unwrap()
        .iter()
        .map(unhex)
        .collect();
    let server = thread::spawn(move || {
        responses
            .into_iter()
            .map(|response| {
                let (mut sock, _) = listener.accept().unwrap();
                sock.set_read_timeout(Some(Duration::from_secs(10)))
                    .unwrap();
                let request = read_request(&mut sock);
                sock.write_all(&response).unwrap();
                request
            })
            .collect::<Vec<_>>()
    });
    let client = Http1Client::with_connector(Box::new(move |_, _, _| {
        let tcp = TcpStream::connect(addr)?;
        tcp.set_read_timeout(Some(Duration::from_secs(10)))?;
        Ok(Box::new(tcp) as Box<dyn Wire>)
    }));
    for (call, expected) in fx["calls"]
        .as_array()
        .unwrap()
        .iter()
        .zip(fx["results"].as_array().unwrap())
    {
        let headers: Vec<(&str, &str)> = call[2]
            .as_array()
            .unwrap()
            .iter()
            .map(|h| (h[0].as_str().unwrap(), h[1].as_str().unwrap()))
            .collect();
        let r = client
            .request(
                call[0].as_str().unwrap(),
                call[1].as_str().unwrap(),
                &headers,
                &unhex(&call[3]),
            )
            .unwrap();
        assert_eq!(r.status as u64, expected["status"].as_u64().unwrap());
        let got: Vec<Value> = r
            .headers
            .iter()
            .map(|(k, v)| serde_json::json!([k, v]))
            .collect();
        assert_eq!(Value::from(got), expected["headers"]);
        assert_eq!(hex::encode(&r.content), expected["body"].as_str().unwrap());
        assert_eq!(
            r.header("x-a").map(Value::from).unwrap_or(Value::Null),
            expected["x_a"]
        );
    }
    let requests = server.join().unwrap();
    let expected: Vec<Vec<u8>> = fx["requests"]
        .as_array()
        .unwrap()
        .iter()
        .map(unhex)
        .collect();
    for (got, want) in requests.iter().zip(&expected) {
        assert_eq!(String::from_utf8_lossy(got), String::from_utf8_lossy(want));
    }
    assert_eq!(requests.len(), expected.len());
}

#[test]
fn keep_alive_connections_are_reused_per_origin() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let server = thread::spawn(move || {
        let answers: [&[&[u8]]; 2] = [
            &[
                b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\na",
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 1\r\n\r\nb",
            ],
            &[b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nc"],
        ];
        for replies in answers {
            let (mut sock, _) = listener.accept().unwrap();
            sock.set_read_timeout(Some(Duration::from_secs(10)))
                .unwrap();
            for reply in replies {
                read_request(&mut sock);
                sock.write_all(reply).unwrap();
            }
        }
    });
    let connects = Arc::new(AtomicUsize::new(0));
    let counter = connects.clone();
    let client = Http1Client::with_connector(Box::new(move |_, _, _| {
        counter.fetch_add(1, Ordering::SeqCst);
        let tcp = TcpStream::connect(addr)?;
        tcp.set_read_timeout(Some(Duration::from_secs(10)))?;
        Ok(Box::new(tcp) as Box<dyn Wire>)
    }));
    let bodies: Vec<Vec<u8>> = (0..3)
        .map(|_| {
            client
                .request("POST", "https://obs.line-apps.com/r/x", &[], b"x")
                .unwrap()
                .content
        })
        .collect();
    assert_eq!(bodies, [b"a", b"b", b"c"]);
    assert_eq!(connects.load(Ordering::SeqCst), 2);
    server.join().unwrap();
}
