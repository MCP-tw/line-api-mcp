use super::video::{AudioTrack, VideoInfo};

type Fourcc = [u8; 4];

fn u16_at(d: &[u8], o: usize) -> Option<u16> {
    Some(u16::from_be_bytes(d.get(o..o + 2)?.try_into().ok()?))
}

fn u32_at(d: &[u8], o: usize) -> Option<u32> {
    Some(u32::from_be_bytes(d.get(o..o + 4)?.try_into().ok()?))
}

fn u64_at(d: &[u8], o: usize) -> Option<u64> {
    Some(u64::from_be_bytes(d.get(o..o + 8)?.try_into().ok()?))
}

pub struct Boxes<'a> {
    data: &'a [u8],
    pos: usize,
    end: usize,
}

pub fn boxes(data: &[u8], start: usize, end: usize) -> Boxes<'_> {
    Boxes {
        data,
        pos: start,
        end: end.min(data.len()),
    }
}

impl Iterator for Boxes<'_> {
    type Item = (Fourcc, usize, usize);

    fn next(&mut self) -> Option<Self::Item> {
        let pos = self.pos;
        if pos + 8 > self.end {
            return None;
        }
        let mut size = u64::from(u32_at(self.data, pos)?);
        let kind: Fourcc = self.data[pos + 4..pos + 8].try_into().ok()?;
        let mut header = 8;
        if size == 1 {
            if pos + 16 > self.end {
                self.pos = self.end;
                return None;
            }
            size = u64_at(self.data, pos + 8)?;
            header = 16;
        } else if size == 0 {
            size = (self.end - pos) as u64;
        }
        if size < header || pos as u64 + size > self.end as u64 {
            self.pos = self.end;
            return None;
        }
        let end = pos + size as usize;
        self.pos = end;
        Some((kind, pos + header as usize, end))
    }
}

fn child(data: &[u8], start: usize, end: usize, kind: &Fourcc) -> Option<(usize, usize)> {
    boxes(data, start, end)
        .find(|(k, ..)| k == kind)
        .map(|(_, a, b)| (a, b))
}

fn path(data: &[u8], start: usize, end: usize, kinds: &[&Fourcc]) -> Option<(usize, usize)> {
    kinds
        .iter()
        .try_fold((start, end), |(a, b), k| child(data, a, b, k))
}

fn top_level(data: &[u8]) -> Vec<(Fourcc, usize, usize)> {
    boxes(data, 0, data.len()).collect()
}

fn last_top(top: &[(Fourcc, usize, usize)], kind: &Fourcc) -> Option<(usize, usize)> {
    top.iter()
        .rev()
        .find(|(k, ..)| k == kind)
        .map(|&(_, a, b)| (a, b))
}

fn header_duration(data: &[u8], a: usize, b: usize) -> Option<(u32, u64)> {
    if data.get(a) == Some(&1) && b - a >= 32 {
        let d = u64_at(data, a + 24)?;
        Some((u32_at(data, a + 20)?, if d == u64::MAX { 0 } else { d }))
    } else {
        let d = u32_at(data, a + 16)?;
        Some((
            u32_at(data, a + 12)?,
            if d == u32::MAX { 0 } else { u64::from(d) },
        ))
    }
}

