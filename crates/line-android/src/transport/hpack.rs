use std::collections::VecDeque;
use std::io;

use super::huffman;

pub const STATIC: [(&str, &str); 61] = [
    (":authority", ""),
    (":method", "GET"),
    (":method", "POST"),
    (":path", "/"),
    (":path", "/index.html"),
    (":scheme", "http"),
    (":scheme", "https"),
    (":status", "200"),
    (":status", "204"),
    (":status", "206"),
    (":status", "304"),
    (":status", "400"),
    (":status", "404"),
    (":status", "500"),
    ("accept-charset", ""),
    ("accept-encoding", "gzip, deflate"),
    ("accept-language", ""),
    ("accept-ranges", ""),
    ("accept", ""),
    ("access-control-allow-origin", ""),
    ("age", ""),
    ("allow", ""),
    ("authorization", ""),
    ("cache-control", ""),
    ("content-disposition", ""),
    ("content-encoding", ""),
    ("content-language", ""),
    ("content-length", ""),
    ("content-location", ""),
    ("content-range", ""),
    ("content-type", ""),
    ("cookie", ""),
    ("date", ""),
    ("etag", ""),
    ("expect", ""),
    ("expires", ""),
    ("from", ""),
    ("host", ""),
    ("if-match", ""),
    ("if-modified-since", ""),
    ("if-none-match", ""),
    ("if-range", ""),
    ("if-unmodified-since", ""),
    ("last-modified", ""),
    ("link", ""),
    ("location", ""),
    ("max-forwards", ""),
    ("proxy-authenticate", ""),
    ("proxy-authorization", ""),
    ("range", ""),
    ("referer", ""),
    ("refresh", ""),
    ("retry-after", ""),
    ("server", ""),
    ("set-cookie", ""),
    ("strict-transport-security", ""),
    ("transfer-encoding", ""),
    ("user-agent", ""),
    ("vary", ""),
    ("via", ""),
    ("www-authenticate", ""),
];

pub type Header = (Vec<u8>, Vec<u8>);

const ENTRY_OVERHEAD: usize = 32;
const MAX_HEADER_TABLE_SIZE: usize = 16384;

fn entry_size(name: &[u8], value: &[u8]) -> usize {
    name.len() + value.len() + ENTRY_OVERHEAD
}

fn first_static_index(name: &[u8]) -> Option<usize> {
    STATIC.iter().position(|(n, _)| n.as_bytes() == name)
}

#[derive(Default)]
struct Table {
    entries: VecDeque<Header>,
    size: usize,
}

impl Table {
    fn evict_to(&mut self, max: usize) {
        while self.size > max {
            let Some((n, v)) = self.entries.pop_back() else {
                break;
            };
            self.size -= entry_size(&n, &v);
        }
    }

    fn add(&mut self, name: Vec<u8>, value: Vec<u8>, max: usize) {
        let size = entry_size(&name, &value);
        if size > max {
            self.entries.clear();
            self.size = 0;
            return;
        }
        self.entries.push_front((name, value));
        self.size += size;
        self.evict_to(max);
    }
}

fn write_int(out: &mut Vec<u8>, mut i: usize, prefix_max: usize, flags: u8) {
    if i < prefix_max {
        out.push(i as u8 | flags);
        return;
    }
    out.push(flags | prefix_max as u8);
    i -= prefix_max;
    while i >= 128 {
        out.push(128 | (i & 127) as u8);
        i >>= 7;
    }
    out.push(i as u8);
}

fn write_str(out: &mut Vec<u8>, s: &[u8]) {
    let n = huffman::encoded_len(s);
    if n >= s.len() {
        write_int(out, s.len(), 127, 0);
        out.extend_from_slice(s);
    } else {
        write_int(out, n, 127, 128);
        huffman::encode(s, out);
    }
}

pub struct Encoder {
    table: Table,
    max_size: usize,
    pending: bool,
    smallest: Option<usize>,
}

impl Default for Encoder {
    fn default() -> Self {
        Self {
            table: Table::default(),
            max_size: 4096,
            pending: false,
            smallest: None,
        }
    }
}

impl Encoder {
    pub fn header_table_size(&self) -> usize {
        self.max_size
    }

    pub fn set_header_table_size(&mut self, value: usize) {
        let v = value.min(MAX_HEADER_TABLE_SIZE);
        if v == self.max_size {
            return;
        }
        if v < self.max_size {
            self.smallest = Some(self.smallest.map_or(v, |s| s.min(v)));
        }
        self.pending = true;
        self.max_size = v;
        self.table.evict_to(v);
    }

    pub fn encode<N: AsRef<[u8]>, V: AsRef<[u8]>>(&mut self, headers: &[(N, V)]) -> Vec<u8> {
        let mut out = Vec::new();
        if self.pending {
            if let Some(smallest) = self.smallest.filter(|&s| s < self.max_size) {
                write_int(&mut out, smallest, 31, 32);
            }
            self.pending = false;
            self.smallest = None;
            write_int(&mut out, self.max_size, 31, 32);
        }
        for (name, value) in headers {
            let name = name.as_ref().to_ascii_lowercase();
            let value = value.as_ref();
            self.encode_one(&mut out, name, value);
        }
        out
    }

