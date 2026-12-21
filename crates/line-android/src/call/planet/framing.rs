pub const HEADER_LEN: usize = 6;
pub const BOOTSTRAP_PREFIX_LEN: usize = 51;
pub const BOOTSTRAP_SEC_HEADER_LEN: usize = 5;
pub const BOOTSTRAP_CIPHER_OFFSET: usize =
    HEADER_LEN + BOOTSTRAP_PREFIX_LEN + BOOTSTRAP_SEC_HEADER_LEN;
pub const TAG_LEN: usize = 16;
const TAIL_CONTROL_BASE: u16 = 0x18;
const TAIL_RAW_BASE: u16 = 0x48;
const BOOTSTRAP_TAIL: u16 = 0x0602;

pub fn make_chunk_hdr(logical: u16) -> u16 {
    let w8 = u32::from(logical);
    let w = ((w8 << 7) & 0x800) | (w8 << 12) | (w8 >> 5);
    (w.swap_bytes() >> 16) as u16
}

pub fn parse_chunk_hdr(wire: u16) -> u16 {
    let w8 = u32::from(wire).swap_bytes();
    let w9 = ((w8 >> 23) & 0x10) | (w8 >> 28);
    (w9 | ((w8 >> 16) << 5)) as u16
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FixedHdr {
    pub kind: u8,
    pub flag_a: bool,
    pub length: u16,
    pub flag_b: bool,
    pub sequence: u16,
}

pub fn make_fixed_hdr(h: FixedHdr) -> [u8; 4] {
    let word = (u32::from(h.kind & 3) << 28)
        | if h.flag_a { 0x0800_0000 } else { 0 }
        | (u32::from(h.length & 0x7ff) << 16)
        | if h.flag_b { 0x8000 } else { 0 }
        | u32::from(h.sequence & 0x7fff);
    word.to_be_bytes()
}

pub fn parse_fixed_hdr(wire: [u8; 4]) -> FixedHdr {
    let word = u32::from_be_bytes(wire);
    FixedHdr {
        kind: (word >> 28 & 3) as u8,
        flag_a: word & 0x0800_0000 != 0,
        length: (word >> 16 & 0x7ff) as u16,
        flag_b: word & 0x8000 != 0,
        sequence: (word & 0x7fff) as u16,
    }
}

pub fn build_frame_header(chunk_logical: u16, fixed: FixedHdr) -> [u8; 6] {
    let chunk = make_chunk_hdr(chunk_logical).to_le_bytes();
    let f = make_fixed_hdr(fixed);
    [chunk[0], chunk[1], f[0], f[1], f[2], f[3]]
}

pub fn parse_frame_header(wire: &[u8]) -> Option<(u16, FixedHdr)> {
    let w: [u8; 6] = wire.get(..HEADER_LEN)?.try_into().ok()?;
    Some((
        parse_chunk_hdr(u16::from_le_bytes([w[0], w[1]])),
        parse_fixed_hdr([w[2], w[3], w[4], w[5]]),
    ))
}

pub fn observed_header(total_len: usize, sequence: u16, bootstrap: bool, tail: u16) -> [u8; 6] {
    let kind = if bootstrap { 0x1d } else { 0x0d };
    let chunk = make_chunk_hdr(((total_len - 4) << 5 | kind) as u16).to_le_bytes();
    let [s0, s1] = sequence.to_be_bytes();
    let [t0, t1] = tail.to_be_bytes();
    [chunk[0], chunk[1], s0, s1, t0, t1]
}

pub fn bootstrap_tail() -> u16 {
    BOOTSTRAP_TAIL
}

pub fn regular_tail(plaintext_len: usize, raw: bool) -> u16 {
    let base = if raw {
        TAIL_RAW_BASE
    } else {
        TAIL_CONTROL_BASE
    };
    (base | (plaintext_len >> 8 & 7) as u16) << 8 | (plaintext_len & 0xff) as u16
}

pub fn bootstrap_sec_header(plaintext_len: usize) -> [u8; 5] {
    [
        0,
        0,
        0,
        0x28 | (plaintext_len >> 8 & 7) as u8,
        plaintext_len as u8,
    ]
}

pub fn sequence(wire: &[u8]) -> u16 {
    u16::from_be_bytes([wire[2], wire[3]])
}

pub fn looks_bootstrap(wire: &[u8]) -> bool {
    wire.len() >= BOOTSTRAP_CIPHER_OFFSET + TAG_LEN && wire[4] == 0x06 && wire[5] == 0x02
}