pub fn audio_duration_ms(data: &[u8]) -> Option<u64> {
    let top = top_level(data);
    let (ms, me) = last_top(&top, b"moov")?;
    if last_top(&top, b"ftyp").is_none() || last_top(&top, b"moof").is_some() {
        return None;
    }
    let mut durations = Vec::new();
    let mut kinds = Vec::new();
    for (kind, a, b) in boxes(data, ms, me) {
        match &kind {
            b"mvex" => return None,
            b"mvhd" if b - a >= 20 => {
                let (ts, d) = header_duration(data, a, b)?;
                if d != 0 && ts != 0 && d < u64::MAX / 1_000_000 {
                    durations.push(u128::from(d) * 1_000_000 / u128::from(ts));
                }
            }
            b"trak" => {
                let mut handler = None;
                let mut track = None;
                for (_, a2, b2) in boxes(data, a, b).filter(|(k, ..)| k == b"mdia") {
                    for (k3, a3, b3) in boxes(data, a2, b2) {
                        if &k3 == b"hdlr" && b3 - a3 >= 12 {
                            handler = data.get(a3 + 8..a3 + 12);
                        }
                        if &k3 == b"mdhd" && b3 - a3 >= 20 {
                            let (ts, d) = header_duration(data, a3, b3)?;
                            if ts == 0 {
                                return None;
                            }
                            if d != 0 {
                                track = Some(u128::from(d) * 1_000_000 / u128::from(ts));
                            }
                        }
                    }
                }
                kinds.push(handler);
                durations.extend(track);
            }
            _ => {}
        }
    }
    if kinds.is_empty() || kinds.iter().any(|k| *k != Some(b"soun".as_slice())) {
        return None;
    }
    let us = durations.into_iter().max()?;
    Some(((us + 500) / 1000) as u64)
}

pub fn has_video(data: &[u8]) -> bool {
    let Some((ms, me)) = last_top(&top_level(data), b"moov") else {
        return false;
    };
    boxes(data, ms, me)
        .filter(|(k, ..)| k == b"trak")
        .flat_map(|(_, a, b)| boxes(data, a, b).filter(|(k, ..)| k == b"mdia"))
        .flat_map(|(_, a, b)| boxes(data, a, b).filter(|(k, ..)| k == b"hdlr"))
        .any(|(_, a, _)| data.get(a + 8..a + 12) == Some(b"vide".as_slice()))
}

const QT_KNOWN: [&Fourcc; 10] = [
    b"free", b"junk", b"mdat", b"moov", b"pnot", b"skip", b"wide", b"PICT", b"ftyp", b"uuid",
];

pub fn faststart(data: &[u8]) -> Option<Vec<u8>> {
    let n = data.len() as u64;
    let (mut pos, mut start) = (0u64, 0usize);
    let mut ftyp: &[u8] = &[];
    let mut atom: Option<Fourcc> = None;
    let mut atom_size = 0u64;
    while pos + 8 <= n {
        let p = pos as usize;
        atom_size = u64::from(u32_at(data, p)?);
        let kind: Fourcc = data[p + 4..p + 8].try_into().ok()?;
        atom = Some(kind);
        if &kind == b"ftyp" {
            if !(8..=0x7FFF_FFFF).contains(&atom_size) {
                return None;
            }
            if pos + atom_size > n {
                break;
            }
            ftyp = &data[p..p + atom_size as usize];
            pos += atom_size;
            start = pos as usize;
        } else {
            if atom_size == 1 {
                if pos + 16 > n {
                    break;
                }
                atom_size = u64_at(data, p + 8)?;
                if atom_size >= 1 << 63 {
                    return None;
                }
            }
            pos = pos.checked_add(atom_size)?;
        }
        if !QT_KNOWN.contains(&&kind) || atom_size < 8 {
            break;
        }
    }
    if atom != Some(*b"moov") || atom_size > 0x7FFF_FFFF || atom_size > n {
        return None;
    }
    let size = atom_size as usize;
    let last = data.len() - size;
    let mut moov = data[last..].to_vec();
    if moov.len() < 16 || &moov[12..16] == b"cmov" {
        return None;
    }
    let mut i = 0;
    while moov.len() - i >= 8 {
        let kind = &moov[i + 4..i + 8];
        let wide = kind == b"co64";
        if !wide && kind != b"stco" {
            i += 1;
            continue;
        }
        if u32_at(&moov, i)? as usize > moov.len() - i {
            return None;
        }
        i += 12;
        if moov.len() - i < 4 {
            return None;
        }
        let count = i32::from_be_bytes(moov[i..i + 4].try_into().ok()?);
        i += 4;
        let count = usize::try_from(count).ok()?;
        let width = if wide { 8 } else { 4 };
        if moov.len() - i < count.checked_mul(width)? {
            return None;
        }
        for _ in 0..count {
            if wide {
                let v = u64_at(&moov, i)?.wrapping_add(size as u64);
                moov[i..i + 8].copy_from_slice(&v.to_be_bytes());
            } else {
                let v = u32::try_from(u64::from(u32_at(&moov, i)?) + size as u64).ok()?;
                moov[i..i + 4].copy_from_slice(&v.to_be_bytes());
            }
            i += width;
        }
    }
    let mut out = Vec::with_capacity(data.len());
    out.extend_from_slice(ftyp);
    out.extend_from_slice(&moov);
    out.extend_from_slice(&data[start.min(last)..last]);
    Some(out)
}

