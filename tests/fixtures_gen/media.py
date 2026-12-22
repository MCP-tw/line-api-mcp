import hashlib
import io
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

from _out import write

from PIL import Image

from src.android.mimemap import EXT_TO_MIME
from src.native import media as NM

OUT = Path(sys.argv[1])
FILES = OUT / "media"
FFMPEG, FFPROBE = "/opt/homebrew/bin/ffmpeg", "/opt/homebrew/bin/ffprobe"
CHAT = "u" + "0123456789abcdef" * 2


def save(name: str, data: bytes) -> bytes:
    FILES.mkdir(parents=True, exist_ok=True)
    (FILES / name).write_bytes(data)
    return data


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def err(fn, *a):
    try:
        return {"ok": fn(*a)}
    except Exception as e:
        return {"error": type(e).__name__, "message": str(e)}


def pattern(n: int) -> bytes:
    return bytes((i * 7 + 3) % 251 for i in range(n))


def java() -> dict:
    strings = ["", "hello", "polygenelubricants", "ver", "影像", "😀x", "userid", "GSEQ"]
    orders = [
        ["ver", "userid", "name", "lang", "cat", "quality", "type", "tomid", "oid", "reqseq", "range"],
        ["ver", "userid", "name", "lang", "cat", "type", "tomid", "oid", "reqseq", "range", "duration",
         "attr", "x1", "x2"],
        ["ver", "ver", "userid", "name", "lang", "cat", "type", "tomid", "oid", "range"],
        [f"k{i}" for i in range(40)],
    ]
    lists = [[], [True, False, None, "a", 7], ["x", -3, "ver"]]
    json_strings = ["plain", 'q"b\\s/', "\t\b\n\r\f", "\x01\x1f\x7f", "\u2028\u2029", "中文/😀"]
    return {
        "string_hash": [[s, NM.java_string_hash(s)] for s in strings],
        "hashmap_order": [[k, NM.java_hashmap_order(k)] for k in orders],
        "list_hash": [[v, NM.java_list_hash(v)] for v in lists],
        "org_json_string": [[s, NM.org_json_string(s)] for s in json_strings],
        "split": [[s, NM.java_split(s, ".")] for s in ["a.b.c", "a..", "...", "", "x.", ".x"]],
    }


def mp4_audio(duration=48000, timescale=48000, mvhd_duration=None, moov_last=True, video=False):
    def box(t, payload):
        return struct.pack(">I", 8 + len(payload)) + t + payload
    mdat = box(b"mdat", pattern(100))
    ftyp = box(b"ftyp", b"M4A \x00\x00\x00\x00M4A isom")

    def moov(offset):
        mvhd = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, mvhd_duration or 0) + bytes(80))
        mdhd = box(b"mdhd", bytes(12) + struct.pack(">II", timescale, duration) + bytes(4))
        hdlr = box(b"hdlr", bytes(8) + (b"vide" if video else b"soun") + bytes(13))
        stco = box(b"stco", bytes(4) + struct.pack(">II", 1, offset))
        return box(b"moov", mvhd + box(b"trak", box(b"mdia", mdhd + hdlr + box(b"minf", box(b"stbl", stco)))))
    if moov_last:
        return ftyp + mdat + moov(len(ftyp) + 8)
    m = moov(0)
    return ftyp + moov(len(ftyp) + len(m) + 8) + mdat


def ff(*args):
    subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def make_videos(tmp: Path) -> dict:
    src = {}
    base = ["-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-pix_fmt", "yuv420p", "-b:v", "150k"]
    aac = ["-c:a", "aac", "-b:a", "64k"]
    ff("-f", "lavfi", "-i", "testsrc=size=1280x720:rate=60", "-f", "lavfi", "-i",
       "sine=frequency=440:sample_rate=44100", "-ac", "2", *aac, "-shortest", "-t", "1", *base,
       str(tmp / "land.mp4"))
    src["land_audio.mp4"] = tmp / "land.mp4"
    ff("-display_rotation", "90", "-i", str(tmp / "land.mp4"), "-c", "copy", str(tmp / "rot.mp4"))
    src["rot90.mp4"] = tmp / "rot.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=720x1280:rate=24", "-t", "1", *base, str(tmp / "portrait.mp4"))
    src["portrait_silent.mp4"] = tmp / "portrait.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=640x360:rate=25", "-f", "lavfi", "-i",
       "sine=frequency=220:sample_rate=48000", "-ac", "1", *aac, "-shortest", "-t", "1", *base,
       str(tmp / "clip.mov"))
    src["mono.mov"] = tmp / "clip.mov"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(tmp / "cover.jpg", "JPEG", quality=80)
    ff("-i", str(tmp / "portrait.mp4"), "-i", str(tmp / "cover.jpg"), "-map", "0", "-map", "1", "-c", "copy",
       "-disposition:v:1", "attached_pic", str(tmp / "cover.mp4"))
    src["cover.mp4"] = tmp / "cover.mp4"
    ff("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=16000", "-t", "1.5", "-ac", "1", "-c:a", "aac",
       "-b:a", "16k", str(tmp / "voice.m4a"))
    src["voice.m4a"] = tmp / "voice.m4a"
    return {name: save(name, p.read_bytes()) for name, p in src.items()}


