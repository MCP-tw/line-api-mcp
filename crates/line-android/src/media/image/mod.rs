pub mod exif;

use std::io::Cursor;

use image::codecs::gif::GifDecoder;
use image::codecs::jpeg::JpegEncoder;
use image::codecs::png::PngDecoder;
use image::codecs::webp::WebPDecoder;
use image::imageops::FilterType;
use image::{AnimationDecoder, DynamicImage, ImageDecoder, ImageFormat, ImageReader, RgbImage};

use super::MediaError;

pub const MEDIUM_MAX_DIM: u32 = 1280;
pub const MEDIUM_QUALITY: u8 = 70;
pub const MAX_SIDE: u32 = 8196;
pub const THUMBNAIL_PIXELS: u64 = 250_000;
pub const THUMBNAIL_QUALITY: u8 = 80;
pub const VIDEO_THUMBNAIL_QUALITY: u8 = 80;

pub struct Source {
    pub format: ImageFormat,
    pub width: u32,
    pub height: u32,
    pub rotation: u32,
    orientation: Option<u16>,
    image: Option<DynamicImage>,
}

fn undecodable(e: impl std::fmt::Display) -> MediaError {
    MediaError::Invalid(format!("not an image this client can decode: {e}"))
}

fn animated(data: &[u8], format: ImageFormat) -> bool {
    let cursor = || Cursor::new(data);
    match format {
        ImageFormat::Gif => {
            GifDecoder::new(cursor()).is_ok_and(|d| d.into_frames().take(2).count() > 1)
        }
        ImageFormat::Png => PngDecoder::new(cursor())
            .and_then(|d| d.is_apng())
            .unwrap_or(false),
        ImageFormat::WebP => WebPDecoder::new(cursor()).is_ok_and(|d| d.has_animation()),
        _ => false,
    }
}

pub fn open(data: &[u8], decode: bool) -> Result<Source, MediaError> {
    let reader = ImageReader::new(Cursor::new(data))
        .with_guessed_format()
        .map_err(undecodable)?;
    let format = reader
        .format()
        .ok_or_else(|| undecodable("unknown format"))?;
    if animated(data, format) {
        return Err(MediaError::Unsupported(
            "animated images are not sent: how the app sends them was not traced".into(),
        ));
    }
    let mut decoder = reader.into_decoder().map_err(undecodable)?;
    let orientation = decoder
        .exif_metadata()
        .ok()
        .flatten()
        .and_then(|t| exif::orientation(&t));
    let (width, height) = decoder.dimensions();
    let image = if decode {
        Some(DynamicImage::from_decoder(decoder).map_err(undecodable)?)
    } else {
        None
    };
    let rotation = match orientation {
        Some(3) => 180,
        Some(6) => 90,
        Some(8) => 270,
        _ => 0,
    };
    Ok(Source {
        format,
        width,
        height,
        rotation,
        orientation,
        image,
    })
}

pub fn sample_size(w: u32, h: u32, max_pixels: u64) -> u32 {
    if w == 0 || h == 0 {
        return 0;
    }
    let ratio = f64::from(w) * f64::from(h) / max_pixels as f64;
    let exp = (ratio.ln() / 4f64.ln()).ceil().max(0.0);
    2f64.powi(exp as i32) as u32
}

fn java_round(x: f32) -> u32 {
    (x + 0.5).floor() as u32
}

pub fn scaled_size(width: u32, height: u32, budget: u64) -> (u32, u32) {
    let area = u64::from(width) * u64::from(height);
    let factor = (budget as f64 / area as f64).sqrt();
    let shrink = |side: u32| {
        if area <= budget {
            side
        } else {
            (factor * f64::from(side)) as u32
        }
    };
    let (sw, sh) = (shrink(width).min(MAX_SIDE), shrink(height).min(MAX_SIDE));
    if sw == 0 || sh == 0 {
        return (sw.max(1), sh.max(1));
    }
    if (sw, sh) == (width, height) {
        return (sw, sh);
    }
    let ratio = width as f32 / height as f32;
    let (f3, f4) = (sw as f32, sh as f32);
    if ratio <= f3 / f4 {
        (java_round(f4 * ratio).max(1), sh)
    } else {
        (sw, java_round(f3 / ratio).max(1))
    }
}