struct Track<'a> {
    handler: Fourcc,
    timescale: u32,
    duration: u64,
    edits: Vec<(u64, i64)>,
    matrix: [f64; 4],
    entry: Option<(Fourcc, &'a [u8])>,
    samples: u64,
    data_size: u64,
    stts: Vec<(u32, u32)>,
    ctts: Vec<(u32, i32)>,
    stss: Option<Vec<u32>>,
    table: (usize, usize),
}

fn entries<T>(d: &[u8], a: usize, b: usize, width: usize, read: impl Fn(&[u8]) -> T) -> Vec<T> {
    let n = u32_at(d, a + 4).unwrap_or(0) as usize;
    let body = &d[(a + 8).min(b)..b];
    body.chunks_exact(width).take(n).map(read).collect()
}

fn track<'a>(d: &'a [u8], a: usize, b: usize) -> Option<Track<'a>> {
    let (ma, mb) = child(d, a, b, b"mdia")?;
    let (ha, _) = child(d, ma, mb, b"hdlr")?;
    let (da, db) = child(d, ma, mb, b"mdhd")?;
    let (timescale, duration) = header_duration(d, da, db)?;
    let mut t = Track {
        handler: d.get(ha + 8..ha + 12)?.try_into().ok()?,
        timescale,
        duration,
        edits: Vec::new(),
        matrix: [1.0, 0.0, 0.0, 1.0],
        entry: None,
        samples: 0,
        data_size: 0,
        stts: Vec::new(),
        ctts: Vec::new(),
        stss: None,
        table: (0, 0),
    };
    if let Some((ka, _)) = child(d, a, b, b"tkhd") {
        let m = ka + if d.get(ka) == Some(&1) { 52 } else { 40 };
        let at = |i: usize| u32_at(d, m + i * 4).map_or(0.0, |v| f64::from(v as i32));
        t.matrix = [at(0), at(1), at(3), at(4)];
    }
    if let Some((ea, eb)) = path(d, a, b, &[b"edts", b"elst"]) {
        let wide = d.get(ea) == Some(&1);
        t.edits = entries(d, ea, eb, if wide { 20 } else { 12 }, |e| {
            if wide {
                (
                    u64::from_be_bytes(e[..8].try_into().unwrap()),
                    i64::from_be_bytes(e[8..16].try_into().unwrap()),
                )
            } else {
                (
                    u64::from(u32::from_be_bytes(e[..4].try_into().unwrap())),
                    i64::from(i32::from_be_bytes(e[4..8].try_into().unwrap())),
                )
            }
        });
    }
    let (sa, sb) = path(d, ma, mb, &[b"minf", b"stbl"])?;
    t.table = (sa, sb);
    if let Some((xa, xb)) = child(d, sa, sb, b"stsd") {
        t.entry = boxes(d, xa + 8, xb)
            .next()
            .map(|(k, ea, eb)| (k, &d[ea..eb]));
    }
    if let Some((za, zb)) = child(d, sa, sb, b"stsz") {
        let fixed = u32_at(d, za + 4).unwrap_or(0);
        t.samples = u64::from(u32_at(d, za + 8).unwrap_or(0));
        t.data_size = if fixed != 0 {
            u64::from(fixed) * t.samples
        } else {
            d[(za + 12).min(zb)..zb]
                .as_chunks::<4>()
                .0
                .iter()
                .take(t.samples as usize)
                .map(|c| u64::from(u32::from_be_bytes(*c)))
                .sum()
        };
    }
    let pair = |e: &[u8]| {
        (
            u32::from_be_bytes(e[..4].try_into().unwrap()),
            u32::from_be_bytes(e[4..8].try_into().unwrap()),
        )
    };
    if let Some((ta, tb)) = child(d, sa, sb, b"stts") {
        t.stts = entries(d, ta, tb, 8, pair);
    }
    if let Some((ca, cb)) = child(d, sa, sb, b"ctts") {
        t.ctts = entries(d, ca, cb, 8, |e| {
            let (n, o) = pair(e);
            (n, o as i32)
        });
    }
    if let Some((ya, yb)) = child(d, sa, sb, b"stss") {
        t.stss = Some(entries(d, ya, yb, 4, |e| {
            u32::from_be_bytes(e.try_into().unwrap())
        }));
    }
    Some(t)
}