def ffprobe(data: bytes, tmp: Path) -> dict:
    p = tmp / "probe.bin"
    p.write_bytes(data)
    return json.loads(subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format",
                                      "-show_streams", str(p)], check=True, capture_output=True).stdout)


def spec(args: list[str]) -> dict:
    a = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i].startswith("-")}
    scale, *rest = a["-vf"].split(",")
    w, h = scale.removeprefix("scale=").split(":")
    audio = None
    if "-c:a" in a:
        audio = {"bitrate": int(a["-b:a"]), "sample_rate": int(a["-ar"]) if "-ar" in a else None,
                 "channels": int(a["-ac"]) if "-ac" in a else None}
    return {"width": int(w), "height": int(h), "fps": int(rest[0].removeprefix("fps=")) if rest else None,
            "bitrate": int(a["-b:v"]), "gop": int(a["-g"]),
            "keyframe_interval": int(a["-force_key_frames"].split("*")[1].rstrip(")")),
            "profile": a["-profile:v"], "level": a["-level:v"], "pix_fmt": a["-pix_fmt"], "audio": audio}


def video(tmp: Path) -> dict:
    policies = [None, "", "bitrate=2", " width = 1280 ,height=720,bitrate=2.5,fps=25,profile=HIGH,ifameinterval=2",
                "width=600,height=720", "bitrate=abc,fps=0,profile=foo,x", "bitrate=1.5,profile=main",
                "width=1920,height=1080,bitrate=1e1,fps=60", "a=b,,c=,=d,bitrate= NaN ", "bitrate=99999,x=y",
                "fps=+15,ifameinterval=-1,width=2147483648"]
    sizes = [(1920, 1080, 0), (1080, 1920, 0), (1920, 1080, 90), (1920, 1080, 270), (1280, 720, 180),
             (640, 360, 0), (333, 199, 0), (1000, 1000, 0), (1440, 1080, 0), (2000, 500, 0), (1, 1, 0),
             (3840, 2160, -90), (959, 541, 0), (4000, 3000, 450)]
    targets = [[w, h, r, pw, ph, list(NM.android_video_target_size(w, h, r, pw, ph))]
               for w, h, r in sizes for pw, ph in ((960, 540), (1280, 720), (540, 960), (640, 480))]
    infos = [
        {"width": 1280, "height": 720, "rotation": 90, "bitrate": 600000, "fps": 60,
         "audio": {"bitrate": 128000, "sample_rate": 44100, "channels": 6}, "duration_ms": 1000},
        {"width": 640, "height": 360, "rotation": 0, "bitrate": 5000000, "fps": 24, "audio": None},
        {"width": 1920, "height": 1080, "rotation": 0, "bitrate": None, "fps": None,
         "audio": {"bitrate": None, "sample_rate": None, "channels": None}},
        {"width": 720, "height": 1280, "rotation": 0, "bitrate": 900000, "fps": 30,
         "audio": {"bitrate": 32000, "sample_rate": 96000, "channels": 1}},
    ]
    specs = [{"info": i, "policy": p, "spec": spec(NM.android_video_ffmpeg_args("in", "out", i, NM.android_video_policy(p)))}
             for i in infos for p in (None, policies[3])]
    clips = make_videos(tmp)
    ff("-f", "lavfi", "-i", "color=black:size=320x180:rate=30,format=yuv420p,geq=lum='30+N*6':cb=128:cr=128",
       "-t", "1", "-c:v", "libx264", "-profile:v", "high", "-bf", "3", "-b_strategy", "0", "-threads", "1",
       "-pix_fmt", "yuv420p", str(FILES / "bframes.mp4"))
    probes = []
    for name, data in clips.items():
        probe = ffprobe(data, tmp)
        info = NM.android_video_probe_info(probe, len(data))
        fast = NM.qt_faststart(data)
        frame = NM.android_video_frame(data, info.get("duration_ms"), (FFMPEG, FFPROBE)) if info else None
        fim = Image.open(io.BytesIO(frame)) if frame else None
        probes.append({"file": name, "size": len(data), "info": info or None,
                       "audio_info": NM.mp4_audio_info(data),
                       "faststart_sha256": sha(fast) if fast else None,
                       "frame_size": list(fim.size) if fim else None,
                       "frame_grid": [list(p) for p in fim.convert("RGB").resize((4, 4), Image.Resampling.BOX).getdata()]
                       if fim else None})
    return {
        "policy": [[p, NM.android_video_policy_map(p), NM.android_video_policy(p)] for p in policies],
        "target_size": targets,
        "spec": specs,
        "probe": probes,
        "dimension_px": [[dp, dpi, NM.android_dimension_px(dp, dpi)]
                         for dp, dpi in ((240, 160), (240, 240), (240, 320), (240, 213), (240, 420), (0.1, 160),
                                         (0, 160), (240, 1), (240, 641))],
        "fit_within": [[w, h, b, NM.android_video_thumbnail_size if False else list(NM.android_fit_within(w, h, b, b))]
                       for w, h, b in ((100, 50, 480), (1920, 1080, 480), (1080, 1920, 360), (3, 1000, 10),
                                       (481, 480, 480), (1000, 999, 333))],
        "max_bytes": NM.ANDROID_VIDEO_MAX_BYTES,
        "thumb_dp": NM.ANDROID_VIDEO_THUMB_DP,
    }


