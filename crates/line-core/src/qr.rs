use thiserror::Error;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EcLevel {
    L,
    M,
}

#[derive(Debug, Error, PartialEq, Eq)]
#[error("data too long for a QR code")]
pub struct DataOverflow;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QrCode {
    size: usize,
    modules: Vec<bool>,
}

impl QrCode {
    pub fn encode(data: &[u8], ec: EcLevel) -> Result<Self, DataOverflow> {
        let segments = segments(data);
        let version = best_fit(&segments, ec, 1)?;
        let codewords = codewords(&segments, version, ec);
        let mask = (0..8)
            .min_by_key(|&m| lost_point(&place(version, ec, &codewords, m, true)))
            .unwrap_or(0);
        let grid = place(version, ec, &codewords, mask, false);
        Ok(Self {
            size: grid.len(),
            modules: grid.into_iter().flatten().collect(),
        })
    }

    pub fn size(&self) -> usize {
        self.size
    }

    pub fn dark(&self, row: usize, col: usize) -> bool {
        self.modules[row * self.size + col]
    }

    pub fn rows(&self) -> impl Iterator<Item = &[bool]> {
        self.modules.chunks(self.size)
    }
}

pub fn render_text(data: &str, theme: &str) -> Result<String, DataOverflow> {
    const BORDER: i64 = 2;
    let qr = QrCode::encode(data.as_bytes(), EcLevel::L)?;
    let invert = theme != "light";
    let mut codes = ['\u{a0}', '▀', '▄', '█'];
    if invert {
        codes.reverse();
    }
    let n = qr.size as i64;
    let module = |x: i64, y: i64| -> usize {
        if invert && x.max(y) >= n + BORDER {
            1
        } else if x.min(y) < 0 || x.max(y) >= n {
            0
        } else {
            qr.dark(x as usize, y as usize) as usize
        }
    };
    let lines: Vec<String> = (-BORDER..n + BORDER)
        .step_by(2)
        .map(|r| {
            (-BORDER..n + BORDER)
                .map(|c| codes[module(r, c) + (module(r + 1, c) << 1)])
                .collect()
        })
        .collect();
    Ok(lines.join("\n"))
}

const NUMBER: u32 = 1;
const ALPHA_NUM: u32 = 2;
const BYTE: u32 = 4;
const ALPHABET: &[u8] = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";
const MIN_CHUNK: usize = 20;

struct Segment<'a> {
    mode: u32,
    data: &'a [u8],
}

fn segments(data: &[u8]) -> Vec<Segment<'_>> {
    let anchored = data.len() <= MIN_CHUNK;
    let is_alpha = |b: &u8| ALPHABET.contains(b);
    let mut out = Vec::new();
    for (num, chunk) in split(data, |b| b.is_ascii_digit(), anchored) {
        if num {
            out.push(Segment {
                mode: NUMBER,
                data: chunk,
            });
            continue;
        }
        for (alpha, sub) in split(chunk, is_alpha, anchored) {
            let mode = if alpha { ALPHA_NUM } else { BYTE };
            out.push(Segment { mode, data: sub });
        }
    }
    out
}

fn split(data: &[u8], hit: impl Fn(&u8) -> bool, anchored: bool) -> Vec<(bool, &[u8])> {
    if data.is_empty() {
        return Vec::new();
    }
    if anchored {
        return vec![(data.iter().all(&hit), data)];
    }
    let mut out = Vec::new();
    let (mut start, mut i) = (0, 0);
    while i < data.len() {
        if !hit(&data[i]) {
            i += 1;
            continue;
        }
        let run = data[i..].iter().take_while(|b| hit(b)).count();
        if run >= MIN_CHUNK {
            if i > start {
                out.push((false, &data[start..i]));
            }
            out.push((true, &data[i..i + run]));
            start = i + run;
        }
        i += run;
    }
    if start < data.len() {
        out.push((false, &data[start..]));
    }
    out
}

fn size_class(version: usize) -> usize {
    match version {
        ..=9 => 0,
        10..=26 => 1,
        _ => 2,
    }
}

