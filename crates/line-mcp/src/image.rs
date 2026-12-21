use std::io::Cursor;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use image::codecs::jpeg::JpegEncoder;
use image::imageops::FilterType;
use image::{ImageFormat, ImageReader};
use serde_json::{json, Value};

const MAX_PX: u32 = 1568;
const MAX_BYTES: usize = 3_500_000;

pub struct Inline {
    pub data: Vec<u8>,
    pub format: &'static str,
    pub width: u32,
    pub height: u32,
}

impl Inline {
    pub fn block(&self) -> Value {
        json!({"data": STANDARD.encode(&self.data), "mimeType": format!("image/{}", self.format), "type": "image"})
    }
}

pub fn inline(data: &[u8]) -> Result<Inline, String> {
    let reader = || {
        ImageReader::new(Cursor::new(data))
            .with_guessed_format()
            .map_err(|e| e.to_string())
    };
    let format = reader()?.format();
    let (width, height) = reader()?.into_dimensions().map_err(|e| e.to_string())?;
    let name = match format {
        Some(ImageFormat::Png) => Some("png"),
        Some(ImageFormat::Jpeg) => Some("jpeg"),
        Some(ImageFormat::Gif) => Some("gif"),
        Some(ImageFormat::WebP) => Some("webp"),
        _ => None,
    };
    if let Some(name) = name.filter(|_| width.max(height) <= MAX_PX && data.len() <= MAX_BYTES) {
        return Ok(Inline {
            data: data.to_vec(),
            format: name,
            width,
            height,
        });
    }
    let img = reader()?.decode().map_err(|e| e.to_string())?;
    let (w, h) = thumbnail_size(width, height);
    let img = if (w, h) == (width, height) {
        img
    } else {
        img.resize_exact(w, h, FilterType::Lanczos3)
    };
    let palette = format == Some(ImageFormat::Gif)
        || (format == Some(ImageFormat::Png) && data.get(25) == Some(&3));
    let mut out = Vec::new();
    let format = if palette || img.color().has_alpha() {
        img.write_to(&mut Cursor::new(&mut out), ImageFormat::Png)
            .map_err(|e| e.to_string())?;
        "png"
    } else {
        img.to_rgb8()
            .write_with_encoder(JpegEncoder::new_with_quality(&mut out, 85))
            .map_err(|e| e.to_string())?;
        "jpeg"
    };
    Ok(Inline {
        data: out,
        format,
        width,
        height,
    })
}

fn thumbnail_size(width: u32, height: u32) -> (u32, u32) {
    if width <= MAX_PX && height <= MAX_PX {
        return (width, height);
    }
    let (mut x, mut y) = (MAX_PX as f64, MAX_PX as f64);
    let aspect = width as f64 / height as f64;
    let round = |n: f64, key: &dyn Fn(f64) -> f64| {
        let (lo, hi) = (n.floor(), n.ceil());
        (if key(hi) < key(lo) { hi } else { lo }).max(1.0)
    };
    if x / y >= aspect {
        x = round(y * aspect, &|n| (aspect - n / y).abs());
    } else {
        y = round(x / aspect, &|n| {
            if n == 0.0 {
                0.0
            } else {
                (aspect - x / n).abs()
            }
        });
    }
    (x as u32, y as u32)
}
