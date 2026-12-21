use std::collections::HashMap;

use aes::cipher::{KeyIvInit, StreamCipher};
use aes::Aes128;
use hmac::{Hmac, Mac};
use sha1::Sha1;

use super::Error;

pub const KEYING_LEN: usize = 30;
const TAG_LEN: usize = 10;

#[derive(Debug, Clone)]
pub struct Srtp {
    pub cipher_key: [u8; 16],
    pub cipher_salt: [u8; 14],
    pub auth_key: [u8; 20],
    rocs: HashMap<u32, u32>,
}

fn keystream(key: &[u8; 16], iv: [u8; 16], data: &mut [u8]) {
    ctr::Ctr128BE::<Aes128>::new(key.into(), &iv.into()).apply_keystream(data);
}

fn derive(master_key: &[u8; 16], salt: &[u8], label: u8, out: &mut [u8]) {
    let mut iv = [0u8; 16];
    iv[..14].copy_from_slice(salt);
    iv[7] ^= label;
    out.fill(0);
    keystream(master_key, iv, out);
}

impl Srtp {
    pub fn new(keying: &[u8]) -> Result<Self, Error> {
        if keying.len() != KEYING_LEN {
            return Err(Error::Protocol(format!(
                "SRTP master keying must be {KEYING_LEN} bytes, got {}",
                keying.len()
            )));
        }
        let master: [u8; 16] = keying[..16].try_into().expect("16 bytes");
        let salt = &keying[16..];
        let mut ctx = Self {
            cipher_key: [0; 16],
            cipher_salt: [0; 14],
            auth_key: [0; 20],
            rocs: HashMap::new(),
        };
        derive(&master, salt, 0, &mut ctx.cipher_key);
        derive(&master, salt, 1, &mut ctx.auth_key);
        derive(&master, salt, 2, &mut ctx.cipher_salt);
        Ok(ctx)
    }

    fn crypt(&self, ssrc: u32, roc: u32, seq: u16, payload: &mut [u8]) {
        let mut iv = [0u8; 16];
        iv[..14].copy_from_slice(&self.cipher_salt);
        for (i, b) in ssrc.to_be_bytes().iter().enumerate() {
            iv[4 + i] ^= b;
        }
        for (i, b) in roc.to_be_bytes().iter().enumerate() {
            iv[8 + i] ^= b;
        }
        let [s0, s1] = seq.to_be_bytes();
        iv[12] ^= s0;
        iv[13] ^= s1;
        keystream(&self.cipher_key, iv, payload);
    }

    fn tag(&self, packet: &[u8], roc: u32) -> [u8; TAG_LEN] {
        let mut mac = Hmac::<Sha1>::new_from_slice(&self.auth_key).expect("any key length");
        mac.update(packet);
        mac.update(&roc.to_be_bytes());
        mac.finalize().into_bytes()[..TAG_LEN]
            .try_into()
            .expect("10 bytes")
    }

    pub fn encrypt(&mut self, rtp: &[u8]) -> Result<Vec<u8>, Error> {
        let header_len = header_len(rtp)?;
        let (seq, ssrc) = seq_ssrc(rtp);
        let roc = self.rocs.get(&ssrc).copied().unwrap_or(0);
        let mut out = rtp.to_vec();
        self.crypt(ssrc, roc, seq, &mut out[header_len..]);
        let tag = self.tag(&out, roc);
        out.extend_from_slice(&tag);
        self.rocs.insert(
            ssrc,
            if seq == 0xffff {
                roc.wrapping_add(1)
            } else {
                roc
            },
        );
        Ok(out)
    }

    pub fn decrypt(&self, srtp: &[u8]) -> Result<Vec<u8>, Error> {
        if srtp.len() < 12 + TAG_LEN {
            return Err(Error::Protocol("SRTP packet too short".into()));
        }
        let (inner, tag) = srtp.split_at(srtp.len() - TAG_LEN);
        let (seq, ssrc) = seq_ssrc(srtp);
        let roc = self.rocs.get(&ssrc).copied().unwrap_or(0);
        if !super::planet::crypto::tag_equals(tag, &self.tag(inner, roc)) {
            return Err(Error::Protocol("SRTP auth tag mismatch".into()));
        }
        let header_len = header_len(inner)?;
        let mut out = inner.to_vec();
        self.crypt(ssrc, roc, seq, &mut out[header_len..]);
        Ok(out)
    }
}

fn seq_ssrc(p: &[u8]) -> (u16, u32) {
    (
        u16::from_be_bytes([p[2], p[3]]),
        u32::from_be_bytes([p[8], p[9], p[10], p[11]]),
    )
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Rtp<'a> {
    pub payload_type: u8,
    pub marker: bool,
    pub seq: u16,
    pub timestamp: u32,
    pub ssrc: u32,
    pub payload: &'a [u8],
}

pub fn build_rtp(r: &Rtp, extension_profile: Option<u16>) -> Vec<u8> {
    let mut out = Vec::with_capacity(16 + r.payload.len());
    out.push(if extension_profile.is_some() {
        0x90
    } else {
        0x80
    });
    out.push(u8::from(r.marker) << 7 | (r.payload_type & 0x7f));
    out.extend_from_slice(&r.seq.to_be_bytes());
    out.extend_from_slice(&r.timestamp.to_be_bytes());
    out.extend_from_slice(&r.ssrc.to_be_bytes());
    if let Some(profile) = extension_profile {
        out.extend_from_slice(&profile.to_be_bytes());
        out.extend_from_slice(&[0, 0]);
    }
    out.extend_from_slice(r.payload);
    out
}

pub fn parse_rtp(p: &[u8]) -> Result<Rtp<'_>, Error> {
    let header_len = header_len(p)?;
    let (seq, ssrc) = seq_ssrc(p);
    Ok(Rtp {
        payload_type: p[1] & 0x7f,
        marker: p[1] & 0x80 != 0,
        seq,
        timestamp: u32::from_be_bytes([p[4], p[5], p[6], p[7]]),
        ssrc,
        payload: &p[header_len..],
    })
}

fn header_len(p: &[u8]) -> Result<usize, Error> {
    let short = || Error::Protocol("RTP too short".into());
    if p.len() < 12 {
        return Err(short());
    }
    let mut off = 12 + usize::from(p[0] & 0x0f) * 4;
    if p[0] & 0x10 != 0 {
        let words = p.get(off + 2..off + 4).ok_or_else(short)?;
        off += 4 + usize::from(u16::from_be_bytes([words[0], words[1]])) * 4;
    }
    if p.len() < off {
        return Err(short());
    }
    Ok(off)
}

pub fn is_rtp_like(wire: &[u8]) -> bool {
    wire.len() >= 12 && wire[0] & 0xc0 == 0x80
}
