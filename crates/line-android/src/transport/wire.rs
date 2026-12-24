use std::io::{self, Read, Write};
use std::net::{Shutdown, TcpStream, ToSocketAddrs};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore};

pub trait Wire: Send + Sync {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize>;
    fn send(&self, data: &[u8]) -> io::Result<()>;
    fn close(&self);
}

impl Wire for TcpStream {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        (&*self).read(buf)
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        (&*self).write_all(data)
    }

    fn close(&self) {
        let _ = self.shutdown(Shutdown::Both);
    }
}

pub fn connect_tcp(host: &str, port: u16, timeout: Duration) -> io::Result<TcpStream> {
    let mut last = io::Error::new(io::ErrorKind::NotFound, format!("no address for {host}"));
    for addr in (host, port).to_socket_addrs()? {
        match TcpStream::connect_timeout(&addr, timeout) {
            Ok(tcp) => return Ok(tcp),
            Err(e) => last = e,
        }
    }
    Err(last)
}

fn config(alpn: &'static [u8]) -> Arc<ClientConfig> {
    static H2: OnceLock<Arc<ClientConfig>> = OnceLock::new();
    static HTTP1: OnceLock<Arc<ClientConfig>> = OnceLock::new();
    static PLAIN: OnceLock<Arc<ClientConfig>> = OnceLock::new();
    let cell = match alpn {
        b"h2" => &H2,
        b"" => &PLAIN,
        _ => &HTTP1,
    };
    cell.get_or_init(|| {
        let roots = RootCertStore {
            roots: webpki_roots::TLS_SERVER_ROOTS.to_vec(),
        };
        let mut config = ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::aws_lc_rs::default_provider(),
        ))
        .with_safe_default_protocol_versions()
        .expect("default TLS versions")
        .with_root_certificates(roots)
        .with_no_client_auth();
        if !alpn.is_empty() {
            config.alpn_protocols = vec![alpn.to_vec()];
        }
        Arc::new(config)
    })
    .clone()
}

struct TlsState {
    conn: ClientConnection,
    plain: Vec<u8>,
    eof: bool,
}

pub struct TlsWire {
    tcp: TcpStream,
    tls: Mutex<TlsState>,
}

impl TlsWire {
    pub fn connect(
        host: &str,
        port: u16,
        alpn: &'static [u8],
        timeout: Duration,
    ) -> io::Result<Self> {
        let mut tcp = connect_tcp(host, port, timeout)?;
        tcp.set_read_timeout(Some(timeout))?;
        tcp.set_write_timeout(Some(timeout))?;
        let name = ServerName::try_from(host.to_string()).map_err(io::Error::other)?;
        let mut conn = ClientConnection::new(config(alpn), name).map_err(io::Error::other)?;
        while conn.is_handshaking() {
            conn.complete_io(&mut tcp)?;
        }
        Ok(Self {
            tcp,
            tls: Mutex::new(TlsState {
                conn,
                plain: Vec::new(),
                eof: false,
            }),
        })
    }

    pub fn alpn(&self) -> Option<Vec<u8>> {
        self.tls
            .lock()
            .unwrap()
            .conn
            .alpn_protocol()
            .map(<[u8]>::to_vec)
    }

    pub fn set_timeout(&self, timeout: Option<Duration>) -> io::Result<()> {
        self.tcp.set_read_timeout(timeout)?;
        self.tcp.set_write_timeout(timeout)
    }
}

impl Wire for TlsWire {
    fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        let mut raw = vec![0u8; 16384];
        loop {
            {
                let mut st = self.tls.lock().unwrap();
                if !st.plain.is_empty() {
                    let n = buf.len().min(st.plain.len());
                    buf[..n].copy_from_slice(&st.plain[..n]);
                    st.plain.drain(..n);
                    return Ok(n);
                }
                if st.eof {
                    return Ok(0);
                }
            }
            let n = (&self.tcp).read(&mut raw)?;
            let mut st = self.tls.lock().unwrap();
            if n == 0 {
                st.eof = true;
                continue;
            }
            let mut rd = &raw[..n];
            while !rd.is_empty() {
                st.conn.read_tls(&mut rd)?;
                let state = st.conn.process_new_packets().map_err(io::Error::other)?;
                let available = state.plaintext_bytes_to_read();
                let closed = state.peer_has_closed();
                let start = st.plain.len();
                st.plain.resize(start + available, 0);
                let TlsState { conn, plain, .. } = &mut *st;
                conn.reader().read_exact(&mut plain[start..])?;
                st.eof |= closed;
            }
            while st.conn.wants_write() {
                st.conn.write_tls(&mut &self.tcp)?;
            }
        }
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        let mut st = self.tls.lock().unwrap();
        st.conn.writer().write_all(data)?;
        while st.conn.wants_write() {
            st.conn.write_tls(&mut &self.tcp)?;
        }
        Ok(())
    }

    fn close(&self) {
        let _ = self.tcp.shutdown(Shutdown::Both);
    }
}
