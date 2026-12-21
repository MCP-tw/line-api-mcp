use std::io::{self, Read};
use std::time::Duration;

use flate2::read::{DeflateDecoder, GzDecoder, ZlibDecoder};

use super::wire::{connect_tcp, TlsWire, Wire};
use super::{split_url, Response};

pub type Connector = Box<dyn Fn(&str, &str, u16) -> io::Result<Box<dyn Wire>> + Send + Sync>;

pub struct Http1Client {
    connect: Connector,
}

impl Http1Client {
    pub fn new(timeout: Duration) -> Self {
        Self::with_connector(Box::new(move |scheme, host, port| {
            connect(scheme, host, port, timeout)
        }))
    }

    pub fn with_connector(connect: Connector) -> Self {
        Self { connect }
    }

    pub fn request(
        &self,
        method: &str,
        url: &str,
        headers: &[(&str, &str)],
        body: &[u8],
    ) -> io::Result<Response> {
        let u = split_url(url)?;
        let default_port = if u.scheme == "https" { 443 } else { 80 };
        let port = u.port.unwrap_or(default_port);
        let wire = (self.connect)(&u.scheme, &u.host, port)?;
        let request = build_request(
            method,
            &u.host,
            u.port.filter(|&p| p != default_port),
            &u.target,
            headers,
            body,
        );
        wire.send(&request)?;
        let mut reader = LineReader {
            wire: wire.as_ref(),
            buf: Vec::new(),
        };
        let response = read_response(&mut reader, method);
        wire.close();
        response
    }
}

fn connect(scheme: &str, host: &str, port: u16, timeout: Duration) -> io::Result<Box<dyn Wire>> {
    if scheme == "https" {
        let wire = TlsWire::connect(host, port, b"http/1.1", timeout)?;
        Ok(Box::new(wire))
    } else {
        let tcp = connect_tcp(host, port, timeout)?;
        tcp.set_read_timeout(Some(timeout))?;
        tcp.set_write_timeout(Some(timeout))?;
        Ok(Box::new(tcp))
    }
}

fn build_request(
    method: &str,
    host: &str,
    port: Option<u16>,
    target: &str,
    headers: &[(&str, &str)],
    body: &[u8],
) -> Vec<u8> {
    let has = |name: &str| headers.iter().any(|(k, _)| k.eq_ignore_ascii_case(name));
    let mut lines: Vec<(String, String)> = headers
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect();
    if !body.is_empty() && !has("content-length") {
        lines.push(("Content-Length".into(), body.len().to_string()));
    }
    let mut auto = Vec::new();
    if !has("host") {
        auto.push((
            "Host".to_string(),
            port.map_or(host.to_string(), |p| format!("{host}:{p}")),
        ));
    }
    let has_length = lines.iter().any(|(k, _)| {
        k.eq_ignore_ascii_case("content-length") || k.eq_ignore_ascii_case("transfer-encoding")
    });
    if !has_length && matches!(method, "POST" | "PUT" | "PATCH") {
        auto.push(("Content-Length".into(), "0".into()));
    }
    auto.extend(lines);
    let (hosts, rest): (Vec<_>, Vec<_>) = auto
        .into_iter()
        .partition(|(k, _)| k.eq_ignore_ascii_case("host"));
    let target = if target.is_empty() || target.starts_with('?') {
        format!("/{target}")
    } else {
        target.to_string()
    };
    let mut out = format!("{method} {target} HTTP/1.1\r\n").into_bytes();
    for (k, v) in hosts.into_iter().chain(rest) {
        out.extend_from_slice(format!("{k}: {v}\r\n").as_bytes());
    }
    out.extend_from_slice(b"\r\n");
    out.extend_from_slice(body);
    out
}

struct LineReader<'a> {
    wire: &'a dyn Wire,
    buf: Vec<u8>,
}

