use super::aac::Aac;

const MOVIE_TIMESCALE: u32 = 1000;
const IDENTITY: [u32; 9] = [0x1_0000, 0, 0, 0, 0x1_0000, 0, 0, 0, 0x4000_0000];

struct Sample {
    size: u32,
    duration: u32,
    sync: bool,
}

pub struct Track {
    video: Option<(u16, u16)>,
    entry: Vec<u8>,
    timescale: u32,
    start: u32,
    length: u64,
    samples: Vec<Sample>,
    chunks: Vec<(u32, u32)>,
}

fn atom(kind: &[u8; 4], parts: &[&[u8]]) -> Vec<u8> {
    let size = 8 + parts.iter().map(|p| p.len()).sum::<usize>();
    let mut out = Vec::with_capacity(size);
    out.extend((size as u32).to_be_bytes());
    out.extend(kind);
    parts.iter().for_each(|p| out.extend(*p));
    out
}

fn words(values: &[u32]) -> Vec<u8> {
    values.iter().flat_map(|v| v.to_be_bytes()).collect()
}

fn table(kind: &[u8; 4], count: usize, values: &[u32]) -> Vec<u8> {
    atom(kind, &[&words(&[0, count as u32]), &words(values)])
}

fn descriptor(tag: u8, parts: &[&[u8]]) -> Vec<u8> {
    let size = parts.iter().map(|p| p.len()).sum::<usize>();
    let mut out = vec![tag, size as u8];
    parts.iter().for_each(|p| out.extend(*p));
    out
}

fn runs<T: PartialEq + Copy>(values: impl Iterator<Item = T>) -> Vec<(u32, T)> {
    let mut out: Vec<(u32, T)> = Vec::new();
    for v in values {
        match out.last_mut() {
            Some((n, last)) if *last == v => *n += 1,
            _ => out.push((1, v)),
        }
    }
    out
}

impl Track {
    pub fn video(
        (width, height): (u16, u16),
        timescale: u32,
        configuration: &[u8],
        color: &[u8],
    ) -> Self {
        let mut head = [0u8; 78];
        head[7] = 1;
        head[24..26].copy_from_slice(&width.to_be_bytes());
        head[26..28].copy_from_slice(&height.to_be_bytes());
        head[29] = 0x48;
        head[33] = 0x48;
        head[41] = 1;
        head[75] = 0x18;
        head[76..78].fill(0xff);
        Self::new(
            Some((width, height)),
            atom(b"avc1", &[&head, &atom(b"avcC", &[configuration]), color]),
            timescale,
        )
    }

    pub fn audio(aac: &Aac) -> Self {
        let mut head = [0u8; 28];
        head[7] = 1;
        head[17] = aac.channels as u8;
        head[19] = 16;
        head[24..28].copy_from_slice(&(aac.rate << 16).to_be_bytes());
        let config = descriptor(
            4,
            &[
                &[0x40, 0x15, 0, 0, 0],
                &words(&[aac.bitrate, aac.bitrate]),
                &descriptor(5, &[&aac.config]),
            ],
        );
        let stream = descriptor(3, &[&[0, 2, 0], &config, &descriptor(6, &[&[2]])]);
        Self {
            start: aac.delay,
            length: aac.length,
            ..Self::new(
                None,
                atom(b"mp4a", &[&head, &atom(b"esds", &[&words(&[0]), &stream])]),
                aac.rate,
            )
        }
    }

    fn new(video: Option<(u16, u16)>, entry: Vec<u8>, timescale: u32) -> Self {
        Self {
            video,
            entry,
            timescale,
            start: 0,
            length: 0,
            samples: Vec::new(),
            chunks: Vec::new(),
        }
    }

    fn media_length(&self) -> u64 {
        self.samples.iter().map(|s| u64::from(s.duration)).sum()
    }

    fn movie_length(&self) -> u32 {
        let length = if self.length > 0 {
            self.length
        } else {
            self.media_length()
        };
        (length * u64::from(MOVIE_TIMESCALE)).div_ceil(u64::from(self.timescale)) as u32
    }

