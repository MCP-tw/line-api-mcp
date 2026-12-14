"""
Attachment preprocessing for sending, mirroring the LINE Chrome extension 3.7.2 (`CP`, `Dk`,
`Lk`/`Rk`/`Ik`, `qk`, `VP`).

- JPEG GPS removal on the raw bytes (the extension zeroes the GPS IFD entries in the EXIF APP1
  segment; nothing else in the file changes).
- Typed media only when the file has an extension and passes the size limits
  (image <= 20 MiB, total <= 1 GiB); otherwise it is sent as a FILE.
- Images: GIFs, animated images and the default "original" photo resolution send the file
  untouched with MEDIA_CONTENT_INFO; > 1e8 pixels become a FILE. "standard" resolution
  re-encodes to JPEG q0.6 with the pixel count capped at 1280*1280 (maxPixel, floor).
- Preview (used by the V2/E2EE flow): JPEG q0.3, fitted inside 384x384 ("contain", rounded),
  never upscaled, drawn on white.
- Video / audio are sent as FILE (the extension transcodes them first; when that fails it also
  falls back to FILE — transcoding is not implemented here).
"""

from __future__ import annotations

import io
import json
import math
import re
from dataclasses import dataclass, field

MAX_FILE_BYTES = 2 ** 30                 # gp
MAX_IMAGE_BYTES = 20 * 1024 * 1024       # Dk image limit
MAX_IMAGE_PIXELS = 100_000_000           # t*n > 1e8 -> FILE
# pp = jpeg/png/gif/bmp, extensions from mime-db (+ "jpg")
IMAGE_EXT_RE = re.compile(r"\.(jpg|jpeg|jpe|png|gif|bmp)$", re.I)

CONTENT_IMAGE, CONTENT_FILE = 1, 14


@dataclass
class Attachment:
    content_type: int                     # 1 image / 14 file
    data: bytes
    name: str                             # file name sent (FILE_NAME / X-Obs-Params name)
    original: bool = False                # image sent untouched (MEDIA_CONTENT_INFO category original)
    media_content_info: dict | None = None
    preview: bytes | None = None          # JPEG thumbnail (images)
    preview_name: str | None = None
    preview_size: dict | None = None      # MEDIA_THUMB_INFO {"width","height"}
    notes: list[str] = field(default_factory=list)


def _ext(name: str) -> str | None:
    m = re.search(r"\.([^.]+)$", name)      # hp / xk
    return m.group(1) if m else None


def strip_jpeg_gps(data: bytes) -> bytes:
    """Zero the GPS IFD entries of a JPEG's EXIF, exactly like 3.7.2 (CP's first step)."""
    b = bytearray(data)
    try:
        pos = 0

        def take(n: int, rev: bool = False) -> bytes:
            nonlocal pos
            chunk = bytes(b[pos:pos + n])
            pos += n
            return chunk[::-1] if rev else chunk

        head = take(4)
        if head not in (b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xe0"):
            return data
        if head == b"\xff\xd8\xff\xe0":                 # JFIF APP0 first: skip it, expect APP1
            length = int.from_bytes(take(2), "big")
            pos += length - 2
            if take(2) != b"\xff\xe1":
                return data
        take(2)                                         # APP1 length
        if take(6) != b"Exif\x00\x00":
            return data
        tiff = pos
        order = take(2)
        if order == b"II":
            le = True
        elif order == b"MM":
            le = False
        else:
            return data
        pos += 6                                        # 0x002A + IFD0 offset (assumed 8, as the extension does)
        count = int.from_bytes(take(2, le), "big")
        gps_offset = -1
        for _ in range(count):
            tag = take(2, le)
            pos += 2 + 4                                # type + count
            value = take(4, le)
            if tag == b"\x88\x25":                      # GPSInfo IFD pointer
                gps_offset = int.from_bytes(value, "big")
                break
        if gps_offset < 0:
            return data
        pos = tiff + gps_offset
        entries = int.from_bytes(take(2, le), "big")
        end = pos + 12 * entries
        if end > len(b):
            return data
        b[pos:end] = b"\x00" * (end - pos)
        return bytes(b)
    except Exception:
        return data


def is_animated_gif(data: bytes) -> bool:
    """3.7.2: GIF87a/89a with more than one Graphic Control Extension (21 F9 04)."""
    if data[:3] != b"GIF" or data[3:6] not in (b"87a", b"89a"):
        return False
    return data.count(b"\x21\xf9\x04") > 1


def _fit(w: int, h: int, tw: int, th: int, mode: str) -> tuple[int, int]:
    if mode == "contain":                                # Rk contain: round
        r = min(tw / w, th / h)
        return round(w * r), round(h * r)
    if mode == "maxPixel":                               # Rk maxPixel: floor, never upscale
        r = min(1.0, math.sqrt(tw * th / (w * h)))
        return math.floor(w * r), math.floor(h * r)
    return tw, th


def _render_jpeg(img, size: tuple[int, int], quality: float) -> bytes:
    """Canvas-like draw: white background, then the image, then toBlob(image/jpeg, q)."""
    from PIL import Image as PILImage
    frame = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
    canvas = PILImage.new("RGB", size, (255, 255, 255))
    resized = frame.resize(size, PILImage.LANCZOS) if frame.size != size else frame
    if resized.mode == "RGBA":
        canvas.paste(resized, mask=resized.split()[3])
    else:
        canvas.paste(resized)
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=max(1, min(95, round(quality * 100))))
    return buf.getvalue()