fn rescale(a: u64, b: u64, c: u64) -> u64 {
    if c == 0 {
        return 0;
    }
    ((u128::from(a) * u128::from(b) + u128::from(c) / 2) / u128::from(c)) as u64
}

impl Track<'_> {
    fn stream_duration(&self, movie_timescale: u32) -> u64 {
        let edited: u64 = self
            .edits
            .iter()
            .filter(|(_, media_time)| *media_time != -1)
            .map(|&(d, _)| rescale(d, u64::from(self.timescale), u64::from(movie_timescale)))
            .sum();
        if self.edits.iter().any(|(_, m)| *m != -1) {
            self.duration.min(edited)
        } else {
            self.duration
        }
    }

    fn rotation(&self) -> u32 {
        let [a, b, c, d] = self.matrix;
        let (s0, s1) = (a.hypot(c), b.hypot(d));
        if s0 == 0.0 || s1 == 0.0 {
            return 0;
        }
        let ccw = -(b / s1).atan2(a / s0).to_degrees();
        (-(ccw.trunc() as i64)).rem_euclid(360) as u32
    }

    fn visual_size(&self) -> (u32, u32) {
        match self.entry {
            Some((_, e)) if e.len() >= 28 => (
                u32::from(u16_at(e, 24).unwrap_or(0)),
                u32::from(u16_at(e, 26).unwrap_or(0)),
            ),
            _ => (0, 0),
        }
    }

    fn audio(&self, stream_duration: u64) -> AudioTrack {
        let Some((_, e)) = self.entry else {
            return AudioTrack::default();
        };
        let version = u16_at(e, 8).unwrap_or(0);
        let (mut rate, mut channels, children) = if version == 2 {
            let rate = u64_at(e, 32).map_or(0.0, f64::from_bits);
            (rate as u32, u32_at(e, 40).unwrap_or(0), 64)
        } else {
            let rate = u32_at(e, 24).unwrap_or(0) >> 16;
            (
                rate,
                u32::from(u16_at(e, 16).unwrap_or(0)),
                if version == 1 { 44 } else { 28 },
            )
        };
        let mut avg = 0;
        if let Some(esds) = find_esds(e, children) {
            let config = decoder_config(esds);
            if let Some((bitrate, asc)) = config {
                avg = bitrate;
                if let Some((r, c)) = asc.and_then(audio_specific_config) {
                    rate = r;
                    if c != 0 {
                        channels = c;
                    }
                }
            }
        }
        let bitrate = if avg > 0 {
            Some(u64::from(avg))
        } else if stream_duration > 0 {
            Some(rescale(
                self.data_size,
                u64::from(self.timescale) * 8,
                stream_duration,
            ))
        } else {
            None
        };
        AudioTrack {
            bitrate,
            sample_rate: (rate > 0).then_some(rate),
            channels: (channels > 0).then_some(channels),
        }
    }

    fn start(&self) -> Option<(u64, i64)> {
        self.edits.iter().copied().find(|(_, m)| *m >= 0)
    }

    fn times(&self) -> impl Iterator<Item = (i64, u32)> + '_ {
        let shift = self.start().map_or(0, |(_, m)| m);
        let mut ctts = self
            .ctts
            .iter()
            .flat_map(|&(n, o)| std::iter::repeat_n(o, n as usize));
        let mut dts = 0i64;
        self.stts
            .iter()
            .flat_map(|&(n, delta)| std::iter::repeat_n(delta, n as usize))
            .map(move |delta| {
                let pts = dts + i64::from(ctts.next().unwrap_or(0)) - shift;
                dts += i64::from(delta);
                (pts, delta)
            })
    }

    fn is_sync(&self, index: usize) -> bool {
        self.stss
            .as_ref()
            .is_none_or(|s| s.binary_search(&(index as u32 + 1)).is_ok())
    }

    fn sync_time_before(&self, seconds: f64) -> f64 {
        let ts = f64::from(self.timescale.max(1));
        let mut best: Option<i64> = None;
        for (index, (pts, _)) in self.times().enumerate() {
            if self.is_sync(index) && (best.is_none() || pts as f64 / ts <= seconds) {
                best = Some(pts);
            }
        }
        best.map_or(0.0, |p| p.max(0) as f64 / ts)
    }

    fn ranges(&self, d: &[u8]) -> Option<Vec<(usize, usize)>> {
        let (a, b) = self.table;
        let word = |e: &[u8]| u32::from_be_bytes(e[..4].try_into().unwrap());
        let (za, zb) = child(d, a, b, b"stsz")?;
        let fixed = u32_at(d, za + 4)?;
        let sizes = entries(d, za + 4, zb, 4, word);
        let size = |i: usize| match fixed {
            0 => sizes.get(i).copied(),
            _ => Some(fixed),
        };
        let offsets = match child(d, a, b, b"stco") {
            Some((oa, ob)) => entries(d, oa, ob, 4, |e| u64::from(word(e))),
            None => {
                let (oa, ob) = child(d, a, b, b"co64")?;
                entries(d, oa, ob, 8, |e| u64::from_be_bytes(e.try_into().unwrap()))
            }
        };
        let (ca, cb) = child(d, a, b, b"stsc")?;
        let runs = entries(d, ca, cb, 12, |e| (word(e), word(&e[4..])));
        let mut runs = runs.iter().peekable();
        let mut per_chunk = 0;
        let mut out = Vec::new();
        for (chunk, offset) in (1u32..).zip(offsets) {
            while let Some((_, n)) = runs.next_if(|(first, _)| *first <= chunk) {
                per_chunk = *n;
            }
            let mut at = usize::try_from(offset).ok()?;
            for _ in 0..per_chunk {
                if out.len() as u64 == self.samples {
                    return Some(out);
                }
                let end = at.checked_add(size(out.len())? as usize)?;
                d.get(at..end)?;
                out.push((at, end));
                at = end;
            }
        }
        Some(out)
    }
}

