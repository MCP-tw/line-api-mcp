use openh264::formats::YUVSource;

struct Plane {
    data: Vec<u8>,
    width: usize,
    height: usize,
}

pub struct Picture([Plane; 3]);

const UNIT: usize = 1 << 14;

fn coverage(from: usize, to: usize) -> Vec<(usize, Vec<u32>)> {
    (0..to)
        .map(|i| {
            let (a, b) = (i * from, (i + 1) * from);
            let first = a / to;
            let mut weights: Vec<u32> = (first..b.div_ceil(to))
                .map(|s| {
                    let shared = b.min((s + 1) * to) - a.max(s * to);
                    (shared * UNIT / from) as u32
                })
                .collect();
            weights[0] += UNIT as u32 - weights.iter().sum::<u32>();
            (first, weights)
        })
        .collect()
}

fn average(sum: u32) -> u8 {
    ((sum + UNIT as u32 / 2) / UNIT as u32) as u8
}

impl Plane {
    fn copy(data: &[u8], stride: usize, width: usize, height: usize) -> Self {
        Self {
            data: data
                .chunks(stride)
                .take(height)
                .flat_map(|row| &row[..width])
                .copied()
                .collect(),
            width,
            height,
        }
    }

    fn scale(self, width: usize, height: usize) -> Self {
        if (self.width, self.height) == (width, height) {
            return self;
        }
        let columns = coverage(self.width, width);
        let narrow: Vec<u8> = self
            .data
            .chunks_exact(self.width)
            .flat_map(|row| {
                columns.iter().map(|(first, weights)| {
                    average(
                        row[*first..]
                            .iter()
                            .zip(weights)
                            .map(|(v, w)| u32::from(*v) * w)
                            .sum(),
                    )
                })
            })
            .collect();
        let mut data = Vec::with_capacity(width * height);
        let mut sums = vec![0u32; width];
        for (first, weights) in coverage(self.height, height) {
            sums.fill(0);
            for (row, w) in narrow[first * width..].chunks_exact(width).zip(&weights) {
                for (sum, v) in sums.iter_mut().zip(row) {
                    *sum += u32::from(*v) * w;
                }
            }
            data.extend(sums.iter().map(|s| average(*s)));
        }
        Self {
            data,
            width,
            height,
        }
    }

    fn rotate(self, degrees: u32) -> Self {
        let (w, h) = (self.width, self.height);
        let (width, height) = if degrees % 180 == 90 { (h, w) } else { (w, h) };
        let source = |x: usize, y: usize| match degrees {
            90 => (h - 1 - x) * w + y,
            180 => (h - 1 - y) * w + w - 1 - x,
            270 => x * w + w - 1 - y,
            _ => y * w + x,
        };
        Self {
            data: (0..height)
                .flat_map(|y| (0..width).map(move |x| (x, y)))
                .map(|(x, y)| self.data[source(x, y)])
                .collect(),
            width,
            height,
        }
    }
}

impl Picture {
    pub fn upright(yuv: &impl YUVSource, rotation: u32, width: usize, height: usize) -> Self {
        let (w, h) = yuv.dimensions();
        let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
        let (sy, su, sv) = yuv.strides();
        let (tw, th) = if rotation % 180 == 90 {
            (height, width)
        } else {
            (width, height)
        };
        Self([
            Plane::copy(yuv.y(), sy, w, h)
                .scale(tw, th)
                .rotate(rotation),
            Plane::copy(yuv.u(), su, cw, ch)
                .scale(tw / 2, th / 2)
                .rotate(rotation),
            Plane::copy(yuv.v(), sv, cw, ch)
                .scale(tw / 2, th / 2)
                .rotate(rotation),
        ])
    }
}

impl YUVSource for Picture {
    fn dimensions(&self) -> (usize, usize) {
        (self.0[0].width, self.0[0].height)
    }

    fn strides(&self) -> (usize, usize, usize) {
        (self.0[0].width, self.0[1].width, self.0[2].width)
    }

    fn y(&self) -> &[u8] {
        &self.0[0].data
    }

    fn u(&self) -> &[u8] {
        &self.0[1].data
    }

    fn v(&self) -> &[u8] {
        &self.0[2].data
    }
}