def _resize_like_lk(img, tw: int, th: int, mode: str, quality: float, keep_smaller: bool = True) -> tuple[bytes, dict]:
    w, h = img.size
    fw, fh = _fit(w, h, tw, th, mode)
    if keep_smaller and fw >= w and fh >= h:
        fw, fh = w, h
    fw, fh = max(1, fw), max(1, fh)
    return _render_jpeg(img, (fw, fh), quality), {"width": fw, "height": fh}


def prepare(data: bytes, name: str, photo_resolution: str = "original", as_file: bool = False) -> Attachment:
    """Turn a local file into what the extension would send (see module doc)."""
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("file is larger than 1 GiB (EXCEED_FILE_SIZE_LIMIT)")
    data = strip_jpeg_gps(data) if data[:2] == b"\xff\xd8" else data
    ext = _ext(name)
    as_file_att = Attachment(CONTENT_FILE, data, name)
    if as_file or not ext or not IMAGE_EXT_RE.search(name):
        if ext and re.search(r"\.(mp4|mov|m4v|3gp|avi|mkv|mpg|mpeg|wmv|m4a|aac|mp3|wav)$", name, re.I):
            as_file_att.notes.append("video/audio is sent as a file (no transcoding)")
        return as_file_att
    if len(data) > MAX_IMAGE_BYTES:
        as_file_att.notes.append("image larger than 20 MiB is sent as a file")
        return as_file_att
    try:
        from PIL import Image as PILImage, ImageOps
        img = PILImage.open(io.BytesIO(data))
        img.load()
        w, h = img.size
        oriented = ImageOps.exif_transpose(img)   # canvas draws with EXIF orientation applied
        preview, preview_size = _resize_like_lk(oriented, 384, 384, "contain", 0.3)
        base = re.sub(r"\.[^.]+$", "", name)
        preview_name = f"{base}.jpg"               # Lk renames to dp["image/jpeg"][0]
        is_gif = (img.format or "").upper() == "GIF"
        animated = is_animated_gif(data)
        if is_gif or animated or photo_resolution == "original":
            if w * h > MAX_IMAGE_PIXELS:
                as_file_att.notes.append("image over 100M pixels is sent as a file")
                return as_file_att
            info = {"category": "original", "fileSize": len(data), "extension": ext,
                    "animated": animated, "width": w, "height": h}
            return Attachment(CONTENT_IMAGE, data, name, True, info, preview, preview_name, preview_size)
        standard, _ = _resize_like_lk(oriented, 1280, 1280, "maxPixel", 0.6)   # qk
        return Attachment(CONTENT_IMAGE, standard, f"{base}.jpg", False, None, preview, preview_name, preview_size)
    except Exception as e:  # any preprocessing error -> FILE, like the extension
        as_file_att.notes.append(f"could not process image ({e}); sent as a file")
        return as_file_att


def obs_params(name: str, type_: str, cat: str | None = None) -> str:
    """X-Obs-Params = base64(utf8(JSON {ver, name, type, cat?}))."""
    import base64
    p = {"ver": "2.0", "name": name, "type": type_}
    if cat:
        p["cat"] = cat
    return base64.b64encode(json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode()).decode()