fn find_esds(entry: &[u8], children: usize) -> Option<&[u8]> {
    for (kind, a, b) in boxes(entry, children.min(entry.len()), entry.len()) {
        match &kind {
            b"esds" => return entry.get(a + 4..b),
            b"wave" => {
                if let Some((wa, wb)) = child(entry, a, b, b"esds") {
                    return entry.get(wa + 4..wb);
                }
            }
            _ => {}
        }
    }
    None
}

fn descriptor(d: &[u8], pos: usize) -> Option<(u8, usize, usize)> {
    let tag = *d.get(pos)?;
    let mut len = 0usize;
    let mut i = pos + 1;
    for _ in 0..4 {
        let b = *d.get(i)?;
        i += 1;
        len = (len << 7) | usize::from(b & 0x7f);
        if b & 0x80 == 0 {
            break;
        }
    }
    Some((tag, i, (i + len).min(d.len())))
}

fn decoder_config(esds: &[u8]) -> Option<(u32, Option<&[u8]>)> {
    let (tag, a, b) = descriptor(esds, 0)?;
    if tag != 3 {
        return None;
    }
    let flags = *esds.get(a + 2)?;
    let mut p = a + 3;
    if flags & 0x80 != 0 {
        p += 2;
    }
    if flags & 0x40 != 0 {
        p += 1 + usize::from(*esds.get(p)?);
    }
    if flags & 0x20 != 0 {
        p += 2;
    }
    let (tag, ca, cb) = descriptor(&esds[..b], p)?;
    if tag != 4 {
        return None;
    }
    let avg = u32_at(esds, ca + 9)?;
    let asc = descriptor(&esds[..cb], ca + 13)
        .filter(|(t, ..)| *t == 5)
        .map(|(_, x, y)| &esds[x..y]);
    Some((avg, asc))
}

