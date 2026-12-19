use crate::config::AndroidTabletDevice;
use crate::push_codec::{status_frame, subscription_mask, PING_CYCLE_DEFAULT, PUSH_PATH, SERVICES};
use crate::push_loop::PushDriver;
use bytes::Bytes;
use line_core::{Device, LineError, LineResult};
use rustls::pki_types::ServerName;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tokio::net::TcpStream;
use tokio_rustls::TlsConnector;

pub struct PushStreamConfig {
    pub host: String,
    pub port: u16,
    pub access_token: String,
    pub device: AndroidTabletDevice,
    pub foreground: bool,
    pub ping_interval: u16,
}

impl PushStreamConfig {
    pub fn new(host: impl Into<String>, access_token: impl Into<String>, device: AndroidTabletDevice) -> Self {
        Self {
            host: host.into(),
            port: 443,
            access_token: access_token.into(),
            device,
            foreground: true,
            ping_interval: PING_CYCLE_DEFAULT,
        }
    }
}

pub fn build_push_request(cfg: &PushStreamConfig) -> LineResult<http::Request<()>> {
    let uri = format!(
        "https://{}{}?m={}",
        cfg.host,
        PUSH_PATH,
        subscription_mask(SERVICES)
    );
    let mut builder = http::Request::builder()
        .method("POST")
        .uri(&uri)
        .header("content-type", "application/octet-stream")
        .header("x-line-access", &cfg.access_token);
    for (k, v) in cfg.device.headers() {
        if k != "content-type" {
            builder = builder.header(k.as_str(), v.as_str());
        }
    }
    builder.body(()).map_err(|e| LineError::new(e.to_string()))
}

fn tls_connector() -> LineResult<TlsConnector> {
    let mut root_store = rustls::RootCertStore::empty();
    root_store.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let mut config = rustls::ClientConfig::builder()
        .with_root_certificates(root_store)
        .with_no_client_auth();
    config.alpn_protocols = vec![b"h2".to_vec()];
    Ok(TlsConnector::from(Arc::new(config)))
}

pub async fn run_push_stream(
    cfg: PushStreamConfig,
    mut driver: PushDriver,
    stop: Arc<AtomicBool>,
    initial_revision: i64,
) -> LineResult<()> {
    let tcp = TcpStream::connect((cfg.host.as_str(), cfg.port))
        .await
        .map_err(|e| LineError::new(e.to_string()))?;
    let server_name = ServerName::try_from(cfg.host.clone())
        .map_err(|e| LineError::new(e.to_string()))?;
    let tls = tls_connector()?
        .connect(server_name, tcp)
        .await
        .map_err(|e| LineError::new(e.to_string()))?;

    let (mut client, conn) = h2::client::handshake(tls)
        .await
        .map_err(|e| LineError::new(e.to_string()))?;
    tokio::spawn(async move {
        let _ = conn.await;
    });

    let req = build_push_request(&cfg)?;
    let (resp_fut, mut send_stream) = client
        .send_request(req, false)
        .map_err(|e| LineError::new(e.to_string()))?;

    let st_frame = status_frame(cfg.foreground, cfg.ping_interval);
    send_stream
        .send_data(Bytes::from(st_frame), false)
        .map_err(|e| LineError::new(e.to_string()))?;

    let sync_frame = driver.build_sync_frame(initial_revision, 0, 0)?;
    send_stream
        .send_data(Bytes::from(sync_frame), false)
        .map_err(|e| LineError::new(e.to_string()))?;

    let resp = resp_fut.await.map_err(|e| LineError::new(e.to_string()))?;
    if !resp.status().is_success() {
        return Err(LineError::with_code(
            format!("push stream HTTP {}", resp.status().as_u16()),
            resp.status().as_u16() as i64,
        ));
    }

    let mut recv_body = resp.into_body();
    while !stop.load(Ordering::SeqCst) {
        let Some(chunk) = recv_body.data().await else {
            break;
        };
        let bytes = chunk.map_err(|e| LineError::new(e.to_string()))?;
        let _ = recv_body.flow_control().release_capacity(bytes.len());
        let step = driver.feed_bytes(&bytes)?;
        for out in step.outbound_frames {
            send_stream
                .send_data(Bytes::from(out), false)
                .map_err(|e| LineError::new(e.to_string()))?;
        }
        if step.force_logout {
            return Err(LineError::not_logged_in("forced logout from push stream"));
        }
        if let Some(secs) = step.retry_after {
            return Err(LineError::with_code(
                format!("push retry-after {secs}s"),
                503,
            ));
        }
    }
    let _ = send_stream.send_data(Bytes::new(), true);
    Ok(())
}
