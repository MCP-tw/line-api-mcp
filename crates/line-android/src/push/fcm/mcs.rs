use std::io::{self, ErrorKind};
use std::time::{Duration, Instant};

use super::{failure, Device, PushSignals, Receiver};
use crate::call::planet::proto::{decode, varint, Pb};
use crate::push::Result;
use crate::transport::wire::Wire;

pub const HOST: &str = "mtalk.google.com";
pub const PORTS: [u16; 2] = [5228, 443];
const VERSION: u8 = 41;
const DOMAIN: &str = "mcs.android.com";
const PING: u8 = 0;
const PING_ACK: u8 = 1;
const LOGIN: u8 = 2;
const LOGIN_RESPONSE: u8 = 3;
const CLOSE: u8 = 4;
const DATA: u8 = 8;
const STREAM_ERROR: u8 = 10;
const PING_EVERY: Duration = Duration::from_secs(240);
const REPLY_TIMEOUT: Duration = Duration::from_secs(60);
const MAX_FRAME: usize = 1 << 20;
const MAX_RECEIVED: usize = 100;

struct Frames<'a> {
    wire: &'a dyn Wire,
    buf: Vec<u8>,
    greeted: bool,
    count: u64,
}

impl Frames<'_> {
    fn send(&self, tag: u8, body: &[u8]) -> io::Result<()> {
        let mut out = vec![tag];
        varint(&mut out, body.len() as u64);
        out.extend_from_slice(body);
        self.wire.send(&out)
    }

    fn beat(&self, tag: u8) -> io::Result<()> {
        self.send(tag, &Pb::new().uint(2, self.count).build())
    }

    fn next(&mut self) -> io::Result<Option<(u8, Vec<u8>)>> {
        if let Some(frame) = self.take()? {
            return Ok(Some(frame));
        }
        let mut chunk = [0u8; 16384];
        match self.wire.recv(&mut chunk) {
            Ok(0) => return Err(ErrorKind::UnexpectedEof.into()),
            Ok(n) => self.buf.extend_from_slice(&chunk[..n]),
            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
            Err(e) => return Err(e),
        }
        self.take()
    }

    fn take(&mut self) -> io::Result<Option<(u8, Vec<u8>)>> {
        if !self.greeted && !self.buf.is_empty() {
            self.buf.remove(0);
            self.greeted = true;
        }
        let Some((&tag, rest)) = self.buf.split_first() else {
            return Ok(None);
        };
        let Some(digits) = rest.iter().position(|b| b & 0x80 == 0).map(|i| i + 1) else {
            return Ok(None);
        };
        let size = rest[..digits]
            .iter()
            .rev()
            .try_fold(0usize, |n, b| {
                n.checked_mul(128)?.checked_add(usize::from(b & 0x7f))
            })
            .filter(|&n| n <= MAX_FRAME)
            .ok_or(ErrorKind::InvalidData)?;
        let start = 1 + digits;
        if self.buf.len() < start + size {
            return Ok(None);
        }
        let body = self.buf[start..start + size].to_vec();
        self.buf.drain(..start + size);
        self.count += 1;
        Ok(Some((tag, body)))
    }
}

impl Receiver<'_> {
    pub(super) fn receive(&self, device: &mut Device, signals: &PushSignals) -> Result<()> {
        let wire = (self.google.dial)()?;
        let result = self.listen(wire.as_ref(), device, signals);
        wire.close();
        result
    }

    fn listen(&self, wire: &dyn Wire, device: &mut Device, signals: &PushSignals) -> Result<()> {
        wire.send(&[VERSION])?;
        let mut frames = Frames {
            wire,
            buf: Vec::new(),
            greeted: false,
            count: 0,
        };
        frames.send(LOGIN, &login(device, &self.config.sdk_version()))?;
        let mut heard = Instant::now();
        let mut waiting = Some(heard);
        while self.fresh(device) {
            (signals.check)()?;
            if let Some((tag, body)) = frames.next()? {
                heard = Instant::now();
                waiting = None;
                let fields = decode(&body).map_err(io::Error::other)?;
                match tag {
                    LOGIN_RESPONSE if fields.get(3).is_some() => {
                        let code = fields.bytes(3).and_then(|e| decode(e).ok()?.uint(1));
                        if code == Some(401) {
                            self.store.device().set_push_registration(None)?;
                        }
                        return Err(failure(format!("Google push login: error {code:?}")));
                    }
                    LOGIN_RESPONSE => {
                        device.received.clear();
                        self.save(device)?;
                        (signals.connected)();
                    }
                    PING => frames.beat(PING_ACK)?,
                    DATA => {
                        if let Some(id) = fields.str(9) {
                            let extra = (device.received.len() + 1).saturating_sub(MAX_RECEIVED);
                            device.received.drain(..extra);
                            device.received.push(id);
                            self.save(device)?;
                        }
                        (signals.pushed)();
                    }
                    CLOSE | STREAM_ERROR => return Err(failure("Google closed the push stream")),
                    _ => {}
                }
            }
            match waiting {
                Some(since) if since.elapsed() > REPLY_TIMEOUT => {
                    return Err(io::Error::from(ErrorKind::TimedOut).into());
                }
                None if heard.elapsed() > PING_EVERY => {
                    frames.beat(PING)?;
                    waiting = Some(Instant::now());
                }
                _ => {}
            }
        }
        Ok(())
    }
}

fn login(device: &Device, sdk: &str) -> Vec<u8> {
    let id = device.android_id.to_string();
    let setting = Pb::new().str(1, "new_vc").str(2, "1").build();
    let mut out = Pb::new();
    out.str(1, &format!("android-{sdk}"))
        .str(2, DOMAIN)
        .str(3, &id)
        .str(4, &id)
        .str(5, &device.security_token.to_string())
        .str(6, &format!("android-{:x}", device.android_id))
        .bytes(8, &setting);
    for id in &device.received {
        out.str(10, id);
    }
    out.uint(12, 0).uint(14, 1).uint(16, 2).uint(17, 1).build()
}