fn audio_specific_config(asc: &[u8]) -> Option<(u32, u32)> {
    const RATES: [u32; 13] = [
        96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350,
    ];
    if asc.len() < 2 {
        return None;
    }
    let bits = asc
        .iter()
        .take(8)
        .fold(0u64, |acc, &b| (acc << 8) | u64::from(b))
        << (8 * (8 - asc.len().min(8)));
    let mut pos = 0;
    let mut read = |n: u32| {
        let v = (bits << pos) >> (64 - n);
        pos += n;
        v as u32
    };
    if read(5) == 31 {
        read(6);
    }
    let index = read(4) as usize;
    let rate = if index == 15 {
        read(24)
    } else {
        *RATES.get(index)?
    };
    Some((rate, read(4)))
}

fn movie_header(d: &[u8], ms: usize, me: usize) -> (u32, u64) {
    child(d, ms, me, b"mvhd")
        .and_then(|(a, b)| header_duration(d, a, b))
        .unwrap_or((1000, 0))
}

fn ff_seconds(ts: u64, timescale: u32) -> f64 {
    let d = ts as f64 * (1.0 / f64::from(timescale));
    format!("{d:.6}").parse().unwrap_or(0.0)
}

fn tracks(data: &[u8]) -> Option<(u32, u64, Vec<Track<'_>>)> {
    let (ms, me) = last_top(&top_level(data), b"moov")?;
    let (movie_ts, movie_dur) = movie_header(data, ms, me);
    let tracks = boxes(data, ms, me)
        .filter(|(k, ..)| k == b"trak")
        .filter_map(|(_, a, b)| track(data, a, b))
        .collect();
    Some((movie_ts, movie_dur, tracks))
}

pub fn probe(data: &[u8]) -> Option<VideoInfo> {
    let (movie_ts, movie_dur, tracks) = tracks(data)?;
    let video = tracks.iter().find(|t| &t.handler == b"vide")?;
    let (width, height) = video.visual_size();
    if width == 0 || height == 0 {
        return None;
    }
    let seconds = |t: &Track<'_>| ff_seconds(t.stream_duration(movie_ts), t.timescale);
    let longest = tracks
        .iter()
        .filter(|t| matches!(&t.handler, b"vide" | b"soun") && t.timescale > 0)
        .map(seconds)
        .filter(|d| *d != 0.0)
        .fold(None, |m: Option<f64>, d| Some(m.map_or(d, |m| m.max(d))));
    let dur_us = match longest {
        Some(d) => (d * 1e6) as i64,
        None if movie_ts > 0 => (ff_seconds(movie_dur, movie_ts) * 1e6) as i64,
        None => 0,
    };
    let vdur_us = if video.timescale > 0 {
        (seconds(video) * 1e6) as i64
    } else {
        0
    };
    let frames = video.samples as i64;
    let fps = (frames > 0 && vdur_us > 0)
        .then(|| ((frames * 1_000_000 + vdur_us / 2) / vdur_us) as u32)
        .filter(|f| *f > 0);
    let audio = tracks
        .iter()
        .find(|t| &t.handler == b"soun")
        .map(|t| t.audio(t.stream_duration(movie_ts)));
    let size = data.len() as i64;
    Some(VideoInfo {
        width,
        height,
        rotation: video.rotation(),
        duration_ms: (dur_us > 0).then(|| ((dur_us + 500) / 1000) as u64),
        bitrate: (dur_us > 0).then(|| (size * 8_000_000 / dur_us) as u64),
        fps,
        audio,
    })
}