fn length_bits(mode: u32, version: usize) -> usize {
    let class = size_class(version);
    match mode {
        NUMBER => [10, 12, 14][class],
        ALPHA_NUM => [9, 11, 13][class],
        _ => [8, 16, 16][class],
    }
}

#[derive(Default)]
struct Bits {
    bytes: Vec<u8>,
    len: usize,
}

impl Bits {
    fn put(&mut self, num: u32, length: usize) {
        for i in (0..length).rev() {
            self.bit((num >> i) & 1 == 1);
        }
    }

    fn bit(&mut self, on: bool) {
        if self.len.is_multiple_of(8) {
            self.bytes.push(0);
        }
        if on {
            self.bytes[self.len / 8] |= 0x80 >> (self.len % 8);
        }
        self.len += 1;
    }
}

fn write_segments(segments: &[Segment], version: usize) -> Bits {
    let mut bits = Bits::default();
    for s in segments {
        bits.put(s.mode, 4);
        bits.put(s.data.len() as u32, length_bits(s.mode, version));
        match s.mode {
            NUMBER => {
                for chunk in s.data.chunks(3) {
                    let n = chunk.iter().fold(0, |n, d| n * 10 + u32::from(d - b'0'));
                    bits.put(n, [0, 4, 7, 10][chunk.len()]);
                }
            }
            ALPHA_NUM => {
                let index = |b: &u8| ALPHABET.iter().position(|a| a == b).unwrap_or(0) as u32;
                for pair in s.data.chunks(2) {
                    match pair {
                        [a, b] => bits.put(index(a) * 45 + index(b), 11),
                        [a] => bits.put(index(a), 6),
                        _ => {}
                    }
                }
            }
            _ => s.data.iter().for_each(|&b| bits.put(u32::from(b), 8)),
        }
    }
    bits
}

#[rustfmt::skip]
const BLOCKS_L: [[u16; 6]; 40] = [
    [1,26,19,0,0,0],[1,44,34,0,0,0],[1,70,55,0,0,0],[1,100,80,0,0,0],[1,134,108,0,0,0],[2,86,68,0,0,0],
    [2,98,78,0,0,0],[2,121,97,0,0,0],[2,146,116,0,0,0],[2,86,68,2,87,69],[4,101,81,0,0,0],
    [2,116,92,2,117,93],[4,133,107,0,0,0],[3,145,115,1,146,116],[5,109,87,1,110,88],[5,122,98,1,123,99],
    [1,135,107,5,136,108],[5,150,120,1,151,121],[3,141,113,4,142,114],[3,135,107,5,136,108],
    [4,144,116,4,145,117],[2,139,111,7,140,112],[4,151,121,5,152,122],[6,147,117,4,148,118],
    [8,132,106,4,133,107],[10,142,114,2,143,115],[8,152,122,4,153,123],[3,147,117,10,148,118],
    [7,146,116,7,147,117],[5,145,115,10,146,116],[13,145,115,3,146,116],[17,145,115,0,0,0],
    [17,145,115,1,146,116],[13,145,115,6,146,116],[12,151,121,7,152,122],[6,151,121,14,152,122],
    [17,152,122,4,153,123],[4,152,122,18,153,123],[20,147,117,4,148,118],[19,148,118,6,149,119],
];

#[rustfmt::skip]
const BLOCKS_M: [[u16; 6]; 40] = [
    [1,26,16,0,0,0],[1,44,28,0,0,0],[1,70,44,0,0,0],[2,50,32,0,0,0],[2,67,43,0,0,0],[4,43,27,0,0,0],
    [4,49,31,0,0,0],[2,60,38,2,61,39],[3,58,36,2,59,37],[4,69,43,1,70,44],[1,80,50,4,81,51],
    [6,58,36,2,59,37],[8,59,37,1,60,38],[4,64,40,5,65,41],[5,65,41,5,66,42],[7,73,45,3,74,46],
    [10,74,46,1,75,47],[9,69,43,4,70,44],[3,70,44,11,71,45],[3,67,41,13,68,42],[17,68,42,0,0,0],
    [17,74,46,0,0,0],[4,75,47,14,76,48],[6,73,45,14,74,46],[8,75,47,13,76,48],[19,74,46,4,75,47],
    [22,73,45,3,74,46],[3,73,45,23,74,46],[21,73,45,7,74,46],[19,75,47,10,76,48],[2,74,46,29,75,47],
    [10,74,46,23,75,47],[14,74,46,21,75,47],[14,74,46,23,75,47],[12,75,47,26,76,48],[6,75,47,34,76,48],
    [29,74,46,14,75,47],[13,74,46,32,75,47],[40,75,47,7,76,48],[18,75,47,31,76,48],
];

