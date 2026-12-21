use super::{CompactType, Fields, MessageType, ThriftError, ThriftValue};

pub const PROTOCOL_ID: u8 = 0x82;
pub const VERSION: u8 = 1;
const VERSION_MASK: u8 = 0x1F;
const TYPE_MASK: u8 = 0xE0;
const TYPE_SHIFT: u8 = 5;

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
            CompactType::Struct => Ok(ThriftValue::Struct(self.read_struct()?)),
            CompactType::Stop => Err(ThriftError::InvalidType(0)),
        }
    }

    pub fn read_struct(&mut self) -> Result<Fields, ThriftError> {
        self.read_struct_begin();
        let mut fields = Vec::new();
        loop {
            let (ft, fid) = self.read_field_begin()?;
            if ft == CompactType::Stop {
                break;
            }
            fields.push((fid, self.read_value(ft)?));
        }
        self.read_struct_end();
        Ok(fields)
    }
}

pub fn write_request(method: &str, args: &[(i16, ThriftValue)], seqid: i32) -> Vec<u8> {
    let mut w = CompactWriter::new();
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

pub fn read_response(data: &[u8]) -> Result<Fields, ThriftError> {
    let mut r = CompactReader::new(data);
    let (_, msg_type, _) = r.read_message_begin()?;
    let fields = r.read_struct()?;
    if msg_type == MessageType::Exception {
        return Err(super::exception(&fields));
    }
    Ok(fields)
}

