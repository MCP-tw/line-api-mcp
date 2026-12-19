//! Pure-Rust Apache Thrift TCompact protocol encoder/decoder tailored to LINE's wire format.
//!
//! Mirrors `src/common/thrift/types.py` and `src/common/thrift/protocol.py`.

use std::collections::BTreeMap;
use thiserror::Error;

pub const PROTOCOL_ID: u8 = 0x82;
pub const VERSION: u8 = 1;
pub const VERSION_MASK: u8 = 0x1F;
pub const TYPE_MASK: u8 = 0xE0;
pub const TYPE_SHIFT: u8 = 5;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum MessageType {
    Call = 1,
    Reply = 2,
    Exception = 3,
    Oneway = 4,
}

impl MessageType {
    pub fn from_u8(v: u8) -> Result<Self, ThriftError> {
        match v {
            1 => Ok(Self::Call),
            2 => Ok(Self::Reply),
            3 => Ok(Self::Exception),
            4 => Ok(Self::Oneway),
            _ => Err(ThriftError::InvalidMessageType(v)),
        }
    }
}

/// Compact wire type IDs (same numbering as `src/common/thrift/types.py`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum CompactType {
    Stop = 0,
    BoolTrue = 1,
    BoolFalse = 2,
    Byte = 3,
    I16 = 4,
    I32 = 5,
    I64 = 6,
    Double = 7,
    Binary = 8,
    List = 9,
    Set = 10,
    Map = 11,
    Struct = 12,
}

impl CompactType {
    pub fn from_u8(v: u8) -> Result<Self, ThriftError> {
        match v {
            0 => Ok(Self::Stop),
            1 => Ok(Self::BoolTrue),
            2 => Ok(Self::BoolFalse),
            3 => Ok(Self::Byte),
            4 => Ok(Self::I16),
            5 => Ok(Self::I32),
            6 => Ok(Self::I64),
            7 => Ok(Self::Double),
            8 => Ok(Self::Binary),
            9 => Ok(Self::List),
            10 => Ok(Self::Set),
            11 => Ok(Self::Map),
            12 => Ok(Self::Struct),
            _ => Err(ThriftError::InvalidType(v)),
        }
    }

    /// Maps standard TBinary type IDs (used in `TCompactProtocol.write_request` args) to compact.
    pub fn from_tbinary(v: u8) -> Result<Self, ThriftError> {
        match v {
            0 => Ok(Self::Stop),
            2 => Ok(Self::BoolTrue),
            3 => Ok(Self::Byte),
            4 => Ok(Self::Double),
            6 => Ok(Self::I16),
            8 => Ok(Self::I32),
            10 => Ok(Self::I64),
            11 => Ok(Self::Binary),
            12 => Ok(Self::Struct),
            13 => Ok(Self::Map),
            14 => Ok(Self::Set),
            15 => Ok(Self::List),
            _ => Err(ThriftError::InvalidType(v)),
        }
    }
}

/// Dynamic Thrift value used by `write_request` and generic response parsing.
#[derive(Debug, Clone, PartialEq)]
pub enum ThriftValue {
    Bool(bool),
    Byte(i8),
    I16(i16),
    I32(i32),
    I64(i64),
    Double(f64),
    Binary(Vec<u8>),
    String(String),
    List(CompactType, Vec<ThriftValue>),
    Set(CompactType, Vec<ThriftValue>),
    Map(CompactType, CompactType, Vec<(ThriftValue, ThriftValue)>),
    Struct(Vec<(i16, ThriftValue)>),
}

impl ThriftValue {
    pub fn compact_type(&self) -> CompactType {
        match self {
            Self::Bool(true) => CompactType::BoolTrue,
            Self::Bool(false) => CompactType::BoolFalse,
            Self::Byte(_) => CompactType::Byte,
            Self::I16(_) => CompactType::I16,
            Self::I32(_) => CompactType::I32,
            Self::I64(_) => CompactType::I64,
            Self::Double(_) => CompactType::Double,
            Self::Binary(_) | Self::String(_) => CompactType::Binary,
            Self::List(_, _) => CompactType::List,
            Self::Set(_, _) => CompactType::Set,
            Self::Map(_, _, _) => CompactType::Map,
            Self::Struct(_) => CompactType::Struct,
        }
    }

    pub fn into_map_by_id(self) -> Option<BTreeMap<i16, ThriftValue>> {
        match self {
            Self::Struct(fields) => Some(fields.into_iter().collect()),
            _ => None,
        }
    }
}

