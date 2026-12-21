use std::io::Cursor;

use image::{ImageFormat, RgbImage};
use line_mcp::image::inline;

fn png(width: u32, height: u32) -> Vec<u8> {
    let mut out = Vec::new();
    RgbImage::new(width, height)
        .write_to(&mut Cursor::new(&mut out), ImageFormat::Png)
        .unwrap();
    out
}

#[test]
fn truncated_image_within_limits_passes_through() {
    let data = png(8, 6);
    let cut = &data[..data.len() - 12];
    let img = inline(cut).unwrap();
    assert_eq!((img.format, img.width, img.height), ("png", 8, 6));
    assert_eq!(img.data, cut);
}

#[test]
fn oversized_image_is_downscaled() {
    let img = inline(&png(2000, 100)).unwrap();
    assert_eq!(img.width, 2000);
    assert!(image::load_from_memory(&img.data).unwrap().width() <= 1568);
}

#[test]
fn garbage_is_refused() {
    assert!(inline(b"not an image").is_err());
}