pub fn fit_within(w: u32, h: u32, bw: u32, bh: u32) -> (u32, u32) {
    if w <= bw && h <= bh {
        return (w, h);
    }
    let s = (f64::from(bw) / f64::from(w)).min(f64::from(bh) / f64::from(h));
    let side = |v: u32| ((f64::from(v) * s).round_ties_even() as u32).max(1);
    (side(w), side(h))
}

fn budget_size(src: &Source, budget: u64) -> (u32, u32) {
    let s = sample_size(src.width, src.height, budget * 4);
    let (w, h) = if s <= 1 {
        (src.width, src.height)
    } else if src.format == ImageFormat::Jpeg {
        (src.width.div_ceil(s), src.height.div_ceil(s))
    } else {
        ((src.width / s).max(1), (src.height / s).max(1))
    };
    scaled_size(w, h, budget)
}

fn resized(image: DynamicImage, (w, h): (u32, u32)) -> DynamicImage {
    if (image.width(), image.height()) == (w, h) {
        image
    } else {
        image.resize_exact(w, h, FilterType::Triangle)
    }
}

fn flatten(image: DynamicImage, background: u8) -> RgbImage {
    if !image.color().has_alpha() {
        return image.into_rgb8();
    }
    let rgba = image.into_rgba8();
    let bg = u32::from(background);
    RgbImage::from_fn(rgba.width(), rgba.height(), |x, y| {
        let [r, g, b, a] = rgba.get_pixel(x, y).0;
        let a = u32::from(a);
        let mix = |c: u8| ((u32::from(c) * a + bg * (255 - a) + 127) / 255) as u8;
        image::Rgb([mix(r), mix(g), mix(b)])
    })
}

fn rotate(image: RgbImage, degrees: u32) -> RgbImage {
    match degrees {
        90 => image::imageops::rotate90(&image),
        180 => image::imageops::rotate180(&image),
        270 => image::imageops::rotate270(&image),
        _ => image,
    }
}

pub fn jpeg(image: &RgbImage, quality: u8) -> Vec<u8> {
    let mut out = Vec::new();
    JpegEncoder::new_with_quality(&mut out, quality)
        .encode_image(image)
        .expect("JPEG encoding into memory");
    out
}

fn decoded(data: &[u8]) -> Result<(Source, DynamicImage), MediaError> {
    let mut src = open(data, true)?;
    let image = src.image.take().expect("decoded");
    Ok((src, image))
}

pub fn standard(data: &[u8], max_dim: u32, quality: u8) -> Result<Vec<u8>, MediaError> {
    let (src, image) = decoded(data)?;
    let size = budget_size(&src, u64::from(max_dim) * u64::from(max_dim));
    Ok(jpeg(
        &rotate(flatten(resized(image, size), 0), src.rotation),
        quality,
    ))
}

pub fn thumbnail(data: &[u8]) -> Result<Vec<u8>, MediaError> {
    let (src, image) = decoded(data)?;
    let size = budget_size(&src, THUMBNAIL_PIXELS);
    Ok(jpeg(
        &rotate(flatten(resized(image, size), 255), src.rotation),
        THUMBNAIL_QUALITY,
    ))
}

pub fn original(data: &[u8], quality: u8) -> Result<Vec<u8>, MediaError> {
    let src = open(data, false)?;
    if matches!(
        src.format,
        ImageFormat::Jpeg | ImageFormat::Png | ImageFormat::Gif | ImageFormat::Bmp
    ) {
        return Ok(exif::strip_private(data));
    }
    let (src, image) = decoded(data)?;
    Ok(jpeg(&rotate(flatten(image, 0), src.rotation), quality))
}

pub fn video_thumbnail(frame: DynamicImage, px: u32) -> Vec<u8> {
    let size = fit_within(frame.width(), frame.height(), px, px);
    jpeg(&flatten(resized(frame, size), 255), VIDEO_THUMBNAIL_QUALITY)
}

pub fn content_info(source: &[u8], stored_size: usize) -> Result<String, MediaError> {
    let src = open(source, false)?;
    let extension = match src.format {
        ImageFormat::Png => "png",
        ImageFormat::Gif => "gif",
        ImageFormat::Bmp => "bmp",
        _ => "jpg",
    };
    let (w, h) = if matches!(src.orientation, Some(6 | 8)) {
        (src.height, src.width)
    } else {
        (src.width, src.height)
    };
    Ok(format!(
        r#"{{"category":"original","fileSize":{stored_size},"extension":"{extension}","width":{w},"height":{h}}}"#
    ))
}