#[derive(Debug, Error)]
pub enum ThriftError {
    #[error("unexpected end of data")]
    UnexpectedEof,
    #[error("bad protocol id: {0:#x}")]
    BadProtocolId(u8),
    #[error("bad protocol version: {0}")]
    BadVersion(u8),
    #[error("invalid message type: {0}")]
    InvalidMessageType(u8),
    #[error("invalid compact type: {0}")]
    InvalidType(u8),
    #[error("varint overflow")]
    VarintOverflow,
    #[error("invalid UTF-8: {0}")]
    InvalidUtf8(#[from] std::string::FromUtf8Error),
}

pub struct CompactWriter {
    buf: Vec<u8>,
    field_stack: Vec<i16>,
    last_field_id: i16,
}

impl Default for CompactWriter {
    fn default() -> Self {
        Self::new()
    }
}

impl CompactWriter {
    pub fn new() -> Self {
        Self {
            buf: Vec::new(),
            field_stack: Vec::new(),
            last_field_id: 0,
        }
    }

    pub fn into_bytes(self) -> Vec<u8> {
        self.buf
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.buf
    }

    pub fn write_ubyte(&mut self, val: u8) {
        self.buf.push(val);
    }

    pub fn write_byte(&mut self, val: i8) {
        self.buf.push(val as u8);
    }

    pub fn write_varint(&mut self, mut val: u64) {
        loop {
            if (val & !0x7F) == 0 {
                self.buf.push(val as u8);
                break;
            }
            self.buf.push(((val & 0x7F) | 0x80) as u8);
            val >>= 7;
        }
    }

    pub fn write_zigzag(&mut self, val: i64) {
        let encoded = ((val << 1) ^ (val >> 63)) as u64;
        self.write_varint(encoded);
    }

    pub fn write_message_begin(&mut self, name: &str, msg_type: MessageType, seqid: i32) {
        self.write_ubyte(PROTOCOL_ID);
        self.write_ubyte((VERSION & VERSION_MASK) | (((msg_type as u8) << TYPE_SHIFT) & TYPE_MASK));
        self.write_varint(seqid as u32 as u64);
        self.write_binary(name.as_bytes());
    }

    pub fn write_message_end(&mut self) {}

    pub fn write_struct_begin(&mut self) {
        self.field_stack.push(self.last_field_id);
        self.last_field_id = 0;
    }

    pub fn write_struct_end(&mut self) {
        self.last_field_id = self.field_stack.pop().unwrap_or(0);
    }

    pub fn write_field_begin(&mut self, field_type: CompactType, field_id: i16) {
        let ct = field_type as u8;
        let delta = field_id - self.last_field_id;
        if delta > 0 && delta <= 15 {
            self.write_ubyte(((delta as u8) << 4) | ct);
        } else {
            self.write_ubyte(ct);
            self.write_zigzag(field_id as i64);
        }
        self.last_field_id = field_id;
    }

    pub fn write_bool_field(&mut self, field_id: i16, val: bool) {
        let ft = if val {
            CompactType::BoolTrue
        } else {
            CompactType::BoolFalse
        };
        self.write_field_begin(ft, field_id);
    }

    pub fn write_field_stop(&mut self) {
        self.write_ubyte(0);
    }

    pub fn write_bool(&mut self, val: bool) {
        self.write_ubyte(if val { 1 } else { 0 });
    }

    pub fn write_i16(&mut self, val: i16) {
        self.write_zigzag(val as i64);
    }

    pub fn write_i32(&mut self, val: i32) {
        self.write_zigzag(val as i64);
    }

    pub fn write_i64(&mut self, val: i64) {
        self.write_zigzag(val);
    }

    pub fn write_double(&mut self, val: f64) {
        self.buf.extend_from_slice(&val.to_le_bytes());
    }

    pub fn write_binary(&mut self, val: &[u8]) {
        self.write_varint(val.len() as u64);
        self.buf.extend_from_slice(val);
    }

    pub fn write_string(&mut self, val: &str) {
        self.write_binary(val.as_bytes());
    }

    pub fn write_list_begin(&mut self, elem_type: CompactType, size: usize) {
        let ct = elem_type as u8;
        if size <= 14 {
            self.write_ubyte(((size as u8) << 4) | ct);
        } else {
            self.write_ubyte(0xF0 | ct);
            self.write_varint(size as u64);
        }
    }

    pub fn write_set_begin(&mut self, elem_type: CompactType, size: usize) {
        self.write_list_begin(elem_type, size);
    }