    fn encode_one(&mut self, out: &mut Vec<u8>, name: Vec<u8>, value: &[u8]) {
        let mut exact = None;
        let mut name_idx = None;
        if let Some(first) = first_static_index(&name) {
            let idx = first + 1;
            name_idx = Some(idx);
            if (2..8).contains(&idx) {
                if STATIC[first].1.as_bytes() == value {
                    exact = Some(idx);
                } else if STATIC[idx].1.as_bytes() == value {
                    exact = Some(first + 2);
                }
            }
        }
        if exact.is_none() {
            for (pos, (n, v)) in self.table.entries.iter().enumerate() {
                if *n == name {
                    if v == value {
                        exact = Some(STATIC.len() + pos + 1);
                        break;
                    }
                    name_idx.get_or_insert(STATIC.len() + pos + 1);
                }
            }
        }
        match (exact, name_idx) {
            (Some(idx), _) => write_int(out, idx, 127, 128),
            (None, None) => {
                out.push(64);
                write_str(out, &name);
                write_str(out, value);
                self.table.add(name, value.to_vec(), self.max_size);
            }
            (None, Some(idx)) if name.starts_with(b":") && name != b":authority" => {
                write_int(out, idx, 15, 0);
                write_str(out, value);
            }
            (None, Some(idx)) => {
                write_int(out, idx, 63, 64);
                write_str(out, value);
                self.table.add(name, value.to_vec(), self.max_size);
            }
        }
    }
}

pub struct Decoder {
    table: Table,
    max_size: usize,
    max_allowed: usize,
}

impl Default for Decoder {
    fn default() -> Self {
        Self {
            table: Table::default(),
            max_size: 4096,
            max_allowed: 4096,
        }
    }
}

fn invalid(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg.to_string())
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl Reader<'_> {
    fn byte(&mut self) -> io::Result<u8> {
        let b = *self
            .data
            .get(self.pos)
            .ok_or_else(|| invalid("truncated header block"))?;
        self.pos += 1;
        Ok(b)
    }

    fn int(&mut self, first: u8, prefix_bits: u32) -> io::Result<usize> {
        let max = (1usize << prefix_bits) - 1;
        let mut value = (first as usize) & max;
        if value < max {
            return Ok(value);
        }
        let mut shift = 0;
        loop {
            let b = self.byte()?;
            value = value
                .checked_add(
                    ((b & 127) as usize)
                        .checked_shl(shift)
                        .ok_or_else(|| invalid("integer overflow"))?,
                )
                .ok_or_else(|| invalid("integer overflow"))?;
            shift += 7;
            if b & 128 == 0 {
                return Ok(value);
            }
            if shift > 28 {
                return Err(invalid("integer overflow"));
            }
        }
    }

    fn string(&mut self) -> io::Result<Vec<u8>> {
        let first = self.byte()?;
        let len = self.int(first, 7)?;
        let end = self
            .pos
            .checked_add(len)
            .filter(|&e| e <= self.data.len())
            .ok_or_else(|| invalid("truncated string"))?;
        let raw = &self.data[self.pos..end];
        self.pos = end;
        if first & 128 != 0 {
            huffman::decode(raw).ok_or_else(|| invalid("invalid huffman string"))
        } else {
            Ok(raw.to_vec())
        }
    }
}

impl Decoder {
    fn entry(&self, index: usize) -> io::Result<Header> {
        match index {
            0 => Err(invalid("index 0")),
            i if i <= STATIC.len() => {
                let (n, v) = STATIC[i - 1];
                Ok((n.as_bytes().to_vec(), v.as_bytes().to_vec()))
            }
            i => self
                .table
                .entries
                .get(i - STATIC.len() - 1)
                .cloned()
                .ok_or_else(|| invalid("invalid table index")),
        }
    }

    pub fn decode(&mut self, block: &[u8]) -> io::Result<Vec<Header>> {
        let mut r = Reader {
            data: block,
            pos: 0,
        };
        let mut headers = Vec::new();
        while r.pos < block.len() {
            let first = r.byte()?;
            if first & 0x80 != 0 {
                headers.push(self.entry(r.int(first, 7)?)?);
                continue;
            }
            if first & 0xe0 == 0x20 {
                let size = r.int(first, 5)?;
                if size > self.max_allowed {
                    return Err(invalid("table size update too large"));
                }
                self.max_size = size;
                self.table.evict_to(size);
                continue;
            }
            let (prefix, indexing) = if first & 0x40 != 0 {
                (6, true)
            } else {
                (4, false)
            };
            let idx = r.int(first, prefix)?;
            let name = if idx == 0 {
                r.string()?
            } else {
                self.entry(idx)?.0
            };
            let value = r.string()?;
            if indexing {
                self.table.add(name.clone(), value.clone(), self.max_size);
            }
            headers.push((name, value));
        }
        Ok(headers)
    }
}