fn blocks(version: usize, ec: EcLevel) -> Vec<(usize, usize)> {
    let row = match ec {
        EcLevel::L => BLOCKS_L[version - 1],
        EcLevel::M => BLOCKS_M[version - 1],
    };
    row.chunks(3)
        .flat_map(|g| std::iter::repeat_n((g[1] as usize, g[2] as usize), g[0] as usize))
        .collect()
}

fn bit_limit(version: usize, ec: EcLevel) -> usize {
    blocks(version, ec).iter().map(|(_, data)| data * 8).sum()
}

fn best_fit(segments: &[Segment], ec: EcLevel, start: usize) -> Result<usize, DataOverflow> {
    let needed = write_segments(segments, start).len;
    let version = (start..=40)
        .find(|&v| bit_limit(v, ec) >= needed)
        .ok_or(DataOverflow)?;
    if size_class(version) != size_class(start) {
        return best_fit(segments, ec, version);
    }
    Ok(version)
}

fn codewords(segments: &[Segment], version: usize, ec: EcLevel) -> Vec<u8> {
    let mut bits = write_segments(segments, version);
    let limit = bit_limit(version, ec);
    for _ in 0..(limit - bits.len).min(4) {
        bits.bit(false);
    }
    while !bits.len.is_multiple_of(8) {
        bits.bit(false);
    }
    for i in 0..(limit - bits.len) / 8 {
        bits.put(if i % 2 == 0 { 0xEC } else { 0x11 }, 8);
    }
    let gf = Gf::new();
    let mut data_blocks = Vec::new();
    let mut ec_blocks = Vec::new();
    let mut offset = 0;
    for (total, count) in blocks(version, ec) {
        let data = bits.bytes[offset..offset + count].to_vec();
        offset += count;
        ec_blocks.push(gf.remainder(&data, total - count));
        data_blocks.push(data);
    }
    let mut out = interleave(&data_blocks);
    out.extend(interleave(&ec_blocks));
    out
}

fn interleave(blocks: &[Vec<u8>]) -> Vec<u8> {
    let longest = blocks.iter().map(Vec::len).max().unwrap_or(0);
    (0..longest)
        .flat_map(|i| blocks.iter().filter_map(move |b| b.get(i).copied()))
        .collect()
}

struct Gf {
    exp: [u8; 512],
    log: [usize; 256],
}

impl Gf {
    fn new() -> Self {
        let mut exp = [0u8; 512];
        let mut log = [0usize; 256];
        let mut x = 1u16;
        for (i, e) in exp.iter_mut().enumerate().take(255) {
            *e = x as u8;
            log[x as usize] = i;
            x <<= 1;
            if x & 0x100 != 0 {
                x ^= 0x11d;
            }
        }
        for i in 255..512 {
            exp[i] = exp[i - 255];
        }
        Self { exp, log }
    }

    fn mul(&self, a: u8, b: u8) -> u8 {
        if a == 0 || b == 0 {
            0
        } else {
            self.exp[self.log[a as usize] + self.log[b as usize]]
        }
    }