pub struct Sample<'a> {
    pub data: &'a [u8],
    pub time: i64,
    pub duration: u32,
    pub sync: bool,
}

pub struct Stream<'a> {
    pub codec: [u8; 4],
    pub entry: &'a [u8],
    pub timescale: u32,
    pub rotation: u32,
    pub delay: i64,
    pub length: Option<i64>,
    pub samples: Vec<Sample<'a>>,
}

pub fn stream<'a>(data: &'a [u8], handler: &[u8; 4]) -> Option<Stream<'a>> {
    let (movie_ts, _, tracks) = tracks(data)?;
    let t = tracks.iter().find(|t| &t.handler == handler)?;
    let (codec, entry) = t.entry?;
    let ticks = |d: u64| rescale(d, u64::from(t.timescale), u64::from(movie_ts)) as i64;
    Some(Stream {
        codec,
        entry,
        timescale: t.timescale.max(1),
        rotation: t.rotation(),
        delay: t
            .edits
            .iter()
            .take_while(|(_, m)| *m < 0)
            .map(|&(d, _)| ticks(d))
            .sum(),
        length: t.start().map(|(d, _)| ticks(d)).filter(|d| *d > 0),
        samples: t
            .ranges(data)?
            .into_iter()
            .zip(t.times())
            .enumerate()
            .map(|(i, ((a, b), (time, duration)))| Sample {
                data: &data[a..b],
                time,
                duration,
                sync: t.is_sync(i),
            })
            .collect(),
    })
}

pub fn sync_frame_seconds(data: &[u8], seconds: f64) -> Option<f64> {
    let (_, _, tracks) = tracks(data)?;
    tracks
        .iter()
        .find(|t| &t.handler == b"vide")
        .map(|t| t.sync_time_before(seconds))
}

pub fn cover(data: &[u8]) -> Option<&[u8]> {
    let (ms, me) = last_top(&top_level(data), b"moov")?;
    let (ma, mb) = path(data, ms, me, &[b"udta", b"meta"])?;
    let skip = if data.get(ma + 4..ma + 8) == Some(b"hdlr") {
        0
    } else {
        4
    };
    let (da, db) = path(data, ma + skip, mb, &[b"ilst", b"covr", b"data"])?;
    data.get(da + 8..db).filter(|d| !d.is_empty())
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VideoFormat {
    pub codec: String,
    pub width: u32,
    pub height: u32,
    pub profile: u8,
    pub level: u8,
    pub rotation: u32,
    pub frames: u64,
    pub timescale: u32,
    pub sync_samples: Option<Vec<u32>>,
}

pub fn video_format(data: &[u8]) -> Option<VideoFormat> {
    let (_, _, tracks) = tracks(data)?;
    let t = tracks.iter().find(|t| &t.handler == b"vide")?;
    let (kind, entry) = t.entry?;
    let (width, height) = t.visual_size();
    let (profile, level) = boxes(entry, 78.min(entry.len()), entry.len())
        .find(|(k, ..)| k == b"avcC")
        .and_then(|(_, a, _)| Some((*entry.get(a + 1)?, *entry.get(a + 3)?)))
        .unwrap_or((0, 0));
    Some(VideoFormat {
        codec: String::from_utf8_lossy(&kind).into_owned(),
        width,
        height,
        profile,
        level,
        rotation: t.rotation(),
        frames: t.samples,
        timescale: t.timescale,
        sync_samples: t.stss.clone(),
    })
}

pub fn audio_format(data: &[u8]) -> Option<(String, AudioTrack)> {
    let (movie_ts, _, tracks) = tracks(data)?;
    let t = tracks.iter().find(|t| &t.handler == b"soun")?;
    let (kind, _) = t.entry?;
    Some((
        String::from_utf8_lossy(&kind).into_owned(),
        t.audio(t.stream_duration(movie_ts)),
    ))
}