    pub fn write_map_begin(&mut self, key_type: CompactType, val_type: CompactType, size: usize) {
        if size == 0 {
            self.write_ubyte(0);
        } else {
            self.write_varint(size as u64);
            self.write_ubyte(((key_type as u8) << 4) | (val_type as u8));
        }
    }

    pub fn write_value(&mut self, val: &ThriftValue) {
        match val {
            ThriftValue::Bool(b) => self.write_bool(*b),
            ThriftValue::Byte(b) => self.write_byte(*b),
            ThriftValue::I16(v) => self.write_i16(*v),
            ThriftValue::I32(v) => self.write_i32(*v),
            ThriftValue::I64(v) => self.write_i64(*v),
            ThriftValue::Double(v) => self.write_double(*v),
            ThriftValue::Binary(b) => self.write_binary(b),
            ThriftValue::String(s) => self.write_string(s),
            ThriftValue::List(et, items) => {
                self.write_list_begin(*et, items.len());
                for item in items {
                    self.write_value(item);
                }
            }
            ThriftValue::Set(et, items) => {
                self.write_set_begin(*et, items.len());
                for item in items {
                    self.write_value(item);
                }
            }
            ThriftValue::Map(kt, vt, entries) => {
                self.write_map_begin(*kt, *vt, entries.len());
                for (k, v) in entries {
                    self.write_value(k);
                    self.write_value(v);
                }
            }
            ThriftValue::Struct(fields) => {
                self.write_struct_begin();
                for (fid, fv) in fields {
                    if let ThriftValue::Bool(b) = fv {
                        self.write_bool_field(*fid, *b);
                    } else {
                        self.write_field_begin(fv.compact_type(), *fid);
                        self.write_value(fv);
                    }
                }
                self.write_field_stop();
                self.write_struct_end();
            }
        }
    }

    /// Mirrors `TCompactProtocol.write_request(method, args, seqid)`.
    pub fn write_request(method: &str, args: &[(i16, ThriftValue)], seqid: i32) -> Vec<u8> {
        let mut w = Self::new();
        w.write_message_begin(method, MessageType::Call, seqid);
        w.write_struct_begin();
        for (fid, fv) in args {
            if let ThriftValue::Bool(b) = fv {
                w.write_bool_field(*fid, *b);
            } else {
                w.write_field_begin(fv.compact_type(), *fid);
                w.write_value(fv);
            }
        }
        w.write_field_stop();
        w.write_struct_end();
        w.write_message_end();
        w.into_bytes()
    }
}

pub struct CompactReader<'a> {
    data: &'a [u8],
    pos: usize,
    field_stack: Vec<i16>,
    last_field_id: i16,
    pending_bool: Option<bool>,
}

