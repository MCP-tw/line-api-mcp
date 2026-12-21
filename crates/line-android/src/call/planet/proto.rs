use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
#[error("protobuf truncated")]
pub struct ProtoError;

#[derive(Debug, Default, Clone)]
pub struct Pb(Vec<u8>);

pub fn varint(out: &mut Vec<u8>, mut v: u64) {
    while v > 0x7f {
        out.push((v as u8 & 0x7f) | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
}

impl Pb {
    pub fn new() -> Self {
        Self::default()
    }

    fn key(&mut self, tag: u32, wire: u8) {
        varint(&mut self.0, u64::from(tag << 3 | u32::from(wire)));
    }

    pub fn uint(&mut self, tag: u32, v: u64) -> &mut Self {
        self.key(tag, 0);
        varint(&mut self.0, v);
        self
    }

    pub fn bool(&mut self, tag: u32, v: bool) -> &mut Self {
        self.uint(tag, u64::from(v))
    }

    pub fn bytes(&mut self, tag: u32, v: &[u8]) -> &mut Self {
        self.key(tag, 2);
        varint(&mut self.0, v.len() as u64);
        self.0.extend_from_slice(v);
        self
    }

    pub fn str(&mut self, tag: u32, v: &str) -> &mut Self {
        self.bytes(tag, v.as_bytes())
    }

    pub fn fixed64(&mut self, tag: u32, v: u64) -> &mut Self {
        self.key(tag, 1);
        self.0.extend_from_slice(&v.to_le_bytes());
        self
    }

    pub fn float(&mut self, tag: u32, v: f32) -> &mut Self {
        self.key(tag, 5);
        self.0.extend_from_slice(&v.to_le_bytes());
        self
    }

    pub fn opt_str(&mut self, tag: u32, v: Option<&str>) -> &mut Self {
        if let Some(v) = v {
            self.str(tag, v);
        }
        self
    }

    pub fn opt_uint(&mut self, tag: u32, v: Option<u64>) -> &mut Self {
        if let Some(v) = v {
            self.uint(tag, v);
        }
        self
    }

    pub fn opt_bool(&mut self, tag: u32, v: Option<bool>) -> &mut Self {
        if let Some(v) = v {
            self.bool(tag, v);
        }
        self
    }

    pub fn build(&mut self) -> Vec<u8> {
        std::mem::take(&mut self.0)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Value<'a> {
    Varint(u64),
    Fixed64(u64),
    Bytes(&'a [u8]),
    Fixed32(&'a [u8]),
}

#[derive(Debug, Clone, Default)]
pub struct Fields<'a>(pub Vec<(u32, Value<'a>)>);

fn read_varint(buf: &[u8], i: &mut usize) -> Result<u64, ProtoError> {
    let mut v = 0u64;
    for shift in (0..64).step_by(7) {
        let b = *buf.get(*i).ok_or(ProtoError)?;
        *i += 1;
        v |= u64::from(b & 0x7f) << shift;
        if b & 0x80 == 0 {
            return Ok(v);
        }
    }
    Err(ProtoError)
}

fn take<'a>(buf: &'a [u8], i: &mut usize, n: usize) -> Result<&'a [u8], ProtoError> {
    let end = i
        .checked_add(n)
        .filter(|&e| e <= buf.len())
        .ok_or(ProtoError)?;
    let out = &buf[*i..end];
    *i = end;
    Ok(out)
}

pub fn decode(buf: &[u8]) -> Result<Fields<'_>, ProtoError> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < buf.len() {
        let key = read_varint(buf, &mut i)?;
        let tag = (key >> 3) as u32;
        let value = match key & 7 {
            0 => Value::Varint(read_varint(buf, &mut i)?),
            1 => Value::Fixed64(u64::from_le_bytes(
                take(buf, &mut i, 8)?.try_into().expect("8 bytes"),
            )),
            2 => {
                let n = read_varint(buf, &mut i)? as usize;
                Value::Bytes(take(buf, &mut i, n)?)
            }
            5 => Value::Fixed32(take(buf, &mut i, 4)?),
            _ => return Err(ProtoError),
        };
        out.push((tag, value));
    }
    Ok(Fields(out))
}

impl<'a> Fields<'a> {
    pub fn get(&self, tag: u32) -> Option<Value<'a>> {
        self.0.iter().find(|(t, _)| *t == tag).map(|(_, v)| *v)
    }

    pub fn uint(&self, tag: u32) -> Option<u64> {
        match self.get(tag)? {
            Value::Varint(v) | Value::Fixed64(v) => Some(v),
            _ => None,
        }
    }

    pub fn bool(&self, tag: u32) -> Option<bool> {
        self.uint(tag).map(|v| v != 0)
    }

    pub fn bytes(&self, tag: u32) -> Option<&'a [u8]> {
        match self.get(tag)? {
            Value::Bytes(b) => Some(b),
            _ => None,
        }
    }

    pub fn str(&self, tag: u32) -> Option<String> {
        self.bytes(tag)
            .map(|b| String::from_utf8_lossy(b).into_owned())
    }

    pub fn all_bytes(&self, tag: u32) -> impl Iterator<Item = &'a [u8]> + '_ {
        self.0.iter().filter_map(move |(t, v)| match v {
            Value::Bytes(b) if *t == tag => Some(*b),
            _ => None,
        })
    }

    pub fn all_uint(&self, tag: u32) -> impl Iterator<Item = u64> + '_ {
        self.0.iter().filter_map(move |(t, v)| match v {
            Value::Varint(n) if *t == tag => Some(*n),
            _ => None,
        })
    }
}