def mp4() -> dict:
    cases = {
        "audio_1s": mp4_audio(48000, 48000), "audio_1001": mp4_audio(1001, 1000),
        "audio_3000": mp4_audio(44100 * 3 + 22, 44100), "audio_3001": mp4_audio(44100 * 3 + 23, 44100),
        "mvhd_wins": mp4_audio(1000, 1000, mvhd_duration=5000), "video": mp4_audio(video=True),
        "fast": mp4_audio(moov_last=False), "audio_2s": mp4_audio(96000, 48000),
        "zero_timescale": mp4_audio(10, 0), "id3": b"ID3xxxx",
    }
    return {"cases": [{"name": k, "hex": v.hex(), "audio_info": NM.mp4_audio_info(v),
                       "faststart_hex": (NM.qt_faststart(v) or b"").hex() or None} for k, v in cases.items()]}


def jpeg(size, exif=None, color=(10, 200, 30), quality=90) -> bytes:
    b = io.BytesIO()
    im = Image.new("RGB", size, color)
    im.save(b, "JPEG", quality=quality, **({"exif": exif} if exif is not None else {}))
    return b.getvalue()


def private_exif(orientation=6) -> bytes:
    ex = Image.new("RGB", (1, 1)).getexif()
    ex[0x0112] = orientation
    ex[0x0132] = "2024:01:02 03:04:05"
    ex[0x010F] = "Canon"
    ex.get_ifd(0x8825).update({1: "N", 2: (25.0, 2.0, 3.0), 3: "E", 4: (121.0, 30.0, 1.0)})
    ex.get_ifd(0x8769).update({0x9003: "2024:01:02 03:04:05", 0x9291: "123", 0x829A: (1, 100)})
    return ex.tobytes()


def encoded(fmt: str, im: Image.Image, **kw) -> bytes:
    b = io.BytesIO()
    im.save(b, fmt, **kw)
    return b.getvalue()


def describe(data: bytes) -> dict:
    im = Image.open(io.BytesIO(data))
    return {"format": im.format, "size": list(im.size), "exif": b"Exif" in data,
            "pixel": list(im.convert("RGB").getpixel((min(5, im.width - 1), min(5, im.height - 1))))}


