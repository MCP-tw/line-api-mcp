pub mod binary;
pub mod compact;

use std::collections::BTreeMap;
use thiserror::Error;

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

    pub fn to_tbinary(self) -> u8 {
        match self {
            Self::Stop => 0,
            Self::BoolTrue | Self::BoolFalse => 2,
            Self::Byte => 3,
            Self::Double => 4,
            Self::I16 => 6,
            Self::I32 => 8,
            Self::I64 => 10,
            Self::Binary => 11,
            Self::Struct => 12,
            Self::Map => 13,
            Self::Set => 14,
            Self::List => 15,
        }
    }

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

    pub fn binary_type(&self) -> u8 {
        match self {
            Self::Bool(_) => 2,
            Self::Byte(_) => 3,
            Self::Double(_) => 4,
            Self::I16(_) => 6,
            Self::I32(_) => 8,
            Self::I64(_) => 10,
            Self::Binary(_) | Self::String(_) => 11,
            Self::Struct(_) => 12,
            Self::Map(..) => 13,
            Self::Set(..) => 14,
            Self::List(..) => 15,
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
    #[error("Bad version: {0:#x}")]
    BadBinaryVersion(u32),
    #[error("ThriftException(code={code}): {message}")]
    Exception { message: String, code: i64 },
    #[error("invalid UTF-8: {0}")]
    InvalidUtf8(#[from] std::string::FromUtf8Error),
}

pub type Fields = Vec<(i16, ThriftValue)>;

fn exception(fields: &Fields) -> ThriftError {
    let get = |id: i16| {
        fields
            .iter()
            .rev()
            .find(|(fid, _)| *fid == id)
            .map(|(_, v)| v)
    };
    let message = match get(1) {
        Some(ThriftValue::String(s)) => s.clone(),
        Some(ThriftValue::Binary(b)) => String::from_utf8_lossy(b).into_owned(),
        _ => String::new(),
    };
    let code = match get(2) {
        Some(ThriftValue::I32(c)) => i64::from(*c),
        Some(ThriftValue::I64(c)) => *c,
        _ => 0,
    };
    ThriftError::Exception { message, code }
}