impl LineReader<'_> {
    fn fill(&mut self) -> io::Result<bool> {
        let mut chunk = [0u8; 16384];
        let n = self.wire.recv(&mut chunk)?;
        self.buf.extend_from_slice(&chunk[..n]);
        Ok(n > 0)
    }

    fn line(&mut self) -> io::Result<String> {
        loop {
            if let Some(i) = self.buf.windows(2).position(|w| w == b"\r\n") {
                let line = String::from_utf8_lossy(&self.buf[..i]).into_owned();
                self.buf.drain(..i + 2);
                return Ok(line);
            }
            if !self.fill()? {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "server disconnected",
                ));
            }
        }
    }

    fn exact(&mut self, n: usize) -> io::Result<Vec<u8>> {
        while self.buf.len() < n {
            if !self.fill()? {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "incomplete body",
                ));
            }
        }
        Ok(self.buf.drain(..n).collect())
    }

    fn rest(&mut self) -> io::Result<Vec<u8>> {
        while self.fill()? {}
        Ok(std::mem::take(&mut self.buf))
    }
}

fn read_response(r: &mut LineReader, method: &str) -> io::Result<Response> {
    let (status, headers) = loop {
        let line = r.line()?;
        let status: u16 = line
            .split_whitespace()
            .nth(1)
            .and_then(|s| s.parse().ok())
            .ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("bad status line: {line}"),
                )
            })?;
        let mut headers = Vec::new();
        loop {
            let line = r.line()?;
            if line.is_empty() {
                break;
            }
            if let Some((k, v)) = line.split_once(':') {
                headers.push((k.trim().to_ascii_lowercase(), v.trim().to_string()));
            }
        }
        if !(100..200).contains(&status) {
            break (status, headers);
        }
    };
    let response = Response {
        status,
        headers,
        content: Vec::new(),
    };
    let no_body = method == "HEAD" || status == 204 || status == 304;
    let chunked = response
        .header("transfer-encoding")
        .is_some_and(|v| v.to_ascii_lowercase().contains("chunked"));
    let raw = if no_body {
        Vec::new()
    } else if chunked {
        read_chunked(r)?
    } else if let Some(len) = response.header("content-length") {
        let len = len
            .split(',')
            .next()
            .unwrap_or_default()
            .trim()
            .parse()
            .map_err(io::Error::other)?;
        r.exact(len)?
    } else {
        r.rest()?
    };
    let content = decode_content(raw, response.header("content-encoding").as_deref())?;
    Ok(Response {
        content,
        ..response
    })
}

fn read_chunked(r: &mut LineReader) -> io::Result<Vec<u8>> {
    let mut body = Vec::new();
    loop {
        let line = r.line()?;
        let size = usize::from_str_radix(line.split(';').next().unwrap_or_default().trim(), 16)
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "bad chunk size"))?;
        if size == 0 {
            while !r.line()?.is_empty() {}
            return Ok(body);
        }
        body.extend(r.exact(size)?);
        r.line()?;
    }
}

fn decode_content(mut body: Vec<u8>, encoding: Option<&str>) -> io::Result<Vec<u8>> {
    let Some(encoding) = encoding else {
        return Ok(body);
    };
    for coding in encoding
        .split(',')
        .map(|c| c.trim().to_ascii_lowercase())
        .rev()
    {
        let mut out = Vec::new();
        match coding.as_str() {
            "gzip" | "x-gzip" => {
                GzDecoder::new(body.as_slice()).read_to_end(&mut out)?;
            }
            "deflate" => {
                if ZlibDecoder::new(body.as_slice())
                    .read_to_end(&mut out)
                    .is_err()
                {
                    out.clear();
                    DeflateDecoder::new(body.as_slice()).read_to_end(&mut out)?;
                }
            }
            "br" => {
                brotli_decompressor::Decompressor::new(body.as_slice(), 4096)
                    .read_to_end(&mut out)?;
            }
            _ => continue,
        }
        body = out;
    }
    Ok(body)
}