impl<'a> CompactReader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self {
            data,
            pos: 0,
            field_stack: Vec::new(),
            last_field_id: 0,
            pending_bool: None,
        }
    }

    pub fn position(&self) -> usize {
        self.pos
    }

    pub fn read_ubyte(&mut self) -> Result<u8, ThriftError> {
        if self.pos >= self.data.len() {
            return Err(ThriftError::UnexpectedEof);
        }
        let b = self.data[self.pos];
        self.pos += 1;
        Ok(b)
    }

    pub fn read_byte(&mut self) -> Result<i8, ThriftError> {
        Ok(self.read_ubyte()? as i8)
    }

    pub fn take(&mut self, n: usize) -> Result<&'a [u8], ThriftError> {
        let end = self.pos.checked_add(n).ok_or(ThriftError::UnexpectedEof)?;
        if end > self.data.len() {
            return Err(ThriftError::UnexpectedEof);
        }
        let slice = &self.data[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    pub fn read_varint(&mut self) -> Result<u64, ThriftError> {
        let mut result: u64 = 0;
        let mut shift: u32 = 0;
        loop {
            let b = self.read_ubyte()?;
            result |= ((b & 0x7F) as u64) << shift;
            if (b & 0x80) == 0 {
                return Ok(result);
            }
            shift += 7;
            if shift > 63 {
                return Err(ThriftError::VarintOverflow);
            }
        }
    }

    pub fn read_zigzag(&mut self) -> Result<i64, ThriftError> {
        let n = self.read_varint()?;
        Ok(((n >> 1) as i64) ^ -((n & 1) as i64))
    }

    pub fn read_message_begin(&mut self) -> Result<(String, MessageType, i32), ThriftError> {
        let proto_id = self.read_ubyte()?;
        if proto_id != PROTOCOL_ID {
            return Err(ThriftError::BadProtocolId(proto_id));
        }
        let ver_type = self.read_ubyte()?;
        let version = ver_type & VERSION_MASK;
        if version != VERSION {
            return Err(ThriftError::BadVersion(version));
        }
        let msg_type = MessageType::from_u8((ver_type >> TYPE_SHIFT) & 0x07)?;
        let seqid = self.read_varint()? as i32;
        let name = self.read_string()?;
        Ok((name, msg_type, seqid))
    }

    pub fn read_struct_begin(&mut self) {
        self.field_stack.push(self.last_field_id);
        self.last_field_id = 0;
    }

    pub fn read_struct_end(&mut self) {
        self.last_field_id = self.field_stack.pop().unwrap_or(0);
    }

    pub fn read_field_begin(&mut self) -> Result<(CompactType, i16), ThriftError> {
        let byte = self.read_ubyte()?;
        if byte == 0 {
            return Ok((CompactType::Stop, 0));
        }
        let ct = byte & 0x0F;
        let delta = (byte >> 4) & 0x0F;
        let field_id = if delta != 0 {
            self.last_field_id + (delta as i16)
        } else {
            self.read_zigzag()? as i16
        };
        let field_type = CompactType::from_u8(ct)?;
        match field_type {
            CompactType::BoolTrue => self.pending_bool = Some(true),
            CompactType::BoolFalse => self.pending_bool = Some(false),
            _ => {}
        }
        self.last_field_id = field_id;
        Ok((field_type, field_id))
    }

    pub fn read_bool(&mut self) -> Result<bool, ThriftError> {
        if let Some(b) = self.pending_bool.take() {
            return Ok(b);
        }
        Ok(self.read_ubyte()? == 1)
    }

    pub fn read_i16(&mut self) -> Result<i16, ThriftError> {
        Ok(self.read_zigzag()? as i16)
    }

    pub fn read_i32(&mut self) -> Result<i32, ThriftError> {
        Ok(self.read_zigzag()? as i32)
    }

    pub fn read_i64(&mut self) -> Result<i64, ThriftError> {
        self.read_zigzag()
    }

    pub fn read_double(&mut self) -> Result<f64, ThriftError> {
        let bytes = self.take(8)?;
        let arr: [u8; 8] = bytes.try_into().unwrap();
        Ok(f64::from_le_bytes(arr))
    }

    pub fn read_binary(&mut self) -> Result<Vec<u8>, ThriftError> {
        let len = self.read_varint()? as usize;
        Ok(self.take(len)?.to_vec())
    }

    pub fn read_string(&mut self) -> Result<String, ThriftError> {
        let bytes = self.read_binary()?;
        Ok(String::from_utf8(bytes)?)
    }

    pub fn read_list_begin(&mut self) -> Result<(CompactType, usize), ThriftError> {
        let hdr = self.read_ubyte()?;
        let elem = CompactType::from_u8(hdr & 0x0F)?;
        let size = (hdr >> 4) & 0x0F;
        let len = if size == 15 {
            self.read_varint()? as usize
        } else {
            size as usize
        };
        Ok((elem, len))
    }

    pub fn read_map_begin(&mut self) -> Result<(CompactType, CompactType, usize), ThriftError> {
        let size = self.read_varint()? as usize;
        if size == 0 {
            return Ok((CompactType::Stop, CompactType::Stop, 0));
        }
        let kv = self.read_ubyte()?;
        let kt = CompactType::from_u8((kv >> 4) & 0x0F)?;
        let vt = CompactType::from_u8(kv & 0x0F)?;
        Ok((kt, vt, size))
    }

    pub fn read_value(&mut self, ct: CompactType) -> Result<ThriftValue, ThriftError> {
        match ct {
            CompactType::BoolTrue => {
                self.pending_bool = None;
                Ok(ThriftValue::Bool(true))
            }
            CompactType::BoolFalse => {
                self.pending_bool = None;
                Ok(ThriftValue::Bool(false))
            }
            CompactType::Byte => Ok(ThriftValue::Byte(self.read_byte()?)),
            CompactType::I16 => Ok(ThriftValue::I16(self.read_i16()?)),
            CompactType::I32 => Ok(ThriftValue::I32(self.read_i32()?)),
            CompactType::I64 => Ok(ThriftValue::I64(self.read_i64()?)),
            CompactType::Double => Ok(ThriftValue::Double(self.read_double()?)),
            CompactType::Binary => Ok(ThriftValue::Binary(self.read_binary()?)),
            CompactType::List => {
                let (et, len) = self.read_list_begin()?;
                let mut items = Vec::with_capacity(len);
                for _ in 0..len {
                    let v = match et {
                        CompactType::BoolTrue | CompactType::BoolFalse => {
                            ThriftValue::Bool(self.read_ubyte()? == 1)
                        }
                        _ => self.read_value(et)?,
                    };
                    items.push(v);
                }
                Ok(ThriftValue::List(et, items))
            }
            CompactType::Set => {
                let (et, len) = self.read_list_begin()?;
                let mut items = Vec::with_capacity(len);
                for _ in 0..len {
                    items.push(self.read_value(et)?);
                }
                Ok(ThriftValue::Set(et, items))
            }
            CompactType::Map => {
                let (kt, vt, len) = self.read_map_begin()?;
                let mut entries = Vec::with_capacity(len);
                for _ in 0..len {
                    let k = self.read_value(kt)?;
                    let v = self.read_value(vt)?;
                    entries.push((k, v));
                }
                Ok(ThriftValue::Map(kt, vt, entries))
            }
            CompactType::Struct => {
                self.read_struct_begin();
                let mut fields = Vec::new();
                loop {
                    let (ft, fid) = self.read_field_begin()?;
                    if ft == CompactType::Stop {
                        break;
                    }
                    let fv = self.read_value(ft)?;
                    fields.push((fid, fv));
                }
                self.read_struct_end();
                Ok(ThriftValue::Struct(fields))
            }
            CompactType::Stop => Err(ThriftError::InvalidType(0)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(serde::Deserialize)]
    struct ThriftFixture {
        complex_message_hex: String,
        write_request_sync_hex: String,
        large_list_hex: String,
    }

    #[test]
    fn matches_python_golden_fixtures() {
        let raw = include_str!("../../../fixtures/thrift_compact.json");
        let fx: ThriftFixture = serde_json::from_str(raw).unwrap();

        let mut w = CompactWriter::new();
        w.write_message_begin("getProfile", MessageType::Call, 1);
        w.write_struct_begin();
        w.write_field_begin(CompactType::I32, 1);
        w.write_i32(2);
        w.write_field_begin(CompactType::I64, 2);
        w.write_i64(-123456789012345);
        w.write_bool_field(3, true);
        w.write_bool_field(4, false);
        w.write_field_begin(CompactType::Binary, 5);
        w.write_string("你好 LINE");
        w.write_field_begin(CompactType::Binary, 25);
        w.write_binary(&[0x00, 0x01, 0xFE, 0xFF]);
        w.write_field_begin(CompactType::I16, 26);
        w.write_i16(-32000);
        w.write_field_begin(CompactType::Byte, 27);
        w.write_byte(-5);
        w.write_field_begin(CompactType::Double, 28);
        w.write_double(3.141592653589793);
        w.write_field_begin(CompactType::List, 29);
        w.write_list_begin(CompactType::I32, 3);
        for x in [0, -1, 150] {
            w.write_i32(x);
        }
        w.write_field_begin(CompactType::Map, 30);
        w.write_map_begin(CompactType::Binary, CompactType::I32, 2);
        w.write_string("a");
        w.write_i32(1);
        w.write_string("b");
        w.write_i32(-2);
        w.write_field_stop();
        w.write_struct_end();
        w.write_message_end();
        assert_eq!(hex::encode(w.as_bytes()), fx.complex_message_hex);

        // Roundtrip read back
        let mut r = CompactReader::new(w.as_bytes());
        let (name, mtype, seq) = r.read_message_begin().unwrap();
        assert_eq!(name, "getProfile");
        assert_eq!(mtype, MessageType::Call);
        assert_eq!(seq, 1);
        let ThriftValue::Struct(fields) = r.read_value(CompactType::Struct).unwrap() else {
            panic!("expected struct");
        };
        assert_eq!(fields.len(), 11);

        // write_request("sync", ...)
        let req = CompactWriter::write_request(
            "sync",
            &[(
                1,
                ThriftValue::Struct(vec![
                    (1, ThriftValue::I64(12345)),
                    (2, ThriftValue::I32(100)),
                    (3, ThriftValue::I64(0)),
                    (4, ThriftValue::I64(99)),
                    (
                        6,
                        ThriftValue::Map(
                            CompactType::I32,
                            CompactType::I64,
                            vec![(ThriftValue::I32(1), ThriftValue::I64(500))],
                        ),
                    ),
                ]),
            )],
            1,
        );
        assert_eq!(hex::encode(req), fx.write_request_sync_hex);

        // Large list (> 14)
        let mut w2 = CompactWriter::new();
        w2.write_list_begin(CompactType::I32, 16);
        for i in 0..16 {
            w2.write_i32(i);
        }
        assert_eq!(hex::encode(w2.as_bytes()), fx.large_list_hex);
    }
}
