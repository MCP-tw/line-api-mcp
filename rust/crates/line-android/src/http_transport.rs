use line_core::{LineError, LineResult, Transport, TransportResponse};
use std::collections::BTreeMap;
use std::time::Duration;

pub struct LegyHttpTransport {
    base_url: String,
    client: reqwest::Client,
    rt: tokio::runtime::Runtime,
}

impl LegyHttpTransport {
    pub fn new(base_url: impl Into<String>) -> LineResult<Self> {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|e| LineError::new(e.to_string()))?;
        let client = reqwest::Client::builder()
            .http2_adaptive_window(true)
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(20))
            .build()
            .map_err(|e| LineError::new(e.to_string()))?;
        Ok(Self {
            base_url: base_url.into().trim_end_matches('/').to_string(),
            client,
            rt,
        })
    }

    pub fn client(&self) -> &reqwest::Client {
        &self.client
    }

    fn url(&self, path: &str) -> String {
        if path.starts_with("http://") || path.starts_with("https://") {
            path.to_string()
        } else {
            format!("{}{}", self.base_url, path)
        }
    }

    fn collect_headers(resp: &reqwest::Response) -> BTreeMap<String, String> {
        let mut out = BTreeMap::new();
        for (k, v) in resp.headers().iter() {
            if let Ok(s) = v.to_str() {
                out.insert(k.as_str().to_ascii_lowercase(), s.to_string());
            }
        }
        out
    }
}

pub fn parse_raw_http_response(raw: &[u8]) -> LineResult<TransportResponse> {
    let sep = b"\r\n\r\n";
    let mut header_end = None;
    let mut start = 0;
    while let Some(pos) = raw[start..].windows(4).position(|w| w == sep) {
        let abs = start + pos;
        if raw[start..abs].starts_with(b"HTTP/") {
            header_end = Some((start, abs));
        }
        start = abs + 4;
    }
    let Some((hs, he)) = header_end else {
        return Err(LineError::new("invalid HTTP response"));
    };
    let head_str = String::from_utf8_lossy(&raw[hs..he]);
    let mut lines = head_str.lines();
    let status = lines
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|s| s.parse::<u16>().ok())
        .unwrap_or(200);
    let mut headers = BTreeMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    Ok(TransportResponse {
        status,
        headers,
        body: raw[he + 4..].to_vec(),
    })
}

impl Transport for LegyHttpTransport {
    fn post(
        &self,
        path: &str,
        body: &[u8],
        extra_headers: &BTreeMap<String, String>,
        access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        let url = self.url(path);
        let mut req = self.client.post(&url).body(body.to_vec());
        for (k, v) in extra_headers {
            req = req.header(k.as_str(), v.as_str());
        }
        if let Some(tok) = access_token {
            req = req.header("x-line-access", tok);
        }
        self.rt.block_on(async move {
            let resp = req.send().await.map_err(|e| LineError::new(e.to_string()))?;
            let status = resp.status().as_u16();
            let headers = Self::collect_headers(&resp);
            let bytes = resp.bytes().await.map_err(|e| LineError::new(e.to_string()))?;
            Ok(TransportResponse {
                status,
                headers,
                body: bytes.to_vec(),
            })
        })
    }

    fn get(
        &self,
        path: &str,
        extra_headers: &BTreeMap<String, String>,
        access_token: Option<&str>,
    ) -> LineResult<TransportResponse> {
        let url = self.url(path);
        let mut req = self.client.get(&url);
        for (k, v) in extra_headers {
            req = req.header(k.as_str(), v.as_str());
        }
        if let Some(tok) = access_token {
            req = req.header("x-line-access", tok);
        }
        self.rt.block_on(async move {
            let resp = req.send().await.map_err(|e| LineError::new(e.to_string()))?;
            let status = resp.status().as_u16();
            let headers = Self::collect_headers(&resp);
            let bytes = resp.bytes().await.map_err(|e| LineError::new(e.to_string()))?;
            Ok(TransportResponse {
                status,
                headers,
                body: bytes.to_vec(),
            })
        })
    }
}