    fn remainder(&self, data: &[u8], degree: usize) -> Vec<u8> {
        let mut generator = vec![1u8];
        for i in 0..degree {
            let mut next = vec![0u8; generator.len() + 1];
            for (j, &g) in generator.iter().enumerate() {
                next[j] ^= g;
                next[j + 1] ^= self.mul(g, self.exp[i]);
            }
            generator = next;
        }
        let mut rem = vec![0u8; degree];
        for &d in data {
            let factor = d ^ rem[0];
            rem.rotate_left(1);
            rem[degree - 1] = 0;
            for (r, &g) in rem.iter_mut().zip(&generator[1..]) {
                *r ^= self.mul(g, factor);
            }
        }
        rem
    }
}

#[rustfmt::skip]
const ALIGNMENT: [&[usize]; 40] = [
    &[], &[6,18], &[6,22], &[6,26], &[6,30], &[6,34], &[6,22,38], &[6,24,42], &[6,26,46], &[6,28,50],
    &[6,30,54], &[6,32,58], &[6,34,62], &[6,26,46,66], &[6,26,48,70], &[6,26,50,74], &[6,30,54,78],
    &[6,30,56,82], &[6,30,58,86], &[6,34,62,90], &[6,28,50,72,94], &[6,26,50,74,98], &[6,30,54,78,102],
    &[6,28,54,80,106], &[6,32,58,84,110], &[6,30,58,86,114], &[6,34,62,90,118], &[6,26,50,74,98,122],
    &[6,30,54,78,102,126], &[6,26,52,78,104,130], &[6,30,56,82,108,134], &[6,34,60,86,112,138],
    &[6,30,58,86,114,142], &[6,34,62,90,118,146], &[6,30,54,78,102,126,150], &[6,24,50,76,102,128,154],
    &[6,28,54,80,106,132,158], &[6,32,58,84,110,136,162], &[6,26,54,82,110,138,166],
    &[6,30,58,86,114,142,170],
];

fn bch(data: u32, generator: u32, shift: u32) -> u32 {
    let digits = |v: u32| 32 - v.leading_zeros();
    let mut d = data << shift;
    while digits(d) >= digits(generator) {
        d ^= generator << (digits(d) - digits(generator));
    }
    (data << shift) | d
}

fn masked(mask: usize, i: usize, j: usize) -> bool {
    match mask {
        0 => (i + j).is_multiple_of(2),
        1 => i.is_multiple_of(2),
        2 => j.is_multiple_of(3),
        3 => (i + j).is_multiple_of(3),
        4 => (i / 2 + j / 3).is_multiple_of(2),
        5 => (i * j) % 2 + (i * j) % 3 == 0,
        6 => ((i * j) % 2 + (i * j) % 3).is_multiple_of(2),
        _ => ((i * j) % 3 + (i + j) % 2).is_multiple_of(2),
    }
}