    fn sample_table(&self, base: u32) -> Vec<u8> {
        let times = runs(self.samples.iter().map(|s| s.duration));
        let sizes: Vec<u32> = self.samples.iter().map(|s| s.size).collect();
        let offsets: Vec<u32> = self.chunks.iter().map(|(o, _)| base + o).collect();
        let mut first = 1;
        let mut chunks = Vec::new();
        for (count, samples) in runs(self.chunks.iter().map(|(_, n)| *n)) {
            chunks.extend([first, samples, 1]);
            first += count;
        }
        let sync: Vec<u32> = (1..)
            .zip(&self.samples)
            .filter_map(|(i, s)| s.sync.then_some(i))
            .collect();
        let time_values: Vec<u32> = times.iter().flat_map(|&(n, d)| [n, d]).collect();
        atom(
            b"stbl",
            &[
                &atom(b"stsd", &[&words(&[0, 1]), &self.entry]),
                &table(b"stts", times.len(), &time_values),
                &if self.video.is_some() {
                    table(b"stss", sync.len(), &sync)
                } else {
                    Vec::new()
                },
                &table(b"stsc", chunks.len() / 3, &chunks),
                &atom(
                    b"stsz",
                    &[&words(&[0, 0, sizes.len() as u32]), &words(&sizes)],
                ),
                &table(b"stco", offsets.len(), &offsets),
            ],
        )
    }

    fn header(&self, id: u32, base: u32) -> Vec<u8> {
        let (width, height) = self.video.unwrap_or_default();
        let volume = if self.video.is_some() { 0 } else { 0x0100_0000 };
        let length = self.movie_length();
        let (handler, name, media): (&[u8; 4], &[u8], Vec<u8>) = if self.video.is_some() {
            (
                b"vide",
                b"VideoHandler\0",
                atom(b"vmhd", &[&words(&[1, 0, 0])]),
            )
        } else {
            (
                b"soun",
                b"SoundHandler\0",
                atom(b"smhd", &[&words(&[0, 0])]),
            )
        };
        let reference = atom(b"dref", &[&words(&[0, 1]), &atom(b"url ", &[&words(&[1])])]);
        atom(
            b"trak",
            &[
                &atom(
                    b"tkhd",
                    &[
                        &words(&[3, 0, 0, id, 0, length, 0, 0, 0, volume]),
                        &words(&IDENTITY),
                        &words(&[u32::from(width) << 16, u32::from(height) << 16]),
                    ],
                ),
                &atom(
                    b"edts",
                    &[&table(b"elst", 1, &[length, self.start, 0x1_0000])],
                ),
                &atom(
                    b"mdia",
                    &[
                        &atom(
                            b"mdhd",
                            &[&words(&[
                                0,
                                0,
                                0,
                                self.timescale,
                                self.media_length() as u32,
                                0x55c4_0000,
                            ])],
                        ),
                        &atom(
                            b"hdlr",
                            &[&words(&[0, 0]), handler, &words(&[0, 0, 0]), name],
                        ),
                        &atom(
                            b"minf",
                            &[
                                &media,
                                &atom(b"dinf", &[&reference]),
                                &self.sample_table(base),
                            ],
                        ),
                    ],
                ),
            ],
        )
    }
}

pub struct Mp4 {
    tracks: Vec<Track>,
    media: Vec<u8>,
    current: Option<usize>,
}

impl Mp4 {
    pub fn new(tracks: Vec<Track>) -> Self {
        Self {
            tracks,
            media: Vec::new(),
            current: None,
        }
    }

    pub fn push(&mut self, track: usize, data: &[u8], duration: u32, sync: bool) {
        let t = &mut self.tracks[track];
        if self.current != Some(track) {
            t.chunks.push((self.media.len() as u32, 0));
            self.current = Some(track);
        }
        if let Some((_, count)) = t.chunks.last_mut() {
            *count += 1;
        }
        t.samples.push(Sample {
            size: data.len() as u32,
            duration,
            sync,
        });
        self.media.extend(data);
    }

    pub fn finish(self) -> Vec<u8> {
        let mut out = atom(b"ftyp", &[b"isom", &words(&[0x200]), b"isomiso2avc1mp41"]);
        let base = out.len() as u32 + 8;
        out.extend(atom(b"mdat", &[&self.media]));
        let length = self.tracks.iter().map(Track::movie_length).max();
        let mut movie = atom(
            b"mvhd",
            &[
                &words(&[0, 0, 0, MOVIE_TIMESCALE, length.unwrap_or(0)]),
                &words(&[0x1_0000, 0x0100_0000, 0, 0]),
                &words(&IDENTITY),
                &words(&[0, 0, 0, 0, 0, 0, self.tracks.len() as u32 + 1]),
            ],
        );
        for (id, track) in (1..).zip(&self.tracks) {
            movie.extend(track.header(id, base));
        }
        out.extend(atom(b"moov", &[&movie]));
        out
    }
}
