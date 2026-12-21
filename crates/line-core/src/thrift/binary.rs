use super::{CompactType, Fields, MessageType, ThriftError, ThriftValue};

const VERSION_1: u32 = 0x8001_0000;
const VERSION_MASK: u32 = 0xFFFF_0000;

pub fn write_request(method: &str, args: &[(i16, ThriftValue)], seqid: i32) -> Vec<u8> {
    let mut buf = Vec::new();
    buf.extend_from_slice(&(VERSION_1 | MessageType::Call as u32).to_be_bytes());
    buf.extend_from_slice(&(method.len() as i32).to_be_bytes());
    buf.extend_from_slice(method.as_bytes());
    buf.extend_from_slice(&seqid.to_be_bytes());
    write_fields(&mut buf, args);
    buf.push(0);
    buf
}

pub fn write_fields(buf: &mut Vec<u8>, fields: &[(i16, ThriftValue)]) {
    for (fid, value) in fields {
        buf.push(value.binary_type());
        buf.extend_from_slice(&fid.to_be_bytes());
        write_value(buf, value);
    }
}

fn write_value(buf: &mut Vec<u8>, value: &ThriftValue) {
    match value {
        ThriftValue::Bool(b) => buf.push(u8::from(*b)),
        ThriftValue::Byte(v) => buf.push(*v as u8),
        ThriftValue::Double(v) => buf.extend_from_slice(&v.to_be_bytes()),
        ThriftValue::I16(v) => buf.extend_from_slice(&v.to_be_bytes()),
        ThriftValue::I32(v) => buf.extend_from_slice(&v.to_be_bytes()),
        ThriftValue::I64(v) => buf.extend_from_slice(&v.to_be_bytes()),
        ThriftValue::String(s) => write_bytes(buf, s.as_bytes()),
        ThriftValue::Binary(b) => write_bytes(buf, b),
        ThriftValue::Struct(fields) => {
            write_fields(buf, fields);
            buf.push(0);
        }
        ThriftValue::Map(kt, vt, entries) => {
            buf.push(kt.to_tbinary());
            buf.push(vt.to_tbinary());
            buf.extend_from_slice(&(entries.len() as i32).to_be_bytes());
            for (k, v) in entries {
                write_value(buf, k);
                write_value(buf, v);
            }
        }
        ThriftValue::List(et, items) => {
            buf.push(et.to_tbinary());
            buf.extend_from_slice(&(items.len() as i32).to_be_bytes());
            for item in items {
                write_value(buf, item);
            }
        }
        ThriftValue::Set(..) => {}
    }
}

fn write_bytes(buf: &mut Vec<u8>, data: &[u8]) {
    buf.extend_from_slice(&(data.len() as i32).to_be_bytes());
    buf.extend_from_slice(data);
}

pub fn read_response(data: &[u8]) -> Result<Fields, ThriftError> {
    let mut r = Reader { data, pos: 0 };
    let sz = r.i32()? as u32;
    let version = sz & VERSION_MASK;
    if sz & 0x8000_0000 == 0 || version != VERSION_1 {
        return Err(ThriftError::BadBinaryVersion(version));
    }
    let msg_type = sz & 0xFF;
    let name_len = r.i32()?;
    r.take(name_len.max(0) as usize)?;
    r.take(4)?;
    let fields = r.read_struct()?;
    if msg_type == MessageType::Exception as u32 {
        return Err(super::exception(&fields));
    }
    Ok(fields)
}

pub fn read_struct(data: &[u8]) -> Result<Fields, ThriftError> {
    Reader { data, pos: 0 }.read_struct()
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], ThriftError> {
        let end = self.pos.checked_add(n).ok_or(ThriftError::UnexpectedEof)?;
        let slice = self
            .data
            .get(self.pos..end)
            .ok_or(ThriftError::UnexpectedEof)?;
        self.pos = end;
        Ok(slice)
    }

    fn array<const N: usize>(&mut self) -> Result<[u8; N], ThriftError> {
        Ok(self.take(N)?.try_into().expect("length checked"))
    }

    fn i8(&mut self) -> Result<i8, ThriftError> {
        Ok(i8::from_be_bytes(self.array()?))
    }

    fn i32(&mut self) -> Result<i32, ThriftError> {
        Ok(i32::from_be_bytes(self.array()?))
    }

    fn read_struct(&mut self) -> Result<Fields, ThriftError> {
        let mut fields = Vec::new();
        loop {
            let ftype = self.i8()? as u8;
            if ftype == 0 {
                return Ok(fields);
            }
            let fid = i16::from_be_bytes(self.array()?);
            fields.push((fid, self.read_value(ftype)?));
        }
    }

    fn read_value(&mut self, ftype: u8) -> Result<ThriftValue, ThriftError> {
        Ok(match ftype {
            2 => ThriftValue::Bool(self.i8()? != 0),
            3 => ThriftValue::Byte(self.i8()?),
            4 => ThriftValue::Double(f64::from_be_bytes(self.array()?)),
            6 => ThriftValue::I16(i16::from_be_bytes(self.array()?)),
            8 => ThriftValue::I32(self.i32()?),
            10 => ThriftValue::I64(i64::from_be_bytes(self.array()?)),
            11 => {
                let size = self.i32()?.max(0) as usize;
                let bytes = self.take(size)?.to_vec();
                match String::from_utf8(bytes) {
                    Ok(s) => ThriftValue::String(s),
                    Err(e) => ThriftValue::Binary(e.into_bytes()),
                }
            }
            12 => ThriftValue::Struct(self.read_struct()?),
            13 => {
                let kt = self.i8()? as u8;
                let vt = self.i8()? as u8;
                let size = self.i32()?.max(0) as usize;
                let mut entries = Vec::with_capacity(size.min(1024));
                for _ in 0..size {
                    let k = self.read_value(kt)?;
                    let v = self.read_value(vt)?;
                    entries.push((k, v));
                }
                ThriftValue::Map(
                    CompactType::from_tbinary(kt)?,
                    CompactType::from_tbinary(vt)?,
                    entries,
                )
            }
            14 | 15 => {
                let et = self.i8()? as u8;
                let size = self.i32()?.max(0) as usize;
                let mut items = Vec::with_capacity(size.min(1024));
                for _ in 0..size {
                    items.push(self.read_value(et)?);
                }
                let et = CompactType::from_tbinary(et)?;
                if ftype == 14 {
                    ThriftValue::Set(et, items)
                } else {
                    ThriftValue::List(et, items)
                }
            }
            other => return Err(ThriftError::InvalidType(other)),
        })
    }
}