fn place(version: usize, ec: EcLevel, data: &[u8], mask: usize, test: bool) -> Vec<Vec<bool>> {
    let n = version * 4 + 17;
    let mut m: Vec<Vec<Option<bool>>> = vec![vec![None; n]; n];

    for (row, col) in [(0, 0), (n - 7, 0), (0, n - 7)] {
        for r in -1i64..8 {
            for c in -1i64..8 {
                let (rr, cc) = (row as i64 + r, col as i64 + c);
                if rr < 0 || cc < 0 || rr >= n as i64 || cc >= n as i64 {
                    continue;
                }
                let on = ((0..=6).contains(&r) && (c == 0 || c == 6))
                    || ((0..=6).contains(&c) && (r == 0 || r == 6))
                    || ((2..=4).contains(&r) && (2..=4).contains(&c));
                m[rr as usize][cc as usize] = Some(on);
            }
        }
    }

    let pos = ALIGNMENT[version - 1];
    for &row in pos {
        for &col in pos {
            if m[row][col].is_some() {
                continue;
            }
            for r in -2i64..=2 {
                for c in -2i64..=2 {
                    let on = r.abs() == 2 || c.abs() == 2 || (r == 0 && c == 0);
                    m[(row as i64 + r) as usize][(col as i64 + c) as usize] = Some(on);
                }
            }
        }
    }

    for (i, row) in m.iter_mut().enumerate().take(n - 8).skip(8) {
        row[6].get_or_insert(i.is_multiple_of(2));
    }
    for (i, cell) in m[6].iter_mut().enumerate().take(n - 8).skip(8) {
        cell.get_or_insert(i.is_multiple_of(2));
    }

    let ec_bits = match ec {
        EcLevel::L => 1,
        EcLevel::M => 0,
    };
    let info = bch((ec_bits << 3) | mask as u32, 0b101_0011_0111, 10) ^ 0b101_0100_0001_0010;
    for i in 0..15 {
        let on = !test && (info >> i) & 1 == 1;
        let row = match i {
            0..=5 => i,
            6..=7 => i + 1,
            _ => n - 15 + i,
        };
        m[row][8] = Some(on);
        let col = match i {
            0..=7 => n - i - 1,
            8 => 15 - i,
            _ => 15 - i - 1,
        };
        m[8][col] = Some(on);
    }
    m[n - 8][8] = Some(!test);

    if version >= 7 {
        let bits = bch(version as u32, 0b1_1111_0010_0101, 12);
        for i in 0..18 {
            let on = !test && (bits >> i) & 1 == 1;
            m[i / 3][i % 3 + n - 11] = Some(on);
            m[i % 3 + n - 11][i / 3] = Some(on);
        }
    }

    let (mut row, mut up) = (n - 1, true);
    let (mut byte, mut bit) = (0usize, 7i32);
    let mut col = n - 1;
    loop {
        let x = if col <= 6 { col - 1 } else { col };
        loop {
            for c in [x, x - 1] {
                if m[row][c].is_none() {
                    let dark = data.get(byte).is_some_and(|b| (b >> bit) & 1 == 1);
                    m[row][c] = Some(dark != masked(mask, row, c));
                    bit -= 1;
                    if bit < 0 {
                        byte += 1;
                        bit = 7;
                    }
                }
            }
            match (up, row) {
                (true, 0) => break,
                (false, r) if r == n - 1 => break,
                (true, _) => row -= 1,
                (false, _) => row += 1,
            }
        }
        up = !up;
        if col < 3 {
            break;
        }
        col -= 2;
    }

    m.into_iter()
        .map(|r| r.into_iter().map(|v| v.unwrap_or(false)).collect())
        .collect()
}

fn lost_point(m: &[Vec<bool>]) -> usize {
    let n = m.len();
    let at = |r: usize, c: usize, vertical: bool| if vertical { m[c][r] } else { m[r][c] };
    let mut lost = 0;

    for vertical in [false, true] {
        for r in 0..n {
            let mut run = 0;
            let mut prev = at(r, 0, vertical);
            for c in 0..n {
                if at(r, c, vertical) == prev {
                    run += 1;
                } else {
                    if run >= 5 {
                        lost += run - 2;
                    }
                    run = 1;
                    prev = at(r, c, vertical);
                }
            }
            if run >= 5 {
                lost += run - 2;
            }
        }
    }

    for r in 0..n - 1 {
        let mut c = 0;
        while c < n - 1 {
            let top_right = m[r][c + 1];
            if top_right != m[r + 1][c + 1] {
                c += 1;
            } else if top_right == m[r][c] && top_right == m[r + 1][c] {
                lost += 3;
            }
            c += 1;
        }
    }

    for vertical in [false, true] {
        for r in 0..n {
            let px = |c: usize| at(r, c, vertical);
            let mut c = 0;
            while c + 10 < n {
                let core = !px(c + 1) && px(c + 4) && !px(c + 5) && px(c + 6) && !px(c + 9);
                let left =
                    px(c) && px(c + 2) && px(c + 3) && !px(c + 7) && !px(c + 8) && !px(c + 10);
                let right =
                    !px(c) && !px(c + 2) && !px(c + 3) && px(c + 7) && px(c + 8) && px(c + 10);
                if core && (left || right) {
                    lost += 40;
                }
                if px(c + 10) {
                    c += 1;
                }
                c += 1;
            }
        }
    }

    let dark = m.iter().flatten().filter(|&&d| d).count();
    let percent = dark as f64 / (n * n) as f64;
    lost + ((percent * 100.0 - 50.0).abs() / 5.0) as usize * 10
}