def image() -> dict:
    half = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
    half.paste((255, 0, 0, 255), (0, 0, 20, 30))
    inputs = {
        "exif6_3000x2000.jpg": jpeg((3000, 2000), private_exif(6)),
        "exif3_300x200.jpg": jpeg((300, 200), private_exif(3)),
        "exif8_300x200.jpg": jpeg((300, 200), private_exif(8)),
        "small_640x480.jpg": jpeg((640, 480)),
        "big_5201x3001.jpg": jpeg((5201, 3001), quality=30),
        "big_5200x3000.png": encoded("PNG", Image.new("RGB", (5200, 3000), (9, 9, 200)), optimize=True),
        "alpha_40x30.png": encoded("PNG", half),
        "exif_20x10.png": encoded("PNG", Image.new("RGB", (20, 10), (1, 2, 3)), exif=private_exif(6)),
        "plain_20x10.gif": encoded("GIF", Image.new("RGB", (20, 10), (1, 2, 3))),
        "plain_20x10.bmp": encoded("BMP", Image.new("RGB", (20, 10), (1, 2, 3))),
        "plain_20x10.webp": encoded("WEBP", Image.new("RGB", (20, 10), (1, 2, 3))),
        "animated.gif": encoded("GIF", Image.new("RGB", (8, 8), (1, 2, 3)), save_all=True,
                                append_images=[Image.new("RGB", (8, 8), (9, 9, 9))]),
        "wide_9000x10.png": encoded("PNG", Image.new("RGB", (9000, 10), (5, 5, 5))),
    }
    cases = []
    for name, data in inputs.items():
        save(name, data)
        row = {"file": name}
        for key, fn in (("standard", NM.android_standard_image), ("original", NM.android_original_image),
                        ("thumbnail", NM.android_thumbnail)):
            r = err(fn, data)
            row[key] = describe(r["ok"]) if "ok" in r else r
            if key == "original" and "ok" in r:
                row[key]["identical"] = r["ok"] == data
                row[key]["sha256"] = sha(r["ok"])
        if "ok" in err(NM.android_original_image, data):
            row["content_info"] = NM.android_media_content_info(data, len(NM.android_original_image(data)))
        cases.append(row)
    strip = []
    for name in ("exif6_3000x2000.jpg", "exif3_300x200.jpg", "exif_20x10.png", "plain_20x10.gif"):
        out = NM.strip_private_exif(inputs[name])
        strip.append({"file": name, "sha256": sha(out), "len": len(out)})
    frame = encoded("PNG", Image.new("RGBA", (1920, 1080), (0, 0, 0, 0)))
    save("frame_1920x1080.png", frame)
    vt = describe(NM.android_video_thumbnail(frame, 480))
    return {
        "sample_size": [[w, h, m, NM.android_sample_size(w, h, m)] for w, h, m in
                        ((8000, 6000, 1280 * 1280 * 4), (3000, 2000, 1280 * 1280 * 4), (0, 5, 10),
                         (5201, 3001, 1280 * 1280 * 4), (20000, 20000, 250000 * 4), (1, 1, 1))],
        "scaled_size": [[w, h, b, list(NM.android_scaled_size(w, h, b))] for w, h, b in
                        ((4032, 3024, 1280 * 1280), (1000, 800, 1280 * 1280), (3000, 2000, 250000),
                         (9000, 10, 1280 * 1280), (100000, 3, 250000), (2601, 1501, 1638400), (7, 3, 1),
                         (16384, 16384, 400000000))],
        "cases": cases,
        "strip": strip,
        "video_thumbnail": vt,
    }


