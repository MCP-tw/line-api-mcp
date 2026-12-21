const ORIENTATION: u16 = 0x0112;
const DATE_TIME: u16 = 0x0132;
const EXIF_IFD: u16 = 0x8769;
const GPS_IFD: u16 = 0x8825;
const EXIF_PRIVATE: [u16; 5] = [0x9003, 0x9004, 0x9290, 0x9291, 0x9292];
const PNG_MAGIC: &[u8] = b"\x89PNG\r\n\x1a\n";

struct Tiff<'a> {
    buf: &'a mut [u8],
    little: bool,
}

impl Tiff<'_> {
    fn u16(&self, o: usize) -> u16 {
        let b = [self.buf[o], self.buf[o + 1]];
        if self.little {
            u16::from_le_bytes(b)
        } else {
            u16::from_be_bytes(b)
        }
    }

    fn u32(&self, o: usize) -> usize {
        let b = [
            self.buf[o],
            self.buf[o + 1],
            self.buf[o + 2],
            self.buf[o + 3],
        ];
        (if self.little {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        }) as usize
    }

    fn put_u16(&mut self, o: usize, v: u16) {
        let b = if self.little {
            v.to_le_bytes()
        } else {
            v.to_be_bytes()
        };
        self.buf[o..o + 2].copy_from_slice(&b);
    }

    fn entries(&self, ifd: usize) -> Vec<(usize, u16)> {
        if ifd == 0 || ifd + 2 > self.buf.len() {
            return Vec::new();
        }
        let n = self.u16(ifd) as usize;
        if ifd + 2 + n * 12 + 4 > self.buf.len() {
            return Vec::new();
        }
        (0..n)
            .map(|i| ifd + 2 + i * 12)
            .map(|off| (off, self.u16(off)))
            .collect()
    }

    fn strip(&mut self, ifd: usize, remove: impl Fn(u16) -> bool) -> usize {
        let entries = self.entries(ifd);
        let n = entries.len();
        if n == 0 {
            return 0;
        }
        let mut keep = Vec::with_capacity(n * 12);
        for &(off, tag) in &entries {
            if remove(tag) {
                let size = type_size(self.u16(off + 2)) * self.u32(off + 4);
                if size > 4 {
                    let vo = self.u32(off + 8);
                    if vo + size <= self.buf.len() {
                        self.buf[vo..vo + size].fill(0);
                    }
                }
            } else {
                keep.extend_from_slice(&self.buf[off..off + 12]);
            }
        }
        let kept = keep.len() / 12;
        if kept == n {
            return n;
        }
        let end = ifd + 6 + n * 12;
        let next: [u8; 4] = self.buf[end - 4..end].try_into().expect("4 bytes");
        self.buf[ifd..end].fill(0);
        self.put_u16(ifd, kept as u16);
        self.buf[ifd + 2..ifd + 2 + keep.len()].copy_from_slice(&keep);
        self.buf[ifd + 2 + keep.len()..ifd + 6 + keep.len()].copy_from_slice(&next);
        kept
    }
}

fn type_size(t: u16) -> usize {
    match t {
        3 | 8 => 2,
        4 | 9 | 11 => 4,
        5 | 10 | 12 => 8,
        _ => 1,
    }
}

fn header(buf: &[u8]) -> Option<bool> {
    match buf.get(..2)? {
        b"II" if buf.len() >= 8 => Some(true),
        b"MM" if buf.len() >= 8 => Some(false),
        _ => None,
    }
}

pub fn orientation(tiff: &[u8]) -> Option<u16> {
    let little = header(tiff)?;
    let mut copy = tiff.to_vec();
    let t = Tiff {
        buf: &mut copy,
        little,
    };
    let ifd0 = t.u32(4);
    let (off, _) = t
        .entries(ifd0)
        .into_iter()
        .find(|&(_, tag)| tag == ORIENTATION)?;
    match t.u16(off + 2) {
        3 => Some(t.u16(off + 8)),
        4 => u16::try_from(t.u32(off + 8)).ok(),
        _ => None,
    }
}

fn strip_tiff(buf: &mut [u8]) {
    let Some(little) = header(buf) else { return };
    let mut t = Tiff { buf, little };
    let ifd0 = t.u32(4);
    let pointer = |t: &Tiff<'_>, tag: u16| {
        t.entries(ifd0)
            .into_iter()
            .find(|&(_, g)| g == tag)
            .map(|(o, _)| t.u32(o + 8))
    };
    let exif = pointer(&t, EXIF_IFD);
    let gps = pointer(&t, GPS_IFD);
    if let Some(p) = exif {
        t.strip(p, |tag| EXIF_PRIVATE.contains(&tag));
    }
    let gps_left = gps.map_or(0, |p| t.strip(p, |tag| tag < 0x20));
    let drop_gps = gps.is_some() && gps_left == 0;
    if let Some(g) = gps.filter(|_| drop_gps) {
        if g > 0 && g + 6 <= t.buf.len() {
            t.buf[g..g + 6].fill(0);
        }
    }
    let n0 = t.entries(ifd0).len();
    let ifd1 = if n0 > 0 { t.u32(ifd0 + 2 + n0 * 12) } else { 0 };
    t.strip(ifd0, |tag| tag == DATE_TIME || (drop_gps && tag == GPS_IFD));
    if ifd1 != 0 {
        t.strip(ifd1, |tag| tag == DATE_TIME);
    }
}

pub fn strip_private(data: &[u8]) -> Vec<u8> {
    let mut buf = data.to_vec();
    if buf.starts_with(&[0xFF, 0xD8]) {
        let mut i = 2;
        while i + 4 <= buf.len() && buf[i] == 0xFF {
            let marker = buf[i + 1];
            if marker == 0xD9 || marker == 0xDA {
                break;
            }
            let seg = u16::from_be_bytes([buf[i + 2], buf[i + 3]]) as usize;
            if marker == 0xE1 && buf.get(i + 4..i + 10) == Some(b"Exif\0\0") {
                let end = (i + 2 + seg).min(buf.len());
                if i + 10 <= end {
                    strip_tiff(&mut buf[i + 10..end]);
                }
            }
            i += 2 + seg;
        }
    } else if buf.starts_with(PNG_MAGIC) {
        let mut i = 8;
        while i + 12 <= buf.len() {
            let length = u32::from_be_bytes(buf[i..i + 4].try_into().expect("4 bytes")) as usize;
            let kind: [u8; 4] = buf[i + 4..i + 8].try_into().expect("4 bytes");
            if &kind == b"eXIf" && i + 12 + length <= buf.len() {
                strip_tiff(&mut buf[i + 8..i + 8 + length]);
                let crc = crc32fast::hash(&buf[i + 4..i + 8 + length]);
                buf[i + 8 + length..i + 12 + length].copy_from_slice(&crc.to_be_bytes());
            }
            if &kind == b"IEND" {
                break;
            }
            i += 12 + length;
        }
    }
    buf
}