def obs() -> dict:
    v1 = NM.android_v1_image_params
    params = {
        "v1_image": v1("42", CHAT, 42, 70, False, 1234),
        "v1_image_original": v1("42.original", CHAT, 42, 70, True, 10),
        "v1_audio": NM.android_v1_audio_params("voice_7.aac", CHAT, 7, 2000, 55),
        "v1_video": NM.android_v1_video_params("x.mp4", CHAT, 42, 1000, 10),
        "v1_video_no_duration": NM.android_v1_video_params("x.mp4", CHAT, 42, None, 10),
        "v1_file": NM.android_v1_file_params("a b/c.pdf", CHAT, 7, 10),
        "v2": NM.android_v2_params("42", 1032),
        "v2_hash": NM.android_v2_params("hash", 96),
    }
    meta = NM.android_group_meta("0", 3, 1)
    names = ["a.PDF", "voice_7.aac", "x.docx", "42", "42.thumb", "323", "a.", "...", "", "archive.tar.gz",
             "x.MP4", "photo.JPEG", "a.b.mkv", "x.m4a", "noext"]
    messages = [
        {"id": "100", "contentType": 1, "contentMetadata": {"OBS_POP": "b7"}},
        {"id": "101", "contentType": 2, "contentMetadata": {"OBS_POP": "b7"}},
        {"id": "102", "contentType": 3, "contentMetadata": {"OBS_POP": "b7"}},
        {"id": "103", "contentType": 3, "contentMetadata": {}},
        {"id": "104", "contentType": 14, "contentMetadata": {"OBS_POP": "b7"}},
        {"id": "105", "contentType": 1, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "k", "SID": "emi", "OID": "O"}},
        {"id": "106", "contentType": 3, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "k", "SID": "ema", "OID": "P"}},
        {"id": "107", "contentType": 1, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "k", "SID": "emi"}},
        {"id": "108", "contentType": 2, "contentMetadata": None},
    ]
    paths = [{"input": m, "preview": p, **err(NM.media_path, m, p, "android")} for m in messages for p in (False, True)]
    for p in paths:
        p.pop("error", None)
    tokens = ["3600\x1eENC", " 12 \x1eA\x1eB", "x\x1eT", "nodelim", "3600\x1e", 5]
    return {
        "paths": paths,
        "params": {k: {"entries": v, "json": NM.android_obs_params(v)} for k, v in params.items()},
        "upload_headers": NM.android_upload_headers('{"a":"b"}', "image/jpeg", lal="zh-Hant_TW", token="T",
                                                    app="APP", ua="UA", meta=meta),
        "copy_body": NM.android_copy_body("talk", "emi", "SRC/1", [("X-Line-Access", "T/K"), ("X-Talk-Meta", "M")],
                                          [("srcSvcCode", "talk"), ("srcOid", "SRC/1"), ("srcSid", "emi")],
                                          [("X-Line-Access", "T/K")], [("dstSvcCode", "talk")]),
        "copy_headers": NM.android_copy_headers(77, token="T", app="APP", ua="UA", meta=[("X-Talk-Meta", "M")]),
        "group_meta": [[g, t, s, sq, NM.android_group_meta(g, t, s, sq)] for g, t, s, sq in
                       (("0", 3, 1, False), ("SRVGID/x", 10, 10, True))],
        "talk_meta": [[m, NM.talk_meta(m, "android")] for m in ("1234567890123456789", "???", "")],
        "obs_token": [[t if isinstance(t, str) else None, err(NM.parse_obs_token, t)] for t in tokens if isinstance(t, str)],
        "token_lifetime": [[t, NM.android_token_lifetime(t)] for t in (0, 100, 600, 3600, 12000, 86400)],
        "content_type": [[n, t, NM.android_content_type(n, t)] for n in names for t in ("IMAGE", "VIDEO", "AUDIO", "FILE")],
        "upload_path": [[c, NM.android_v1_upload_path(c)] for c in (CHAT, "m1", "t1", "c1", "")],
        "file_extension": [[n, NM.android_file_extension(n)] for n in ("a.tar.GZ", "README", "x.", ".bashrc", "Ä.PDF")],
        "whitelist": [[n, w, sq, NM.android_file_whitelist_allows(n, w, sq)] for n, w, sq in
                      (("README", "", False), ("a.pdf", "", False), ("a.PDF", "pdf,docx", False),
                       ("a.pdf", "PDF", False), ("a.pdf", " pdf", False), ("README", "pdf", True),
                       ("a.pdf", "pdf", True), ("x.", "pdf", True))],
        "sampled_hash": [[h.hex(), NM.android_sampled_hash(h)] for h in (b"", b"\x00\xff\x10", pattern(63), pattern(64),
                                                                          pattern(1024), pattern(1999))],
        "file_hash": [[h.hex(), NM.android_file_hash(h)] for h in (b"", b"abc", pattern(5000))],
        "chunk_hashes": {"size": NM.CHUNK * 2 + 77,
                         "sha256": sha(NM.android_chunk_hashes(pattern(NM.CHUNK * 2 + 77 + 32)))},
    }


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        write("media.json", {"java": java(), "obs": obs(), "mp4": mp4(), "image": image(), "video": video(Path(d))})
    write("mime.json", EXT_TO_MIME)
