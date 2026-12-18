"""Native media offline (no network): what is kept (download paths / headers / token parsing per
app evidence, local media crypto) and what is switched off (sending, unconfirmed previews,
Mac ?p= / DOWNLOAD_URL, automatic retries)."""
import base64
import json
import os
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.chrome.client import LineChromeClient  # noqa: E402  (read-only reference)
from src.native import media as NM  # noqa: E402


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


def test_crypto_matches_chrome_client():
    km = base64.b64encode(os.urandom(32)).decode()
    data = os.urandom(300_000)
    for video in (False, True):
        ours = NM.encrypt_media(data, km, video)
        theirs, _ = LineChromeClient.encrypt_media(data, km, video)
        assert ours == theirs
        assert NM.decrypt_media(ours, km, video) == data == LineChromeClient.decrypt_media(theirs, km, video)


def _talk_meta_parts(value):
    text = base64.b64decode(value).decode()
    return text, base64.b64decode(json.loads(text)["message"])


def test_talk_meta_mac():
    text, buf = _talk_meta_parts(NM.talk_meta("123", "mac"))
    # only field 4 (id), then STOP; no reactions list
    assert buf == b"\x0b\x00\x04" + struct.pack(">i", 3) + b"123" + b"\x00"
    assert text.startswith('{"message":"') and "\\/" not in text


def test_talk_meta_android():
    mid = "1234567890123456789"
    text, buf = _talk_meta_parts(NM.talk_meta(mid, "android"))
    want = (b"\x0b\x00\x04" + struct.pack(">i", len(mid)) + mid.encode()
            + b"\x0a\x00\x05" + b"\0" * 8 + b"\x0a\x00\x06" + b"\0" * 8
            + b"\x02\x00\x0e\x00" + b"\x03\x00\x13\x00"
            + b"\x0f\x00\x1b\x0c" + b"\0\0\0\0" + b"\x00")
    assert buf == want
    # org.json escapes "/" (numeric ids never produce "/" in the inner base64; "???" does)
    text, raw = _talk_meta_parts(NM.talk_meta("???", "android"))
    inner = base64.b64encode(raw).decode()
    assert "/" in inner and "\\/" in text and json.loads(text)["message"] == inner


def test_obs_token_parsing():
    assert NM.parse_obs_token("3600\x1eABC\x1fDEF") == (3600, "ABC\x1fDEF")   # no \x1f split
    assert NM.parse_obs_token("\x1eTOKEN") == (None, "TOKEN")
    assert NM.parse_obs_token("10\x1eA\x1eB") == (10, "A\x1eB")
    raises(RuntimeError, NM.parse_obs_token, "TOKEN-WITHOUT-SEPARATOR")
    raises(RuntimeError, NM.parse_obs_token, "100\x1e")
    raises(RuntimeError, NM.parse_obs_token, None)
    assert NM.android_token_lifetime(3600) == 3600 - 180
    assert NM.android_token_lifetime(100) == 70
    assert NM.android_token_lifetime(86400) == 86400 - 600


def test_paths():
    v1 = {"id": "42", "contentType": 1, "contentMetadata": {"OBS_POP": "b7",
          "MEDIA_CONTENT_INFO": '{"category":"original"}'}}
    # Mac flow 1 (no e2eeVersion / e2eeMark 2): /r/talk/m/{id}; image original "/original" only when
    # the content info says category original (0x101d21368); preview kind 50; never a query
    assert NM.media_path(v1, False, "mac") == "/r/talk/m/42/original"
    assert NM.media_path(v1, True, "mac") == "/r/talk/m/42/preview.267x339"
    obs_info = {**v1, "contentMetadata": {"OBS_CONTENT_INFO": '{"category":"x"}',
                                          "MEDIA_CONTENT_INFO": '{"category":"original"}'}}
    assert NM.media_path(obs_info, False, "mac") == "/r/talk/m/42"          # OBS_CONTENT_INFO first
    voice = {"id": "7", "contentType": 3, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "x", "SID": "ema",
                                                             "OID": "V1"}}
    assert NM.media_path(voice, False, "mac") == "/r/talk/ema/V1"
    # Android: thumbnail xi8.g.b(): /preview.500x500?q=70, &p= only with OBS_POP; the image viewer
    # (p80.y): cj8.b.a(url, null) → no ?p=
    assert NM.media_path(v1, False, "android") == "/r/talk/m/42"
    assert NM.media_path(v1, True, "android") == "/r/talk/m/42/preview.500x500?q=70&p=b7"
    no_pop = {"id": "42", "contentType": 1, "contentMetadata": {}}
    assert NM.media_path(no_pop, True, "android") == "/r/talk/m/42/preview.500x500?q=70"
    assert NM.media_path(no_pop, False, "android") == "/r/talk/m/42"
    f = {"id": "43", "contentType": 14, "contentMetadata": {}}
    assert NM.media_path(f, False, "android") == "/r/talk/m/43"
    # file download (jq5.e.d / fp5.c.b): cj8.b.a's result is discarded → never ?p=
    assert NM.media_path({**f, "contentMetadata": {"OBS_POP": "b7"}}, False, "android") == "/r/talk/m/43"
    assert NM.media_path(f, False, "mac") == "/r/talk/m/43"
    assert NM.media_path({**f, "contentMetadata": {"MEDIA_CONTENT_INFO": '{"category":"original"}'}},
                         False, "mac") == "/r/talk/m/43"                     # kind only for images
    for plat in ("mac", "android"):
        raises(NM.MediaUnsupported, NM.media_path, f, True, plat)
    raises(NM.MediaUnsupported, NM.media_path, {"id": "1", "contentType": 2, "contentMetadata": {}}, True, "mac")

    e2 = {"id": "42", "contentType": 1,
          "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "x", "SID": "emi", "OID": "abc", "OBS_POP": "b7"}}
    assert NM.media_path(e2, False, "android") == "/r/talk/emi/abc"
    assert NM.media_path(e2, True, "android") == "/r/talk/emi/abc/ud-preview"
    assert NM.media_path(e2, False, "mac") == "/r/talk/emi/abc"
    assert NM.media_path(e2, True, "mac") == "/r/talk/emi/abc__ud-preview"     # object, no suffix
    # E2EE originals get no "/original" even when the content info says so (kind not applied)
    e2o = {**e2, "contentMetadata": {**e2["contentMetadata"], "MEDIA_CONTENT_INFO": '{"category":"original"}'}}
    assert NM.media_path(e2o, False, "mac") == "/r/talk/emi/abc"
    # flow decided by e2eeVersion / e2eeMark == 2 only: a V1 E2EE message is fetched as /m/{id}
    assert NM.media_path({**e2, "contentMetadata": {**e2["contentMetadata"], "e2eeVersion": "1"}},
                         False, "mac") == "/r/talk/m/42"
    assert NM.media_path({"id": "5", "contentType": 1, "contentMetadata": {"e2eeMark": "2", "SID": "emi",
                                                                          "OID": "Q"}}, False, "mac") == "/r/talk/emi/Q"
    e2v = {**e2, "contentType": 2, "contentMetadata": {**e2["contentMetadata"], "SID": "emv"}}
    # videos build the same thumbnail request as images (p80.f0.a from ne8.g$v)
    assert NM.media_path(e2v, True, "android") == "/r/talk/emv/abc/ud-preview"
    assert NM.media_path({"id": "9", "contentType": 2, "contentMetadata": {"OBS_POP": "b7"}}, True,
                         "android") == "/r/talk/m/9/preview.500x500?q=70&p=b7"
    for ct in (3, 14):
        raises(NM.MediaUnsupported, NM.media_path, {"id": "9", "contentType": ct, "contentMetadata": {}}, True,
               "android")
    bad = {"id": "42", "contentType": 1, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "x"}}
    raises(ValueError, NM.media_path, bad, False, "android")
    raises(ValueError, NM.media_path, bad, False, "mac")
    e2v_mac = {**e2v, "contentMetadata": {**e2v["contentMetadata"]}}
    raises(NM.MediaUnsupported, NM.media_path, e2v_mac, True, "mac")       # video preview: off
    assert NM.media_path(e2v_mac, False, "mac") == "/r/talk/emv/abc"
    for path in (NM.media_path(v1, True, "mac"), NM.media_path(e2, True, "mac"), NM.media_path(voice, False, "mac")):
        assert "?" not in path


class NoFF:
    """Run as if ffmpeg / ffprobe were not installed."""

    def __enter__(self):
        self.orig, NM.mac_ff = NM.mac_ff, (lambda tool: None)

    def __exit__(self, *exc):
        NM.mac_ff = self.orig


class FakeResp:
    def __init__(self, status=200, headers=None, content=b""):
        self.status_code, self.headers, self.content = status, headers or {}, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHTTP:
    def __init__(self, responses):
        self.reqs, self.responses = [], list(responses)

    def request(self, method, url, headers=None, **kw):
        self.reqs.append((method, url, dict(headers or {}), kw))
        return self.responses.pop(0)


class Device:
    def __init__(self, name):
        self.name = name

    def media_headers(self):
        return {"user-agent": f"UA-{self.name}", "x-line-application": f"APP-{self.name}"}


class FakeClient:
    def __init__(self, platform="mac", token="3600\x1eENC\x1fTOKEN"):
        self.device, self.token, self.acquired = Device(platform), token, 0
        self.sent = []

    def acquire_encrypted_access_token(self, ft):
        assert ft == 2
        self.acquired += 1
        return self.token

    def send_message(self, *a, **kw):
        self.sent.append((a, kw))
        return {"id": "999"}

    def determine_media_message_flow(self, chat):
        raise AssertionError("determineMediaMessageFlow must not be called")


def test_send_disabled_mac_and_android_files():
    c, http = FakeClient("mac"), FakeHTTP([])
    m = NM.NativeMedia(c, http=http)
    e = raises(NM.MediaUnsupported, m.send, "u" + "b" * 32, _jpeg_bytes(), "a.jpg")
    assert "reqSeq" in str(e) and isinstance(e, NotImplementedError)        # an image, but no counter
    raises(NM.MediaUnsupported, m.send, "u" + "b" * 32, _jpeg_bytes(), "a.jpg", "original", True)
    raises(NM.MediaUnsupported, m.send, "u" + "b" * 32, b"x", "clip.mp4", "original", True)
    # Android: files (as_file) are off; an image without the local id counter is off too
    a = FakeClient("android")
    m = NM.NativeMedia(a, http=http)
    raises(NM.MediaUnsupported, m.send, "u" + "b" * 32, b"hello file", "a.txt", "original", True)
    raises(NM.MediaUnsupported, m.send, "u" + "b" * 32, _jpeg_bytes(), "a.jpg")
    assert not http.reqs and not c.sent and not a.sent and c.acquired == a.acquired == 0
    assert not hasattr(NM.NativeMedia, "upload") and not hasattr(NM.NativeMedia, "flow")


# ── Android flow V1 image upload ──

CHAT = "u" + "0123456789abcdef" * 2


def _jpeg_bytes(size=(300, 200), exif=None, color=(10, 200, 30)):
    import io
    from PIL import Image
    im = Image.new("RGB", size, color)
    b = io.BytesIO()
    if exif is None:
        im.save(b, "JPEG", quality=90)
    else:
        im.save(b, "JPEG", quality=90, exif=exif)
    return b.getvalue()


def _exif_with_private_tags(orientation=6):
    from PIL import Image
    ex = Image.new("RGB", (1, 1)).getexif()
    ex[0x0112] = orientation
    ex[0x0132] = "2024:01:02 03:04:05"
    ex[0x010F] = "Canon"
    ex.get_ifd(0x8825).update({1: "N", 2: (25.0, 2.0, 3.0), 3: "E", 4: (121.0, 30.0, 1.0)})
    ex.get_ifd(0x8769).update({0x9003: "2024:01:02 03:04:05", 0x9291: "123", 0x829A: (1, 100)})
    return ex.tobytes()


class AndroidDevice(Device):
    def headers(self):
        return {"x-lal": "zh-Hant_TW"}


class AndroidClient(FakeClient):
    def __init__(self, token="3600\x1eENC", first_id=41):
        super().__init__("android", token)
        self.device = AndroidDevice("android")
        self.ids = first_id

    def next_local_message_id(self):
        self.ids += 1
        return self.ids


class RawHTTP:
    """Keeps the header list as passed (order matters) and the body."""

    def __init__(self, responses):
        self.reqs, self.responses = [], list(responses)

    def request(self, method, url, headers=None, content=None, **kw):
        self.reqs.append((method, url, list(headers or []), content))
        return self.responses.pop(0)


def test_java_hash_and_hashmap_order():
    assert NM.java_string_hash("hello") == 99162322
    assert NM.java_string_hash("polygenelubricants") == -2 ** 31
    assert NM.java_string_hash("ver") == 116643
    keys = ["ver", "userid", "name", "lang", "cat", "quality", "type", "tomid", "oid", "reqseq", "range"]
    # expected orders printed by java.util.HashMap (OpenJDK) for the same puts
    assert NM.java_hashmap_order(keys) == ["ver", "cat", "name", "range", "tomid", "oid", "lang", "type",
                                           "userid", "reqseq", "quality"]
    keys = ["ver", "userid", "name", "lang", "cat", "type", "tomid", "oid", "reqseq", "range", "duration",
            "attr", "x1", "x2"]                                     # 14 keys: resized to 32 buckets
    assert NM.java_hashmap_order(keys) == ["ver", "range", "oid", "type", "userid", "reqseq", "duration", "cat",
                                           "name", "x1", "x2", "tomid", "lang", "attr"]


def test_android_v1_params_json():
    p = NM.android_obs_params(NM.android_v1_image_params("42", CHAT, 42, 70, False, 1234))
    assert p == ('{"ver":"1.0","name":"42","range":"bytes 0-1233\\/1234","tomid":"%s","oid":"reqseq",'
                 '"type":"IMAGE","reqseq":"42","quality":"70"}' % CHAT)
    p = NM.android_obs_params(NM.android_v1_image_params("42.original", CHAT, 42, 70, True, 10))
    assert p == ('{"ver":"1.0","cat":"original","name":"42.original","range":"bytes 0-9\\/10","tomid":"%s",'
                 '"oid":"reqseq","type":"IMAGE","reqseq":"42","quality":"70"}' % CHAT)
    assert json.loads(p)["range"] == "bytes 0-9/10"
    assert NM.android_content_type("42", "IMAGE") == NM.android_content_type("42.original", "IMAGE") == "image/jpeg"


def test_android_v1_upload_request():
    c = AndroidClient()
    http = RawHTTP([FakeResp(201, {"X-Obs-Oid": "900001", "x-obs-hash": "h"})])
    m = NM.NativeMedia(c, http=http)
    res = m.send(CHAT, _jpeg_bytes(), "photo.jpg", "standard")
    assert res["id"] == "900001" and res["flow"] == 1 and res["content_type"] == 1 and res["name"] == "42"
    assert len(http.reqs) == 1 and c.acquired == 1 and not c.sent      # no sendMessage
    method, url, headers, body = http.reqs[0]
    assert method == "POST" and url == "https://obs.line-apps.com/r/talk/m/reqseq"
    assert [k for k, _ in headers] == ["x-obs-params", "content-type", "accept", "connection", "cache-control",
                                       "x-lal", "x-line-access", "x-line-application", "user-agent"]
    h = dict(headers)
    params = base64.b64decode(h["x-obs-params"]).decode()
    assert params == NM.android_obs_params(NM.android_v1_image_params("42", CHAT, 42, 70, False, len(body)))
    assert json.loads(params) == {"ver": "1.0", "name": "42", "range": f"bytes 0-{len(body) - 1}/{len(body)}",
                                  "tomid": CHAT, "oid": "reqseq", "type": "IMAGE", "reqseq": "42",
                                  "quality": "70"}
    assert h["content-type"] == "image/jpeg" and h["accept"] == "*/*" and h["connection"] == "keep-alive"
    assert h["cache-control"] == "no-cache" and h["x-lal"] == "zh-Hant_TW" and h["x-line-access"] == "ENC"
    assert h["x-line-application"] == "APP-android" and h["user-agent"] == "UA-android"
    assert not any(k.lower() in ("x-talk-meta", "x-line-mid", "accept-encoding") for k in h)
    assert body[:2] == b"\xff\xd8" and b"Exif" not in body                # re-encoded JPEG, no EXIF


def test_android_v1_upload_original_and_wire_bytes():
    import httpx
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, headers={"x-obs-oid": "777"})
    http = httpx.Client(transport=httpx.MockTransport(handler), http2=False)
    for name in list(http.headers.keys()):
        http.headers.pop(name, None)
    c = AndroidClient(first_id=6)
    data = _jpeg_bytes(exif=_exif_with_private_tags())
    res = NM.NativeMedia(c, http=http).send(CHAT, data, "photo.jpg", "original")
    assert res["id"] == "777" and res["name"] == "7.original"
    req = seen[0]
    names = [k.decode().lower() for k, _ in req.headers.raw]
    assert names == ["host", "x-obs-params", "content-type", "accept", "connection", "cache-control", "x-lal",
                     "x-line-access", "x-line-application", "user-agent", "content-length"]
    body = req.content
    assert len(body) == len(data) and req.headers["content-length"] == str(len(data))
    params = json.loads(base64.b64decode(req.headers["x-obs-params"]))
    assert params["cat"] == "original" and params["name"] == "7.original" and params["reqseq"] == "7"
    assert b"2024:01:02" not in body and b"Canon" in body                 # dates / GPS cleared, Make kept


def test_android_v1_upload_401_retry_and_errors():
    c = AndroidClient(token="3600\x1eT1")
    http = RawHTTP([FakeResp(401), FakeResp(200, {"x-obs-oid": "5"})])
    m = NM.NativeMedia(c, http=http)
    assert m.send(CHAT, _jpeg_bytes(), "a.jpg", "standard")["id"] == "5"
    assert len(http.reqs) == 2 and c.acquired == 2                         # token dropped, fetched again
    assert http.reqs[0][3] == http.reqs[1][3] and http.reqs[0][2] == http.reqs[1][2]
    # 401 twice → error; 500 → no retry; 200 without x-obs-oid → error
    for responses, exc, n in (([FakeResp(401), FakeResp(401)], PermissionError, 2),
                              ([FakeResp(500)], RuntimeError, 1),
                              ([FakeResp(200, {})], RuntimeError, 1)):
        http = RawHTTP(responses)
        raises(exc, NM.NativeMedia(AndroidClient(), http=http).send, CHAT, _jpeg_bytes(), "a.jpg", "standard")
        assert len(http.reqs) == n
    # bad chat id / empty data / not an image: nothing is sent, no id is used
    c, http = AndroidClient(), RawHTTP([])
    m = NM.NativeMedia(c, http=http)
    raises(NM.MediaUnsupported, m.send, "s" + "1" * 32, _jpeg_bytes(), "a.jpg")
    raises(ValueError, m.send, CHAT, b"", "a.jpg")
    raises(NM.MediaUnsupported, m.send, CHAT, b"not an image", "a.jpg")   # not an image: send as a file
    assert not http.reqs and c.ids == 41 and c.acquired == 0


def test_android_standard_image_size_rotation_exif():
    import io
    from PIL import Image
    data = _jpeg_bytes((3000, 2000), exif=_exif_with_private_tags(orientation=6))
    out = NM.android_standard_image(data)
    im = Image.open(io.BytesIO(out))
    assert im.format == "JPEG" and im.size == (1045, 1567)                # 1567x1045, rotated 90°
    assert not im.getexif() and b"Exif" not in out
    assert NM.android_scaled_size(4032, 3024, 1280 * 1280) == (1477, 1108)
    assert NM.android_scaled_size(1000, 800, 1280 * 1280) == (1000, 800)
    assert NM.android_sample_size(8000, 6000, 1280 * 1280 * 4) == 4
    assert NM.android_sample_size(3000, 2000, 1280 * 1280 * 4) == 1
    small = Image.open(io.BytesIO(NM.android_standard_image(_jpeg_bytes((640, 480)))))
    assert small.size == (640, 480)


def test_android_original_exif_strip():
    import io
    from PIL import Image
    data = _jpeg_bytes(exif=_exif_with_private_tags())
    out = NM.android_original_image(data)
    assert len(out) == len(data)                                          # nothing moved
    ex = Image.open(io.BytesIO(out)).getexif()
    assert 0x0132 not in ex and 0x8825 not in ex and ex.get(0x010F) == "Canon" and ex.get(0x0112) == 6
    sub = ex.get_ifd(0x8769)
    assert 0x9003 not in sub and 0x9291 not in sub and 0x829A in sub
    a, b = Image.open(io.BytesIO(data)), Image.open(io.BytesIO(out))
    assert a.tobytes() == b.tobytes()                                     # pixels untouched
    # PNG without eXIf / GIF / BMP: copied as they are; WebP: re-encoded as JPEG
    for fmt in ("PNG", "GIF", "BMP"):
        buf = io.BytesIO()
        Image.new("RGB", (20, 10), (1, 2, 3)).save(buf, fmt)
        assert NM.android_original_image(buf.getvalue()) == buf.getvalue()
    buf = io.BytesIO()
    Image.new("RGB", (20, 10), (1, 2, 3)).save(buf, "WEBP")
    assert NM.android_original_image(buf.getvalue())[:2] == b"\xff\xd8"


def test_download_e2ee_mac():
    km = base64.b64encode(os.urandom(32)).decode()
    blob = NM.encrypt_media(b"picture", km)
    c = FakeClient("mac")
    http = FakeHTTP([FakeResp(200, {"content-type": "application/octet-stream"}, blob)])
    m = NM.NativeMedia(c, http=http)
    img = {"id": "776", "contentType": 1,
           "contentMetadata": {"e2eeVersion": "2", "ENC_KM": km, "SID": "emi", "OID": "O0"}}
    msg = {"id": "777", "contentType": 3,
           "contentMetadata": {"e2eeVersion": "2", "ENC_KM": km, "SID": "ema", "OID": "O1", "OBS_POP": "b7"}}
    res = m.download(msg)
    assert res["data"] == b"picture" and res["encrypted"]
    method, url, headers, _ = http.reqs[0]
    assert method == "GET" and url == "https://obs.line-apps.com/r/talk/ema/O1"
    assert headers == {"user-agent": "UA-mac", "x-line-application": "APP-mac",
                       "x-line-access": "ENC\x1fTOKEN", "connection": "Keep-Alive",
                       "x-talk-meta": NM.talk_meta("777", "mac"), "accept-encoding": "gzip, deflate"}
    # cached: no second request; there is no audio preview download on Mac
    assert m.download(msg)["cached"] and len(http.reqs) == 1
    raises(NM.MediaUnsupported, m.download, msg, True)
    assert len(http.reqs) == 1
    # E2EE image: original and __ud-preview, both decrypted with the same key, X-Talk-Meta each
    thumb = NM.encrypt_media(b"thumb", km)
    http.responses += [FakeResp(200, {}, blob), FakeResp(200, {}, thumb)]
    assert m.download(img)["data"] == b"picture"
    assert m.download(img, True)["data"] == b"thumb"
    assert [r[1] for r in http.reqs[1:]] == ["https://obs.line-apps.com/r/talk/emi/O0",
                                             "https://obs.line-apps.com/r/talk/emi/O0__ud-preview"]
    assert all(r[2]["x-talk-meta"] == NM.talk_meta("776", "mac") for r in http.reqs[1:])
    # still encrypted / no key: refused before any request
    raises(ValueError, m.download, {"id": "1", "contentType": 1, "contentMetadata": {
        "e2eeVersion": "2", "SID": "emi", "OID": "Z"}})
    assert len(http.reqs) == 3


class MacDevice(Device):
    def headers(self):
        return {"x-lal": "zh-Hant_TW", "content-type": "application/x-thrift"}


def test_download_mac_flow1_and_video():
    c = FakeClient("mac")
    c.device = MacDevice("mac")
    km = base64.b64encode(os.urandom(32)).decode()
    vid = os.urandom(300_000)
    http = FakeHTTP([FakeResp(200, {"content-type": "image/jpeg"}, b"orig"),
                     FakeResp(200, {}, b"small"),
                     FakeResp(200, {}, b"file-bytes"),
                     FakeResp(200, {}, NM.encrypt_media(vid, km, True)),
                     FakeResp(404)])
    m = NM.NativeMedia(c, http=http)
    img = {"id": "61", "contentType": 1, "contentMetadata": {"MEDIA_CONTENT_INFO": '{"category":"original"}',
                                                            "OBS_POP": "b7"}}
    res = m.download(img)
    assert res["data"] == b"orig" and not res["encrypted"]
    method, url, headers, _ = http.reqs[0]
    assert method == "GET" and url == "https://obs.line-apps.com/r/talk/m/61/original"
    # flow 1: no X-Talk-Meta; global x-lal from the device headers; nothing else
    assert headers == {"connection": "Keep-Alive", "x-line-access": "ENC\x1fTOKEN",
                       "user-agent": "UA-mac", "x-line-application": "APP-mac", "x-lal": "zh-Hant_TW",
                       "accept-encoding": "gzip, deflate"}
    assert list(headers)[:3] == ["connection", "x-line-access", "user-agent"]
    assert m.download(img, True)["data"] == b"small"
    assert http.reqs[1][1] == "https://obs.line-apps.com/r/talk/m/61/preview.267x339"
    f = {"id": "62", "contentType": 14, "contentMetadata": {"FILE_NAME": "a.pdf", "FILE_SIZE": "10"}}
    assert m.download(f)["data"] == b"file-bytes" and http.reqs[2][1] == "https://obs.line-apps.com/r/talk/m/62"
    v = {"id": "63", "contentType": 2, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": km, "SID": "emv",
                                                          "OID": "VV"}}
    assert m.download(v)["data"] == vid                    # chunk-hash HMAC for the emv original
    assert list(http.reqs[3][2])[0] == "x-talk-meta"
    raises(NM.MediaUnsupported, m.download, v, True)       # no video preview download on Mac
    raises(FileNotFoundError, m.download, {"id": "64", "contentType": 3, "contentMetadata": {}})
    assert http.reqs[4][1] == "https://obs.line-apps.com/r/talk/m/64" and len(http.reqs) == 5
    assert c.acquired == 1 and not c.sent


def test_download_v1_android_and_token_lifetime():
    c = FakeClient("android", token="100\x1eTOK")
    http = FakeHTTP([FakeResp(200, {"content-type": "image/jpeg"}, b"jpg"),
                     FakeResp(200, {}, b"jpg2")])
    m = NM.NativeMedia(c, http=http)
    msg = {"id": "55", "contentType": 1, "contentMetadata": {"OBS_POP": "b7"}}
    assert m.download(msg)["data"] == b"jpg"
    _, url, headers, _ = http.reqs[0]
    assert url == "https://obs.line-apps.com/r/talk/m/55"                 # image viewer: no ?p= (p80.y)
    assert headers == {"user-agent": "UA-android", "x-line-application": "APP-android", "x-line-access": "TOK"}
    assert m._token_expires is not None and c.acquired == 1
    m._token_expires = 0                                   # past ttl - clamp(ttl/20, 30, 600)
    assert m.download(msg, preview=True)["data"] == b"jpg2"
    assert c.acquired == 2 and http.reqs[1][1] == "https://obs.line-apps.com/r/talk/m/55/preview.500x500?q=70&p=b7"


def test_mac_token_kept_until_401_and_no_retry():
    km = base64.b64encode(os.urandom(32)).decode()
    c = FakeClient("mac")                                  # "3600\x1e…": not an epoch → kept until 401
    http = FakeHTTP([FakeResp(401), FakeResp(500), FakeResp(200, {}, NM.encrypt_media(b"ok", km))])
    m = NM.NativeMedia(c, http=http)
    msg = {"id": "9", "contentType": 3, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": km, "SID": "ema",
                                                           "OID": "V"}}
    raises(PermissionError, m.download, msg)
    assert len(http.reqs) == 1 and not m._mac_tokens
    raises(RuntimeError, m.download, msg)                  # 500: raised, not retried
    assert len(http.reqs) == 2 and c.acquired == 2
    assert m.download(msg)["data"] == b"ok" and c.acquired == 2


def test_mac_obs_token_cache_by_expiry_and_failure_delay():
    import time as _t
    c = FakeClient("mac", token=f"{int(_t.time()) + 3600}\x1eTOK")
    m = NM.NativeMedia(c, http=FakeHTTP([]))
    assert m._obs_token() == m._obs_token() == "TOK" and c.acquired == 1      # cached until expiry
    m._mac_tokens[2] = ("TOK", _t.time() - 1)                                  # server time past expiry
    assert m._obs_token() == "TOK" and c.acquired == 2
    c.token = "garbage"
    m._mac_tokens.clear()
    raises(RuntimeError, m._obs_token)                                         # acquire failed
    raises(RuntimeError, m._obs_token)                                         # refused locally (≤ 1 s)
    assert c.acquired == 3


def test_mac_download_url_override():
    km = base64.b64encode(os.urandom(32)).decode()
    c = FakeClient("mac")
    http = FakeHTTP([FakeResp(200, {}, b"ext"), FakeResp(200, {}, NM.encrypt_media(b"pv", km))])
    m = NM.NativeMedia(c, http=http)
    msg = {"id": "1", "contentType": 1, "contentMetadata": {"DOWNLOAD_URL": "https://example.com/a.jpg"}}
    assert m.download(msg)["data"] == b"ext"
    assert http.reqs[0][1] == "https://example.com/a.jpg"
    assert "x-line-access" not in http.reqs[0][2] and c.acquired == 0          # not an OBS URL
    e = {"id": "2", "contentType": 1, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": km, "SID": "emi",
                                                         "OID": "O", "PREVIEW_URL": "https://obs.line-apps.com/x/y"}}
    assert m.download(e, True)["data"] == b"pv"
    assert http.reqs[1][1] == "https://obs.line-apps.com/x/y"
    assert http.reqs[1][2]["x-line-access"] and http.reqs[1][2]["x-talk-meta"] == NM.talk_meta("2", "mac")


class FlowClient(FakeClient):
    def __init__(self, cmap, answers):
        super().__init__("mac")
        self.cmap, self.answers, self.asked = cmap, list(answers), []
        import tempfile
        self._dir = tempfile.mkdtemp()

    def cache_path(self):
        from src.native import sync_cache
        p = Path(self._dir) / "cache.json"
        sync_cache.save(p, {"configurations": {"configMap": self.cmap}})
        return p

    def determine_media_message_flow(self, chat):
        self.asked.append(chat)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_mac_media_message_flow():
    chat = "c" + "1" * 32
    # flag missing / not "Y": flow 1 without any request
    c = FlowClient({}, [])
    m = NM.NativeMedia(c, http=FakeHTTP([]))
    assert m.mac_media_message_flow(chat, 1) == 1 and not c.asked
    c = FlowClient({"function.media.message.flow.v2.image": "y", "function.media.message.flow.v2.file": "N"},
                   [{"flowMap": {1: 2, 14: 2}, "cacheTtlMillis": 60_000}, {"flowMap": {}, "cacheTtlMillis": 1}])
    m = NM.NativeMedia(c, http=FakeHTTP([]))
    assert m.mac_media_message_flow(chat, 14) == 1 and not c.asked          # file flag "N"
    assert m.mac_media_message_flow(chat, 1) == 2 and c.asked == [chat]     # strcasecmp "Y"
    assert m.mac_media_message_flow(chat, 1) == 2 and len(c.asked) == 1     # cached until expiry
    m._mac_flows[chat] = (int(__import__("time").time() * 1000) - 1, {"1": 2})
    assert m.mac_media_message_flow(chat, 1) == 1 and len(c.asked) == 2     # expired → asked again
    c.answers.append(RuntimeError("boom"))
    m._mac_flows.clear()
    raises(NM.MediaFlowFailed, m.mac_media_message_flow, chat, 1)           # no fallback to 1
    raises(NM.MediaUnsupported, m.mac_media_message_flow, "s" + "1" * 32, 1)
    assert m.mac_media_message_flow(chat, 2) == 1                           # video flag absent


class SendFlowClient(FlowClient):
    def __init__(self, cmap, answers):
        super().__init__(cmap, answers)
        self.seqs = iter(range(41, 100))

    def _send_message_seq(self):
        return next(self.seqs)


def test_mac_send_file_flow1():
    chat = "u" + "a" * 32
    c = SendFlowClient({}, [])
    c.device = MacDevice("mac")
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "MSGID1", "x-line-message-gid": "G"})])
    m = NM.NativeMedia(c, http=http)
    res = m.send(chat, b"%PDF-1.4 data", "/Users/x/Docs/報告.pdf")
    assert res["id"] == "MSGID1" and res["flow"] == 1 and res["content_type"] == 14 and res["reqseq"] == 41
    assert not c.asked and not c.sent                       # no flow query (flag off), no sendMessage
    method, url, headers, kw = http.reqs[0]
    assert method == "POST" and url == "https://obs.line-apps.com/r/talk/m/reqseq"
    assert list(headers) == ["x-line-mid", "x-line-access", "connection", "content-type", "user-agent",
                             "x-line-application", "x-lal", "accept-encoding"]
    assert headers["x-line-mid"] == "" and headers["x-line-access"] == "ENC\x1fTOKEN"
    assert headers["content-type"] == "multipart/form-data; boundary=------b122508--"
    assert headers["accept-encoding"] == "gzip, deflate" and "x-talk-meta" not in headers
    params = '{"type":"file","ver":"2.0","name":"報告.pdf","oid":"reqseq","reqseq":"41","tomid":"%s"}' % chat
    assert kw["content"] == (b"--------b122508--\r\nContent-Disposition: form-data; name=\"params\"\r\n\r\n"
                             + params.encode() + b"\r\n--------b122508--\r\n"
                             + 'Content-Disposition: form-data; name="file"; filename="報告.pdf"'.encode()
                             + b"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4 data\r\n"
                             + b"--------b122508----\r\n")
    # NFC name, octet-stream for unknown extensions
    assert NM.mac_upload_name("cafe\u0301.xyz") == "caf\u00e9.xyz" and NM.mac_mime("a.xyz") == "application/octet-stream"
    assert NM.mac_upload_name('a"b.txt') == 'a"b.txt'
    assert NM.mac_json_string('a"b\\c/d\t中') == '"a\\"b\\\\c/d\\t中"'
    assert NM.mac_file_params_json('q"x', 1, "u1").startswith('{"type":"file","ver":"2.0","name":"q\\"x"')
    raises(NM.MediaUnsupported, NM.mac_upload_name, "a\x01b.txt")
    # failures: non-201 raises, 401 drops the token; nothing retried
    http.responses += [FakeResp(200, {"x-obs-oid": "X"}), FakeResp(401)]
    raises(RuntimeError, m.send, chat, b"x", "a.txt")
    raises(PermissionError, m.send, chat, b"x", "a.txt")
    assert len(http.reqs) == 3 and not m._mac_tokens


def test_mac_send_file_flow2_needs_flow_answer():
    chat = "c" + "b" * 32
    c2 = SendFlowClient({"function.media.message.flow.v2.file": "Y"}, [RuntimeError("down")])
    http = FakeHTTP([])
    raises(NM.MediaFlowFailed, NM.NativeMedia(c2, http=http).send, chat, b"x", "a.txt")
    assert not http.reqs


def test_download_url_override():
    msg = {"id": "1", "contentType": 1, "contentMetadata": {"DOWNLOAD_URL": "https://example.com/a.jpg"}}
    http = FakeHTTP([FakeResp(200, {}, b"x"), FakeResp(200, {}, b"y")])
    c = FakeClient("android")
    m = NM.NativeMedia(c, http=http)
    assert m.download(msg)["data"] == b"x"
    assert http.reqs[0][2] == {"user-agent": "UA-android"} and c.acquired == 0
    obs = {"id": "2", "contentType": 1, "contentMetadata": {"DOWNLOAD_URL": "https://obs.line-apps.com/r/x/y"}}
    assert m.download(obs)["data"] == b"y"
    assert http.reqs[1][2] == {"user-agent": "UA-android", "x-line-application": "APP-android",
                               "x-line-access": "ENC\x1fTOKEN"}


# ── Android flow V2 (E2EE OBS) image upload ──

class V2Client(AndroidClient):
    """AndroidClient stand-in that chose flow V2 and records the final sendMessage."""

    def __init__(self, flow=2, refusal=None, flow_error=None, **kw):
        super().__init__(**kw)
        self.flow, self.refusal, self.flow_error, self.flows_asked = flow, refusal, flow_error, []

    def media_message_flow(self, chat, ct):
        self.flows_asked.append((chat, ct))
        if self.flow_error:
            raise self.flow_error
        return self.flow

    def v2_media_refusal(self, chat, ct):
        self.refusals_asked = getattr(self, "refusals_asked", []) + [(chat, ct)]
        return self.refusal

    def send_mute_metadata(self):
        return {"NOTIFICATION_DISABLED": "null"}

    whitelist = ""

    def file_extension_whitelist(self):
        return self.whitelist

    def send_message(self, to, text=None, **kw):
        self.sent.append((to, text, kw))
        meta = dict(kw["metadata"])
        meta.pop("ENC_KM")
        return {"id": "8000", "createdTime": 1700000000009, "contentMetadata": {**meta, "e2eeVersion": "2"}}


def test_android_v2_params_order():
    p = NM.android_obs_params(NM.android_v2_params("42", 1032))
    # HashMap puts: ver, ver, userid, name, lang, cat, type, tomid, oid, range (16 buckets); nulls dropped
    assert p == '{"ver":"2.0","name":"42","range":"bytes 0-1031\\/1032","type":"FILE"}'
    assert json.loads(p) == {"ver": "2.0", "name": "42", "type": "FILE", "range": "bytes 0-1031/1032"}
    assert NM.android_content_type("42.thumb", "FILE") == NM.android_content_type("42", "FILE") == ""
    import re
    assert re.fullmatch(r"reqid-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", NM.android_v2_reqid())


def test_android_thumbnail():
    import io
    from PIL import Image
    data = _jpeg_bytes((3000, 2000), exif=_exif_with_private_tags(orientation=6))
    th = NM.android_thumbnail(data)
    im = Image.open(io.BytesIO(th))
    assert im.format == "JPEG" and im.width * im.height <= 250000 and im.height > im.width   # rotated 90°
    assert b"Exif" not in th and b"Canon" not in th
    # transparency → white (drawColor(-1)), not black as in the standard image
    rgba = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
    b = io.BytesIO()
    rgba.save(b, "PNG")
    px = Image.open(io.BytesIO(NM.android_thumbnail(b.getvalue()))).convert("RGB").getpixel((5, 5))
    assert min(px) > 240, px
    small = Image.open(io.BytesIO(NM.android_thumbnail(_jpeg_bytes((300, 200)))))
    assert small.size == (300, 200)                                           # under the budget: kept


def test_android_v2_upload_and_message():
    import io
    from PIL import Image
    c = V2Client(first_id=41)
    http = RawHTTP([FakeResp(201, {"X-Obs-Oid": "OID123"}), FakeResp(200, {})])
    m = NM.NativeMedia(c, http=http)
    res = m.send(CHAT, _jpeg_bytes((2000, 1500)), "photo.jpg", "standard")
    assert c.flows_asked == [(CHAT, 1)] and res["flow"] == 2 and res["id"] == "8000" and res["oid"] == "OID123"
    assert len(http.reqs) == 2 and c.acquired == 1
    (m1, u1, h1, b1), (m2, u2, h2, b2) = http.reqs
    assert m1 == m2 == "POST"
    import re
    assert re.fullmatch(r"https://obs\.line-apps\.com/r/talk/emi/reqid-[0-9a-f-]{36}", u1), u1
    assert u2 == "https://obs.line-apps.com/r/talk/emi/OID123__ud-preview"
    order = ["x-obs-params", "content-type", "accept", "connection", "cache-control", "x-lal", "x-line-access",
             "x-line-application", "user-agent"]
    assert [k for k, _ in h1] == order and [k for k, _ in h2] == order
    for h, name, body in ((dict(h1), "42", b1), (dict(h2), "42.thumb", b2)):
        assert h["content-type"] == "" and h["accept"] == "*/*" and h["x-line-access"] == "ENC"
        params = base64.b64decode(h["x-obs-params"]).decode()
        assert params == NM.android_obs_params(NM.android_v2_params(name, len(body)))
        assert json.loads(params) == {"ver": "2.0", "name": name, "type": "FILE",
                                      "range": f"bytes 0-{len(body) - 1}/{len(body)}"}
    to, text, kw = c.sent[0]
    meta = kw["metadata"]
    assert to == CHAT and text is None and kw["content_type"] == 1 and kw["require_encrypted"] is True
    assert kw["seq"] == res["local_id"] == 42                       # kk8.e4: seq = the local id (upload name)
    assert list(meta) == ["NOTIFICATION_DISABLED", "ENC_KM", "OID", "SID", "FILE_SIZE"]
    assert meta["NOTIFICATION_DISABLED"] == "null"                  # jk8.m1.a(): String.valueOf(null)
    assert meta["OID"] == "OID123" and meta["SID"] == "emi" and len(base64.b64decode(meta["ENC_KM"])) == 32
    plain = NM.decrypt_media(b1, meta["ENC_KM"])
    assert meta["FILE_SIZE"] == str(len(plain)) and len(b1) == len(plain) + 32
    std = Image.open(io.BytesIO(plain))
    assert std.width * std.height <= 1280 * 1280
    thumb = Image.open(io.BytesIO(NM.decrypt_media(b2, meta["ENC_KM"])))      # same key for the preview
    assert thumb.width * thumb.height <= 250000
    assert "MEDIA_CONTENT_INFO" not in meta and "FILE_NAME" not in meta and "ENC_KM" not in res["contentMetadata"]
    assert not any(k.lower() in ("x-talk-meta", "x-line-mid") for k, _ in h1 + h2)


def test_android_v2_original_media_content_info():
    c = V2Client(first_id=6)
    http = RawHTTP([FakeResp(200, {"x-obs-oid": "O7"}), FakeResp(200, {})])
    data = _jpeg_bytes((300, 200), exif=_exif_with_private_tags(orientation=6))
    NM.NativeMedia(c, http=http).send(CHAT, data, "photo.jpg", "original")
    meta = c.sent[0][2]["metadata"]
    assert list(meta) == ["NOTIFICATION_DISABLED", "MEDIA_CONTENT_INFO", "ENC_KM", "OID", "SID", "FILE_SIZE"]
    stored = NM.decrypt_media(http.reqs[0][3], meta["ENC_KM"])
    assert meta["MEDIA_CONTENT_INFO"] == ('{"category":"original","fileSize":%d,"extension":"jpg","width":200,'
                                          '"height":300}' % len(stored))       # orientation 6: swapped
    assert json.loads(base64.b64decode(dict(http.reqs[0][2])["x-obs-params"]))["name"] == "7.original"
    assert json.loads(base64.b64decode(dict(http.reqs[1][2])["x-obs-params"]))["name"] == "7.thumb"


def test_android_v2_refusals_and_errors():
    # E2EE off / negotiation refuses: nothing uploaded, no message
    c, http = V2Client(refusal="E2EE is off for this account"), RawHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, _jpeg_bytes(), "a.jpg", "standard")
    assert "ENC_KM" in str(e) and not http.reqs and not c.sent and c.acquired == 0
    # determineMediaMessageFlow failed: the message fails, no V1 upload
    c, http = V2Client(flow_error=RuntimeError("flow query failed")), RawHTTP([])
    raises(RuntimeError, NM.NativeMedia(c, http=http).send, CHAT, _jpeg_bytes(), "a.jpg", "standard")
    assert not http.reqs and not c.sent
    # no x-obs-oid on the main upload: stop (no preview, no message)
    c, http = V2Client(), RawHTTP([FakeResp(200, {})])
    raises(RuntimeError, NM.NativeMedia(c, http=http).send, CHAT, _jpeg_bytes(), "a.jpg", "standard")
    assert len(http.reqs) == 1 and not c.sent
    # 401 on the preview: new token, once more (h51.m.c()); 500 on the preview: fails, no message
    c, http = V2Client(), RawHTTP([FakeResp(200, {"x-obs-oid": "O"}), FakeResp(401), FakeResp(201, {})])
    NM.NativeMedia(c, http=http).send(CHAT, _jpeg_bytes(), "a.jpg", "standard")
    assert len(http.reqs) == 3 and c.acquired == 2 and http.reqs[1][3] == http.reqs[2][3] and len(c.sent) == 1
    c, http = V2Client(), RawHTTP([FakeResp(200, {"x-obs-oid": "O"}), FakeResp(500)])
    raises(RuntimeError, NM.NativeMedia(c, http=http).send, CHAT, _jpeg_bytes(), "a.jpg", "standard")
    assert len(http.reqs) == 2 and not c.sent
    # flow V1 chosen: the V1 upload, no sendMessage
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "900"})])
    assert NM.NativeMedia(c, http=http).send(CHAT, _jpeg_bytes(), "a.jpg", "standard")["flow"] == 1
    assert http.reqs[0][1].endswith("/r/talk/m/reqseq") and not c.sent


def test_android_v2_e2ee_plaintext():
    """mk8.a for IMAGE: body {"keyMaterial": ENC_KM} only (org.json: "/" → "\\/"), ENC_KM removed,
    OID / SID / FILE_SIZE kept, e2eeVersion added, no contentType / e2eeMark (Android)."""
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_native_e2ee_offline as TE
    from src.native import e2ee as E
    with tempfile.TemporaryDirectory() as d:
        accts = {m: TE._account(m, kid, Path(d)) for m, kid in ((TE.ME, 11), (TE.PEER, 22))}
        pubs = {m: (a[0], a[2]) for m, a in accts.items()}

        class AndroidE2EEClient(TE.FakeClient):
            platform = "android"

            def negotiate_e2ee_public_key(self, mid):
                return {**super().negotiate_e2ee_public_key(mid), "allowedTypes": [0, 1, 15]}
        from src.native import config as NC
        NC.E2EE_KEYS_FILE = Path(d) / "keys.json"
        me = E.NativeE2EE(AndroidE2EEClient(TE.ME, accts, pubs))
        seen = []
        real = E.encrypt_v2
        E.encrypt_v2 = lambda shared, pt, aad, seq: (seen.append(pt), real(shared, pt, aad, seq))[1]
        try:
            km = "ab/cd+ef" + "A" * 36
            msg = {"from": TE.ME, "to": TE.PEER, "contentType": 1, "hasContent": True,
                   "contentMetadata": {"ENC_KM": km, "OID": "O1", "SID": "emi", "FILE_SIZE": "10"}}
            enc = me.encrypt_message(msg)
        finally:
            E.encrypt_v2 = real
        assert seen == [b'{"keyMaterial":"ab\\/cd+ef' + b"A" * 36 + b'"}']
        assert enc["contentMetadata"] == {"OID": "O1", "SID": "emi", "FILE_SIZE": "10", "e2eeVersion": "2"}
        assert list(enc["contentMetadata"]) == ["OID", "SID", "FILE_SIZE", "e2eeVersion"]


# ── Android files (flow V2) ──

def test_android_file_helpers():
    assert NM.android_file_extension("a.tar.GZ") == "gz" and NM.android_file_extension("README") == ""
    assert NM.android_file_extension("x.") == ""
    assert NM.android_file_whitelist_allows("README", "") and not NM.android_file_whitelist_allows("a.pdf", "")
    assert NM.android_file_whitelist_allows("a.PDF", "pdf,docx") and not NM.android_file_whitelist_allows("a.pdf", "PDF")
    assert not NM.android_file_whitelist_allows("a.pdf", " pdf")                 # not trimmed
    assert not NM.android_file_whitelist_allows("README", "pdf", square=True)    # "" only for non-Square
    # flow V1 params (documented, refused because of the MimeTypeMap content-type)
    p = NM.android_obs_params(NM.android_v1_file_params("a b.pdf", CHAT, 7, 10))
    assert json.loads(p) == {"ver": "1.0", "name": "a b.pdf", "type": "FILE", "tomid": CHAT, "oid": "reqseq",
                             "reqseq": "7", "range": "bytes 0-9/10"}


def test_android_file_v2_upload_and_message():
    c = V2Client(first_id=99)
    c.whitelist = "pdf"
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "F1"})])
    data = os.urandom(5000)
    res = NM.NativeMedia(c, http=http).send(CHAT, data, "/x/y/Quarterly report.pdf", "original", True)
    assert c.flows_asked == [(CHAT, 2)] and c.refusals_asked == [(CHAT, 14)]   # VIDEO flow, FILE allowedTypes
    assert res["flow"] == 2 and res["content_type"] == 14 and res["local_id"] == 100 and res["name"] == "Quarterly report.pdf"
    (method, url, headers, body), = http.reqs
    import re
    assert re.fullmatch(r"https://obs\.line-apps\.com/r/talk/emf/reqid-[0-9a-f-]{36}", url), url
    order = ["x-obs-params", "content-type", "accept", "connection", "cache-control", "x-lal", "x-line-access",
             "x-line-application", "user-agent"]
    assert [k for k, _ in headers] == order and dict(headers)["content-type"] == ""
    params = base64.b64decode(dict(headers)["x-obs-params"]).decode()
    assert params == NM.android_obs_params(NM.android_v2_params("100", len(body)))
    assert len(body) == len(data) + 32
    to, text, kw = c.sent[0]
    meta = kw["metadata"]
    assert kw["content_type"] == 14 and kw["seq"] == 100 and kw["require_encrypted"] is True and text is None
    assert list(meta) == ["FILE_NAME", "FILE_SIZE", "ENC_KM", "OID", "SID"]          # no NOTIFICATION_DISABLED
    assert meta["FILE_NAME"] == "Quarterly report.pdf" and meta["FILE_SIZE"] == "5000" and meta["SID"] == "emf"
    assert NM.decrypt_media(body, meta["ENC_KM"]) == data                          # bytes unchanged, no hash
    assert "ENC_KM" not in res["contentMetadata"]


def test_android_file_refusals():
    # flow V1 (VIDEO flag off / flowMap[VIDEO] V1): the plain upload, content-type from MimeTypeMap
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "900"})])
    c.whitelist = "pdf"
    res = NM.NativeMedia(c, http=http).send(CHAT, b"%PDF-1", "Report.PDF", "original", True)
    (method, url, headers, body), = http.reqs
    h = dict(headers)
    assert url == "https://obs.line-apps.com/r/talk/m/reqseq" and body == b"%PDF-1" and not c.sent
    assert h["content-type"] == "application/pdf" and res["id"] == "900" and res["flow"] == 1
    assert json.loads(base64.b64decode(h["x-obs-params"])) == {
        "ver": "1.0", "name": "Report.PDF", "type": "FILE", "tomid": CHAT, "oid": "reqseq", "reqseq": "42",
        "range": "bytes 0-5/6"}
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "901"})])
    NM.NativeMedia(c, http=http).send(CHAT, b"abc", "notes", "original", True)
    assert dict(http.reqs[0][2])["content-type"] == ""                  # no MimeTypeMap entry, type FILE
    # whitelist: refused before the local id / flow
    c, http = V2Client(), RawHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, b"abc", "a.pdf", "original", True)
    assert "whitelist" in str(e) and c.flows_asked == [] and c.ids == 41
    # E2EE not possible: refused before the upload
    c, http = V2Client(refusal="the chat negotiated as not encrypted"), RawHTTP([])
    raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, b"abc", "notes", "original", True)
    assert not http.reqs and not c.sent
    # 401 → once more with a new token; missing x-obs-oid → stop; 500 → fail
    c, http = V2Client(), RawHTTP([FakeResp(401), FakeResp(200, {"x-obs-oid": "O"})])
    NM.NativeMedia(c, http=http).send(CHAT, b"abc", "notes", "original", True)
    assert len(http.reqs) == 2 and c.acquired == 2 and len(c.sent) == 1
    for resp in (FakeResp(200, {}), FakeResp(500)):
        c, http = V2Client(), RawHTTP([resp])
        raises(RuntimeError, NM.NativeMedia(c, http=http).send, CHAT, b"abc", "notes", "original", True)
        assert len(http.reqs) == 1 and not c.sent
    # Square chat: always flow V1, /r/g2/m/reqseq, no flow query
    c, http = V2Client(), RawHTTP([FakeResp(201, {"x-obs-oid": "S1"})])
    r = NM.NativeMedia(c, http=http).send(CHAT.replace("u", "m", 1), b"abc", "n", "original", True)
    assert r["flow"] == 1 and http.reqs[0][1] == "https://obs.line-apps.com/r/g2/m/reqseq" and c.flows_asked == []
    # empty file, > 1 GiB: local refusals
    c, http = V2Client(), RawHTTP([])
    raises(ValueError, NM.NativeMedia(c, http=http).send, CHAT, b"", "n", "original", True)
    old = NM.ANDROID_FILE_MAX_BYTES
    NM.ANDROID_FILE_MAX_BYTES = 2
    try:
        raises(ValueError, NM.NativeMedia(c, http=http).send, CHAT, b"abc", "n", "original", True)
    finally:
        NM.ANDROID_FILE_MAX_BYTES = old
    assert not http.reqs and not c.sent and c.flows_asked == []
    # not an image and not as_file: refused (video / audio messages are off)
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, b"\x00\x00\x00\x18ftypmp42", "v.mp4")
    assert "as_file" in str(e) and not http.reqs


# ── Android: content-type table, groups, voice, video, OBS copy ──

def test_android_mimemap_content_type():
    """r44.g.a(): MimeTypeMap (Android 14 AOSP table) of name.split("\\.")'s last part, else by type."""
    ct = NM.android_content_type
    assert ct("a.PDF", "FILE") == "application/pdf" and ct("voice_7.aac", "AUDIO") == "audio/aac"
    assert ct("x.docx", "FILE") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert ct("42", "IMAGE") == "image/jpeg" and ct("42", "FILE") == "" and ct("42.thumb", "FILE") == ""
    assert ct("323", "IMAGE") == "text/h323" and ct("323", "FILE") == "text/h323"   # "323" is in the table
    assert ct("a.", "FILE") == "" and ct("...", "FILE") == "" and ct("", "AUDIO") == "audio/mp3"
    assert ct("archive.tar.gz", "FILE") == "application/gzip" or ct("archive.tar.gz", "FILE") == "application/x-gzip"


def test_android_group_meta():
    (name, value), = NM.android_group_meta("0", 3, 1)
    assert name == "X-Talk-Meta"
    inner = json.loads(base64.b64decode(value))["message"]
    raw = base64.b64decode(inner)
    m = b"\x0d\x00\x12\x0b\x0b\x00\x00\x00\x03"
    assert m in raw and raw.index(b"GID") < raw.index(b"GTOTAL") < raw.index(b"GSEQ")
    assert raw.startswith(b"\x0a\x00\x05" + bytes(8) + b"\x0a\x00\x06" + bytes(8) + b"\x02\x00\x0e\x00" + m)
    assert raw.endswith(b"\x03\x00\x13\x00\x0f\x00\x1b\x0c\x00\x00\x00\x00\x00")
    assert NM.android_group_meta("G", 2, 2, square=True)[0][0] == "X-Square-Meta"


class GroupClient(V2Client):
    def send_message(self, to, text=None, **kw):
        out = super().send_message(to, text, **kw)
        out["responseContentMetadata"] = {"GID": "SRVGID"}
        return out


def test_android_image_group_v1_and_v2():
    imgs = [_jpeg_bytes((300, 200), color=(i * 40, 10, 10)) for i in range(3)]
    # V1: first upload GID "0", the answer's x-line-message-gid for the others
    c = V2Client(flow=1)
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "1", "x-line-message-gid": "G9"}),
                    FakeResp(201, {"x-obs-oid": "2"}), FakeResp(201, {"x-obs-oid": "3"})])
    out = NM.NativeMedia(c, http=http).send_images(CHAT, imgs, False)
    assert [r["id"] for r in out] == ["1", "2", "3"] and c.flows_asked == [(CHAT, 1)]
    metas = []
    for _, url, headers, _ in http.reqs:
        names = [k for k, _ in headers]
        assert names.index("X-Talk-Meta") == names.index("x-lal") + 1        # t44.d.e(): before x-line-access
        metas.append(base64.b64decode(json.loads(base64.b64decode(dict(headers)["X-Talk-Meta"]))["message"]))
    assert b"\x00\x00\x00\x010" in metas[0] and b"G9" in metas[1] and b"G9" in metas[2]
    assert metas[2].count(b"\x00\x00\x00\x013") == 2                   # GTOTAL 3, GSEQ 3
    # V1 without a group id: the rest fails, nothing more is uploaded
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "1"})])
    raises(RuntimeError, NM.NativeMedia(c, http=http).send_images, CHAT, imgs, False)
    assert len(http.reqs) == 1
    # V2: per image upload + preview + sendMessage with GID / GSEQ / GTOTAL; GID of the first answer
    c = GroupClient()
    http = RawHTTP([FakeResp(201, {"x-obs-oid": f"O{i}"}) for i in range(6)])
    out = NM.NativeMedia(c, http=http).send_images(CHAT, imgs, False)
    gids = [(kw["metadata"]["GID"], kw["metadata"]["GSEQ"], kw["metadata"]["GTOTAL"]) for _, _, kw in c.sent]
    assert gids == [("0", "1", "3"), ("SRVGID", "2", "3"), ("SRVGID", "3", "3")]
    assert list(c.sent[0][2]["metadata"])[-3:] == ["GID", "GSEQ", "GTOTAL"]
    assert not any("X-Talk-Meta" in dict(h) for _, _, h, _ in http.reqs)  # pk8.o sets no uVar.l
    assert [kw["seq"] for _, _, kw in c.sent] == [42, 43, 44]


def _mp4_audio(duration=48000, timescale=48000, mvhd_duration=None, moov_last=True, video=False):
    def box(t, payload):
        return struct.pack(">I", 8 + len(payload)) + t + payload
    mdat = box(b"mdat", os.urandom(100))
    ftyp = box(b"ftyp", b"M4A \x00\x00\x00\x00M4A isom")

    def moov(offset):
        mvhd = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, mvhd_duration or 0) + bytes(80))
        mdhd = box(b"mdhd", bytes(12) + struct.pack(">II", timescale, duration) + bytes(4))
        hdlr = box(b"hdlr", bytes(8) + (b"vide" if video else b"soun") + bytes(13))
        stco = box(b"stco", bytes(4) + struct.pack(">II", 1, offset))
        stbl = box(b"stbl", stco)
        minf = box(b"minf", stbl)
        return box(b"moov", mvhd + box(b"trak", box(b"mdia", mdhd + hdlr + minf)))
    if moov_last:
        return ftyp + mdat + moov(len(ftyp) + 8)
    m = moov(0)
    return ftyp + moov(len(ftyp) + len(m) + 8) + mdat


def test_mp4_duration_and_faststart():
    assert NM.mp4_audio_info(_mp4_audio(48000, 48000))["duration_ms"] == 1000
    assert NM.mp4_audio_info(_mp4_audio(1001, 1000))["duration_ms"] == 1001
    assert NM.mp4_audio_info(_mp4_audio(44100 * 3 + 22, 44100))["duration_ms"] == 3000      # 3000498 µs
    assert NM.mp4_audio_info(_mp4_audio(44100 * 3 + 23, 44100))["duration_ms"] == 3001      # 3000521 µs
    assert NM.mp4_audio_info(_mp4_audio(1000, 1000, mvhd_duration=5000))["duration_ms"] == 5000  # file meta wins
    assert NM.mp4_audio_info(_mp4_audio(video=True)) is None and NM.mp4_audio_info(b"ID3xxxx") is None
    data = _mp4_audio()
    fast = NM.qt_faststart(data)
    assert fast is not None and len(fast) == len(data)
    assert fast[4:8] == b"ftyp" and fast[fast.index(b"moov") - 4:].startswith(data[data.index(b"moov") - 4:][:8])
    off = struct.unpack(">I", fast[fast.index(b"stco") + 12:fast.index(b"stco") + 16])[0]
    assert fast[off:off + 100] == data[data.index(b"mdat") + 4:data.index(b"mdat") + 104]  # still the media data
    assert NM.qt_faststart(_mp4_audio(moov_last=False)) is None                            # already fast: copy


def test_android_voice_v1_and_v2():
    data = _mp4_audio(96000, 48000)
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "A1"})])
    res = NM.NativeMedia(c, http=http).send(CHAT, data, "song.m4a")
    (_, url, headers, body), = http.reqs
    h = dict(headers)
    assert c.flows_asked == [(CHAT, 3)] and res["content_type"] == 3 and res["duration_ms"] == 2000
    assert url.endswith("/r/talk/m/reqseq") and h["content-type"] == "audio/aac" and body == NM.qt_faststart(data)
    assert json.loads(base64.b64decode(h["x-obs-params"])) == {
        "ver": "1.0", "name": "voice_42.aac", "type": "AUDIO", "tomid": CHAT, "duration": "2000",
        "oid": "reqseq", "reqseq": "42", "range": f"bytes 0-{len(body) - 1}/{len(body)}"}
    c, http = V2Client(), RawHTTP([FakeResp(201, {"x-obs-oid": "A2"})])
    NM.NativeMedia(c, http=http).send(CHAT, data, "song.m4a")
    (_, url, headers, body), = http.reqs
    assert "/r/talk/ema/reqid-" in url and dict(headers)["content-type"] == "audio/aac"
    assert json.loads(base64.b64decode(dict(headers)["x-obs-params"]))["name"] == "voice_42.aac"
    _, _, kw = c.sent[0]
    assert kw["content_type"] == 3 and kw["seq"] == 42 and c.refusals_asked == [(CHAT, 3)]
    assert list(kw["metadata"]) == ["DURATION", "ENC_KM", "OID", "SID", "FILE_SIZE"]
    assert kw["metadata"]["DURATION"] == "2000" and kw["metadata"]["SID"] == "ema"
    assert NM.decrypt_media(body, kw["metadata"]["ENC_KM"]) == NM.qt_faststart(data)


def test_android_video_refused():
    # flow V2 without LINE_ANDROID_DENSITY_DPI: refused before any tool runs or local id is taken
    os.environ.pop(NM.ANDROID_DENSITY_ENV, None)
    c, http = V2Client(), RawHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, _mp4_audio(video=True), "v.mp4")
    assert "density" in str(e) and not http.reqs and c.ids == 41 and c.flows_asked == [(CHAT, 2)]
    # flow V1 without ffmpeg: refused with the reason, nothing sent
    import shutil
    which, dirs = shutil.which, NM.ANDROID_VIDEO_TOOL_DIRS
    shutil.which, NM.ANDROID_VIDEO_TOOL_DIRS = (lambda name: None), ()
    try:
        c, http = V2Client(flow=1), RawHTTP([])
        e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, _mp4_audio(video=True), "v.mp4")
        assert "ffmpeg" in str(e) and not http.reqs and c.ids == 41
    finally:
        shutil.which, NM.ANDROID_VIDEO_TOOL_DIRS = which, dirs


def test_android_video_policy_and_target_size():
    d = NM.android_video_policy(None)
    assert d == {"width": 960, "height": 540, "bitrate": 1200000, "fps": 30, "profile": 1, "level": 512,
                 "iframe_interval": 1}
    assert NM.android_video_policy("bitrate=2") == d                       # fewer than 2 items: ignored
    assert NM.android_video_policy("") == d
    p = NM.android_video_policy(" width = 1280 ,height=720,bitrate=2.5,fps=25,profile=HIGH,ifameinterval=2")
    assert p == {"width": 1280, "height": 720, "bitrate": 2500000, "fps": 25, "profile": 8, "level": 2048,
                 "iframe_interval": 2}
    small = NM.android_video_policy("width=600,height=720")              # width < 640: both reset
    assert (small["width"], small["height"]) == (960, 540)
    p = NM.android_video_policy("bitrate=abc,fps=0,profile=foo,x")
    assert p["bitrate"] == 1200000 and p["fps"] == 30 and p["profile"] == 1 and p["level"] == 512
    assert NM.android_video_policy_map("bitrate=1.5,profile=main") == {"bitrate": "1500000", "profile": "2"}
    size = NM.android_video_target_size
    assert size(1920, 1080, 0) == (960, 540)
    assert size(1080, 1920, 0) == (540, 960)                               # portrait: 540 wide × 960 high
    assert size(1920, 1080, 90) == (540, 960) and size(1920, 1080, 270) == (540, 960)
    assert size(1280, 720, 180) == (960, 540)
    assert size(640, 360, 0) == (640, 360)                                 # within the caps: kept
    assert size(333, 199, 0) == (334, 200)                                 # odd → + 1
    assert size(1000, 1000, 0) == (540, 540)
    assert size(1440, 1080, 0) == (720, 540)
    assert size(2000, 500, 0) == (960, 240)
    assert size(1280, 720, 0, 1280, 720) == (1280, 720)


def test_android_video_ffmpeg_args():
    pol = NM.android_video_policy(None)
    info = {"width": 1280, "height": 720, "rotation": 90, "bitrate": 600000, "fps": 60,
            "audio": {"bitrate": 128000, "sample_rate": 44100, "channels": 6}, "duration_ms": 1000}
    a = NM.android_video_ffmpeg_args("in", "out.mp4", info, pol, "/x/ffmpeg")
    s = " ".join(a)
    assert a[0] == "/x/ffmpeg" and a[-1] == "out.mp4" and "+faststart" not in s
    assert "-vf scale=540:960,fps=30" in s and "-b:v 600000" in s and "-profile:v baseline" in s
    assert "-level:v 3.1" in s and "-g 30" in s and "-b:a 96000" in s and "-ar 44100" in s and "-ac 2" in s
    assert "-map_metadata -1" in s and "expr:gte(t,n_forced*1)" in s
    info = {"width": 640, "height": 360, "rotation": 0, "bitrate": 5000000, "fps": 24, "audio": None}
    s = " ".join(NM.android_video_ffmpeg_args("in", "out.mp4", info, pol))
    assert "-vf scale=640:360 " in s and "-b:v 1200000" in s and "-an" in s and "-g 24" in s
    p = NM.android_v1_video_params("x.mp4", CHAT, 42, 1000, 10)
    assert json.loads(NM.android_obs_params(p)) == {"ver": "1.0", "name": "x.mp4", "type": "VIDEO", "tomid": CHAT,
                                                   "duration": "1000", "oid": "reqseq", "reqseq": "42",
                                                   "range": "bytes 0-9/10"}


def _ffmpeg():
    try:
        return NM.android_video_tools()
    except NM.MediaUnsupported:
        return None


def _make_video(tmp, rotation=0, size="1280x720", rate=60, audio=True):
    import subprocess
    ffmpeg, _ = _ffmpeg()
    src = os.path.join(tmp, "a.mp4")
    args = [ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-ac", "2", "-c:a", "aac",
                 "-b:a", "128k", "-shortest"]
    subprocess.run(args + ["-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", src], check=True)
    if rotation:
        dst = os.path.join(tmp, "r.mp4")
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-display_rotation", str(rotation),
                        "-i", src, "-c", "copy", dst], check=True)
        src = dst
    return Path(src).read_bytes()


def _probe(data):
    import subprocess
    import tempfile
    _, ffprobe = _ffmpeg()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "v.mp4")
        Path(p).write_bytes(data)
        return json.loads(subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", p],
                                         check=True, capture_output=True).stdout)["streams"]


def test_android_video_send_v1():
    import re
    import tempfile
    if _ffmpeg() is None:
        print("  (skipped: ffmpeg / ffprobe not installed)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        data = _make_video(tmp, rotation=90)
    c, http = V2Client(flow=1), RawHTTP([FakeResp(201, {"x-obs-oid": "V1"})])
    res = NM.NativeMedia(c, http=http).send(CHAT, data, "clip.mp4")
    (_, url, headers, body), = http.reqs
    h = dict(headers)
    assert c.flows_asked == [(CHAT, 2)] and res["content_type"] == 2 and res["id"] == "V1" and not c.sent
    assert url.endswith("/r/talk/m/reqseq") and h["content-type"] == "video/mp4"
    params = json.loads(base64.b64decode(h["x-obs-params"]))
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}\.mp4", params["name"])
    assert params == {"ver": "1.0", "name": params["name"], "type": "VIDEO", "tomid": CHAT, "duration": "1000",
                      "oid": "reqseq", "reqseq": "42", "range": f"bytes 0-{len(body) - 1}/{len(body)}"}
    assert res["duration_ms"] == 1000 and res["copied"] is False
    assert body.index(b"moov") < body.index(b"mdat")                    # qt_faststart applied
    v, a = (next(s for s in _probe(body) if s["codec_type"] == t) for t in ("video", "audio"))
    assert (v["width"], v["height"]) == (540, 960)                      # rotated 90 → swapped, rotation 0
    assert not any("rotation" in sd for sd in v.get("side_data_list") or [])
    assert v["codec_name"] == "h264" and "Baseline" in v["profile"] and v["level"] == 31
    assert eval(v["avg_frame_rate"]) <= 30.0 + 1e-6
    assert a["codec_name"] == "aac" and int(a["sample_rate"]) == 44100 and a["channels"] == 2
    s = " ".join(res["ffmpeg_args"])
    assert "scale=540:960,fps=30" in s
    # Square chat: always V1 on /r/g2, no flow query
    sq = "m" + "1" * 32
    c, http = V2Client(flow=2), RawHTTP([FakeResp(201, {"x-obs-oid": "V2"})])
    assert NM.NativeMedia(c, http=http).send(sq, data, "clip.mp4")["id"] == "V2"
    assert http.reqs[0][1].endswith("/r/g2/m/reqseq") and not c.flows_asked
    # over the 200 MB limit (lowered here): refused, nothing uploaded
    lim = NM.ANDROID_VIDEO_MAX_BYTES
    NM.ANDROID_VIDEO_MAX_BYTES = 1000
    try:
        c, http = V2Client(flow=1), RawHTTP([])
        e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, CHAT, data, "clip.mp4")
        assert "limit" in str(e) and not http.reqs
    finally:
        NM.ANDROID_VIDEO_MAX_BYTES = lim


def test_android_video_copy_first():
    import tempfile
    if _ffmpeg() is None:
        print("  (skipped: ffmpeg / ffprobe not installed)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        data = _make_video(tmp, size="320x240", rate=15, audio=False)
    c = V2Client(flow=1)
    c.mid = "u" + "1" * 32
    c.state = _state("copy_video")
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "MSG1"})])
    c.t = LegyTransport([FakeResp(200, {"x-obs-oid": "MSG2"})])
    first = NM.NativeMedia(c, http=http).send(CHAT, data, "clip.mp4")
    assert first["id"] == "MSG1" and not first["copied"] and not c.t.client.reqs
    s = " ".join(first["ffmpeg_args"])
    assert "scale=320:240 " in s and "-an" in s and ",fps=" not in s
    row = c.state.obs_cache_find(NM.ANDROID_OBS_V1_TABLE, NM.android_sampled_hash(data), NM.android_file_hash(data))
    assert row["obs_id"] == "MSG1"                                      # keyed by the original file
    transcode = NM.android_transcode_video
    NM.android_transcode_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("transcoded"))
    try:
        res = NM.NativeMedia(c, http=http).send(CHAT, data, "clip.mp4")
    finally:
        NM.android_transcode_video = transcode
    assert res["id"] == "MSG2" and res["copied"] is True and len(http.reqs) == 1
    (url, headers, body, _), = c.t.client.reqs
    assert url == "https://legy.line-apps.com/oa/r/talk/m/reqseq/copy.obs"
    js = json.loads(body)
    assert js["src"]["sid"] == "m" and js["src"]["oid"] == "MSG1" and js["src"]["svcCode"] == "talk"
    assert list(js["dst"]["relay"]["params"].items()) == [("reqseq", str(res["local_id"])), ("oid", "reqseq"),
                                                          ("tomid", CHAT), ("type", "video"), ("duration", "1000")]
    # copy answered 500 → transcode and upload instead
    c.t = LegyTransport([FakeResp(500)])
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "MSG3"})])
    res = NM.NativeMedia(c, http=http).send(CHAT, data, "clip.mp4")
    assert res["id"] == "MSG3" and not res["copied"] and len(http.reqs) == 1


def test_android_video_v2_pieces():
    os.environ.pop(NM.ANDROID_DENSITY_ENV, None)
    assert NM.android_density_dpi() is None
    for bad in ("", "abc", "0", "-160"):
        os.environ[NM.ANDROID_DENSITY_ENV] = bad
        assert NM.android_density_dpi() is None
    os.environ[NM.ANDROID_DENSITY_ENV] = " 320 "
    assert NM.android_density_dpi() == 320
    os.environ.pop(NM.ANDROID_DENSITY_ENV, None)
    px = NM.android_dimension_px
    assert (px(240, 160), px(240, 240), px(240, 320), px(240, 213), px(240, 420)) == (240, 360, 480, 320, 630)
    assert px(0.1, 160) == 1 and px(0, 160) == 0
    fit = NM.android_fit_within
    assert fit(100, 50, 480, 480) == (100, 50) and fit(1920, 1080, 480, 480) == (480, 270)
    assert fit(1080, 1920, 360, 360) == (202, 360)
    km = base64.b64encode(bytes(range(32))).decode()
    data = os.urandom(NM.CHUNK * 2 + 77)
    enc = NM.encrypt_media(data, km, is_video=True)
    hashes_ = NM.android_chunk_hashes(enc)
    assert len(hashes_) == 3 * 32 and hashes_ == NM.mac_encrypt_resource(data, km, with_hash=True)[1]
    assert NM.decrypt_media(enc, km, is_video=True) == data


def test_android_video_send_v2():
    import io
    import re
    import tempfile
    from PIL import Image
    if _ffmpeg() is None:
        print("  (skipped: ffmpeg / ffprobe not installed)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        data = _make_video(tmp, size="640x360", rate=15)
    os.environ[NM.ANDROID_DENSITY_ENV] = "160"                          # 240dp → 240 px
    try:
        c = V2Client()
        http = RawHTTP([FakeResp(201, {"x-obs-oid": "OV"}), FakeResp(201, {}), FakeResp(201, {})])
        res = NM.NativeMedia(c, http=http).send(CHAT, data, "clip.mp4")
    finally:
        os.environ.pop(NM.ANDROID_DENSITY_ENV, None)
    assert c.flows_asked == [(CHAT, 2)] and c.refusals_asked == [(CHAT, 2)]
    (_, u1, h1, b1), (_, u2, h2, b2), (_, u3, h3, b3) = http.reqs
    assert "/r/talk/emv/reqid-" in u1 and u2.endswith("/r/talk/emv/OV__ud-preview")
    assert u3.endswith("/r/talk/emv/OV__ud-hash")
    p1, p2, p3 = (json.loads(base64.b64decode(dict(h)["x-obs-params"])) for h in (h1, h2, h3))
    assert re.fullmatch(r"[0-9a-f-]{36}\.mp4", p1["name"]) and p1["type"] == "FILE" and p1["ver"] == "2.0"
    assert p2["name"] == "42.thumb" and p3 == {"ver": "2.0", "name": "hash", "type": "FILE",
                                               "range": f"bytes 0-{len(b3) - 1}/{len(b3)}"}
    _, _, kw = c.sent[0]
    meta = kw["metadata"]
    assert kw["content_type"] == 2 and kw["seq"] == 42 and kw["require_encrypted"]
    assert list(meta) == ["DURATION", "NOTIFICATION_DISABLED", "ENC_KM", "OID", "SID", "FILE_SIZE"]
    assert meta["DURATION"] == "1000" and meta["OID"] == "OV" and meta["SID"] == "emv"
    stored = NM.decrypt_media(b1, meta["ENC_KM"], is_video=True)
    assert meta["FILE_SIZE"] == str(len(stored)) == str(res["size"]) and stored.index(b"moov") < stored.index(b"mdat")
    assert b3 == NM.android_chunk_hashes(b1)
    thumb = Image.open(io.BytesIO(NM.decrypt_media(b2, meta["ENC_KM"])))
    assert thumb.format == "JPEG" and thumb.size == (240, 135) and res["preview_px"] == 240
    assert res["flow"] == 2 and res["id"] == "8000" and not res["copied"]


class LegyClient:
    """The legy HTTP/2 client's post_exact (h2pool.OkHttpH2Client): header list kept as passed."""

    def __init__(self, responses):
        self.reqs, self.responses = [], list(responses)

    def post_exact(self, url, content, headers, timeout=None):
        self.reqs.append((url, list(headers), content, timeout))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class LegyTransport:
    host = "https://legy.line-apps.com"

    def __init__(self, responses):
        self.client = LegyClient(responses)


def _state(name):
    from src.android.settings import AndroidAccountState
    return AndroidAccountState(Path(os.environ["HOME"]) / f"{name}.json", "u" + "1" * 32)


def test_android_obs_cache_hashes():
    import hashlib
    # eb5.x.d(): < 64 bytes → hex of every byte + length; else 10 bytes at k * (len / 10), decimal
    assert NM.android_sampled_hash(b"") is None
    assert NM.android_sampled_hash(b"\x00\xff\x10") == "00ff103"
    data = bytes(range(256)) * 4                    # 1024 bytes: step 102
    assert NM.android_sampled_hash(data) == "".join(str(data[k * 102]) for k in range(10)) + "1024"
    # eb5.x.c(): MD5 digested twice (SHA256 unused) → md5(file) + md5("") + length
    assert NM.android_file_hash(b"abc") == hashlib.md5(b"abc").hexdigest() + "d41d8cd98f00b204e9800998ecf8427e3"


def test_android_copy_body_json():
    js = NM.android_copy_body("talk", "emi", "SRC/1", [("X-Line-Access", "T/K"), ("X-Talk-Meta", "M")],
                              [("srcSvcCode", "talk"), ("srcOid", "SRC/1"), ("srcSid", "emi")],
                              [("X-Line-Access", "T/K"), ("X-Talk-Meta", "M")],
                              [("dstSvcCode", "talk"), ("dstOid", "reqid-x"), ("dstSid", "emi")])
    assert js == ('{"src":{"svcCode":"talk","sid":"emi","oid":"SRC\\/1","relay":{"headers":{"X-Line-Access":'
                  '"T\\/K","X-Talk-Meta":"M"},"params":{"srcSvcCode":"talk","srcOid":"SRC\\/1","srcSid":"emi"},'
                  '"commonHeaders":["x-real-ip"]}},"dst":{"relay":{"headers":{"X-Line-Access":"T\\/K",'
                  '"X-Talk-Meta":"M"},"params":{"dstSvcCode":"talk","dstOid":"reqid-x","dstSid":"emi"},'
                  '"commonHeaders":["x-real-ip"]}},"options":{}}')
    assert json.loads(js)["src"]["oid"] == "SRC/1"


COPY_ORDER = ["x-obs-channeltype", "x-obs-host", "x-line-access", "x-line-application", "user-agent",
              "content-type", "content-length", "accept-encoding"]


def test_android_obs_copy_v2():
    import re
    c = V2Client(flow=2)
    c.state = _state("copy_v2")
    c.sent_ids = iter(["SRVMSG1", "SRVMSG2", "SRVMSG3"])
    c.send_message = lambda *a, **kw: (c.sent.append((a, kw)), {"id": next(c.sent_ids)})[1]
    img = _jpeg_bytes((300, 200))
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "OID1"}), FakeResp(201, {})])
    c.t = LegyTransport([FakeResp(200, {"X-Obs-Oid": "OID2"})])
    first = NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")
    km1 = c.sent[0][1]["metadata"]["ENC_KM"]
    size1 = c.sent[0][1]["metadata"]["FILE_SIZE"]
    assert first["copied"] is False and len(http.reqs) == 2 and not c.t.client.reqs
    second = NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")
    assert len(http.reqs) == 2 and second["copied"] is True       # no upload, no preview
    (url, headers, body, timeout), = c.t.client.reqs
    assert re.fullmatch(r"https://legy\.line-apps\.com/oa/r/talk/emi/reqid-[0-9a-f-]{36}/copy\.obs", url), url
    assert timeout == 120.0
    names = [k for k, _ in headers]
    assert names == COPY_ORDER[:2] + ["x-talk-meta"] + COPY_ORDER[2:]
    h = dict(headers)
    assert h["x-obs-channeltype"] == "legy" and h["x-obs-host"] == "obs.line-apps.com"
    assert h["content-type"] == "application/json" and h["content-length"] == str(len(body))
    assert h["x-talk-meta"] == NM.talk_meta("SRVMSG1", "android") and h["x-line-access"] == "ENC"
    dst_oid = url.split("/")[-2]
    js = json.loads(body)
    assert list(js) == ["src", "dst", "options"] and js["options"] == {}
    assert js["src"]["svcCode"] == "talk" and js["src"]["sid"] == "emi" and js["src"]["oid"] == "OID1"
    assert js["src"]["relay"]["params"] == {"srcSvcCode": "talk", "srcOid": "OID1", "srcSid": "emi"}
    assert js["dst"]["relay"]["params"] == {"dstSvcCode": "talk", "dstOid": dst_oid, "dstSid": "emi"}
    assert js["src"]["relay"]["headers"] == js["dst"]["relay"]["headers"] == {
        "X-Line-Access": "ENC", "X-Talk-Meta": h["x-talk-meta"]}
    assert js["src"]["relay"]["commonHeaders"] == ["x-real-ip"]
    meta = c.sent[1][1]["metadata"]
    assert meta["ENC_KM"] == km1 and meta["OID"] == "OID2" and meta["SID"] == "emi" and meta["FILE_SIZE"] == size1
    key = (NM.android_sampled_hash, NM.android_file_hash)
    row = c.state.obs_cache_find(NM.ANDROID_OBS_V2_TABLE, *[f(NM.android_standard_image(img)) for f in key])
    assert row["server_message_id"] == "SRVMSG2" and row["object_id"] == "OID2" and row["key_material"] == km1


def test_android_obs_copy_v2_fallback_and_failure():
    img = _jpeg_bytes((300, 200), color=(9, 9, 9))
    # HTTP 500 → upload instead; 401 twice → token dropped twice, then upload; network error → fails
    # (token fetches: first send 1; second send: 1 + one after each dropped 401)
    for legy, uploads, token_fetches in (([FakeResp(500)], 2, 1), ([FakeResp(401), FakeResp(401)], 2, 4)):
        c = V2Client(flow=2)
        c.state = _state(f"fb{len(legy)}")
        http = RawHTTP([FakeResp(201, {"x-obs-oid": "A"}), FakeResp(201, {}),
                        FakeResp(201, {"x-obs-oid": "B"}), FakeResp(201, {})])
        c.t = LegyTransport(legy)
        NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")
        m = NM.NativeMedia(c, http=http)
        res = m.send(CHAT, img, "a.jpg", "standard")
        assert res["copied"] is False and len(http.reqs) == 4 and res["oid"] == "B"
        assert len(c.t.client.reqs) == len(legy)
        if len(legy) == 2:
            assert c.t.client.reqs[0][0] != c.t.client.reqs[1][0]      # a new reqid for the second try
            assert c.acquired == token_fetches
    c = V2Client(flow=2)
    c.state = _state("fbio")
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "A"}), FakeResp(201, {})])
    c.t = LegyTransport([OSError("reset")])
    NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")
    raises(OSError, NM.NativeMedia(c, http=http).send, CHAT, img, "a.jpg", "standard")
    assert len(http.reqs) == 2 and len(c.sent) == 1


def test_android_obs_copy_v1():
    c = V2Client(flow=1)
    c.mid = "u" + "1" * 32
    c.state = _state("copy_v1")
    img = _jpeg_bytes((300, 200), color=(7, 8, 9))
    http = RawHTTP([FakeResp(201, {"x-obs-oid": "MSG1"})])
    c.t = LegyTransport([FakeResp(200, {"x-obs-oid": "MSG2"})])
    assert NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")["id"] == "MSG1"
    res = NM.NativeMedia(c, http=http).send(CHAT, img, "a.jpg", "standard")
    assert res["id"] == "MSG2" and res["copied"] is True and len(http.reqs) == 1 and not c.sent
    (url, headers, body, _), = c.t.client.reqs
    assert url == "https://legy.line-apps.com/oa/r/talk/m/reqseq/copy.obs"
    assert [k for k, _ in headers] == COPY_ORDER
    js = json.loads(body)
    assert js["src"]["svcCode"] == "talk" and js["src"]["sid"] == "m" and js["src"]["oid"] == "MSG1"
    assert js["src"]["relay"]["headers"] == {"X-Line-Access": "ENC", "X-Line-Mid": c.mid}
    assert js["src"]["relay"]["params"] == {}
    assert js["dst"]["relay"]["params"] == {"reqseq": str(res["local_id"]), "oid": "reqseq", "tomid": CHAT,
                                            "type": "image"}


def test_default_http_client_has_no_implicit_headers():
    m = NM.NativeMedia(FakeClient("mac"))
    try:
        req = m.http.build_request("GET", NM.OBS_BASE + "/r/talk/m/1", headers={"x-line-access": "T"})
        names = {k.lower() for k in req.headers.keys()}
        assert names == {"host", "x-line-access"}, names
    finally:
        m.http.close()


# ── Mac image send (flow 1) and flow-2 crypto pieces ──

def _mac_exif_jpeg():
    from PIL import Image
    ex = Image.new("RGB", (1, 1)).getexif()
    ex[0x0132] = "2024:01:02 03:04:05"
    ex[0x010F] = "Canon"
    ex.get_ifd(0x8825).update({1: "N", 2: (25.0, 2.0, 3.0), 3: "E", 4: (121.0, 30.0, 1.0), 5: b"\x00", 6: 12.5})
    ex.get_ifd(0x8769).update({0x9003: "2024:01:02 03:04:05", 0x9004: "2024:01:02 03:04:06"})
    return _jpeg_bytes((400, 300), exif=ex.tobytes())


def test_mac_image_exif_removal():
    data = _mac_exif_jpeg()
    out = NM.mac_remove_private_exif(data)
    assert len(out) == len(data) and out != data
    assert b"2024:01:02 03:04:05" not in out and b"2024:01:02 03:04:06" not in out
    assert b"Canon" in out                                      # other tags kept
    from PIL import Image
    import io
    gps = Image.open(io.BytesIO(out)).getexif().get_ifd(0x8825)
    src = Image.open(io.BytesIO(data)).getexif().get_ifd(0x8825)
    assert src[1] == "N" and src[3] == "E" and float(src[2][0]) == 25.0
    # Pillow writes big-endian ("MM"): the app reads the inline "N\0\0\0" as offset 0x4E000000, so
    # read size > TIFF + offset fails and the refs stay; the rationals / altitude are zeroed (0/0)
    assert gps[1] == "N" and gps[3] == "E" and gps[5] == b"\x00"
    for t in (2, 4):
        assert all(v != v for v in gps[t])
    assert gps[6] != gps[6]
    # the first byte written over each date is the stack's zero bool
    i = data.find(b"2024:01:02 03:04:05")
    assert out[i] == 0
    # nothing to do: PNG / small files / JPEG without EXIF
    png = _png_bytes()
    assert NM.mac_remove_private_exif(png) == png
    plain = _jpeg_bytes()
    assert NM.mac_remove_private_exif(plain) == plain


def _png_bytes(size=(64, 48)):
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGBA", size, (1, 2, 3, 128)).save(b, "PNG")
    return b.getvalue()


def _gif_anim():
    import io
    from PIL import Image
    b = io.BytesIO()
    fr = [Image.new("RGB", (20, 10), (i * 80, 0, 0)) for i in range(3)]
    fr[0].save(b, "GIF", save_all=True, append_images=fr[1:], duration=50)
    return b.getvalue()


def test_mac_image_plan():
    assert NM.mac_image_format(b"\xff\xd8" + b"x" * 10) == 0             # 32 bytes or fewer: not sniffed
    assert NM.mac_image_format(b"\xff\xd8" + b"x" * 100) == 0            # magic but not decodable
    assert NM.mac_image_format(_jpeg_bytes()) == NM.MAC_IMAGE_JPEG
    assert NM.mac_image_format(_png_bytes()) == NM.MAC_IMAGE_PNG
    p = NM.mac_image_plan(_png_bytes(), "/x/shot.PNG")
    assert p["kind"] == "image" and not p["animated"] and p["body"] == _png_bytes()
    assert p["upload_name"].endswith(".PNG") and len(p["upload_name"]) == 36 + 4
    assert p["upload_name"][:36] == p["upload_name"][:36].upper()
    g = NM.mac_image_plan(_gif_anim(), "anim.gif")
    assert g["animated"] and g["upload_name"].endswith(".gif") and g["frames"] == 3
    assert NM.mac_image_plan(b"%PDF-1.4" + b"0" * 64, "a.pdf")["kind"] is None
    old = NM.MAC_IMAGE_SIZE_LIMIT
    try:
        NM.MAC_IMAGE_SIZE_LIMIT = 100
        assert NM.mac_image_plan(_jpeg_bytes(), "a.jpg")["kind"] == "file"
    finally:
        NM.MAC_IMAGE_SIZE_LIMIT = old


def test_mac_send_image_flow1():
    chat = "c" + "d" * 32
    c = SendFlowClient({}, [])
    c.device = MacDevice("mac")
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "IMG1"}), FakeResp(201, {"x-obs-oid": "F2"})])
    m = NM.NativeMedia(c, http=http)
    data = _mac_exif_jpeg()
    res = m.send(chat, data, "/Users/x/Pictures/照片.JPG")
    assert res["id"] == "IMG1" and res["content_type"] == 1 and res["flow"] == 1 and not c.sent and not c.asked
    method, url, headers, kw = http.reqs[0]
    assert method == "POST" and url == "https://obs.line-apps.com/r/talk/m/reqseq"
    params = ('{"type":"image","ver":"2.0","name":"照片.JPG","oid":"reqseq","reqseq":"41","tomid":"%s",'
              '"cat":"original"}' % chat)
    up = res["upload_name"]
    assert up.endswith(".JPG")
    body = kw["content"]
    assert (params.encode() in body
            and ('filename="%s"\r\nContent-Type: image/jpeg\r\n\r\n' % up).encode() in body)
    assert NM.mac_remove_private_exif(data) in body and data not in body
    # an image over the 20 MB limit goes as a FILE (contentType 14, the original name / bytes)
    old = NM.MAC_IMAGE_SIZE_LIMIT
    try:
        NM.MAC_IMAGE_SIZE_LIMIT = 100
        res = m.send(chat, data, "big.jpg")
    finally:
        NM.MAC_IMAGE_SIZE_LIMIT = old
    assert res["content_type"] == 14 and b'"type":"file"' in http.reqs[1][3]["content"]
    assert b'filename="big.jpg"' in http.reqs[1][3]["content"] and data in http.reqs[1][3]["content"]
    # without ffprobe, a container whose AVFoundation result is not reproduced stays off (no request)
    with NoFF():
        e = raises(NM.MediaUnsupported, m.send, chat, b"ID3" + b"\0" * 64, "song.mp3")
    assert "ffprobe" in str(e)
    assert len(http.reqs) == 2


class FakeE2EE:
    def __init__(self, info):
        self.info, self.asked = info, []

    def _stored_info(self, chat):
        return True, (self.info or None)

    def negotiate(self, chat):
        self.asked.append(chat)
        return self.info or None


class Flow2Client(SendFlowClient):
    def __init__(self, info={"allowedTypes": [0, 1, 2, 3, 14], "specVersion": 2}):
        super().__init__({"function.media.message.flow.v2.image": "Y"}, [{"flowMap": {1: 2}, "cacheTtlMillis": 60000}])
        self.device = MacDevice("mac")
        self.e2ee = FakeE2EE(info)

    def e2ee_available(self):
        return True

    def send_message(self, to, text=None, *, content_type=0, metadata=None, **kw):
        self.sent.append((to, text, content_type, dict(metadata)))
        return {"id": "MSG2", "contentMetadata": dict(metadata)}


def test_mac_send_image_flow2():
    import hashlib
    from PIL import Image
    import io
    chat = "u" + "e" * 32
    c = Flow2Client()
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "OIDMAIN"}), FakeResp(201, {"x-obs-oid": "OIDMAIN__ud-preview"})])
    m = NM.NativeMedia(c, http=http)
    data = _mac_exif_jpeg()
    res = m.send(chat, data, "/x/IMG_1.jpg")
    assert res["flow"] == 2 and res["id"] == "MSG2" and res["oid"] == "OIDMAIN" and c.asked == [chat]
    (m1, u1, h1, k1), (m2, u2, h2, k2) = http.reqs
    assert m1 == m2 == "POST"
    assert u1.startswith("https://obs.line-apps.com/r/talk/emi/reqid-") and len(u1.rsplit("reqid-", 1)[1]) == 36
    assert u2 == "https://obs.line-apps.com/r/talk/emi/OIDMAIN__ud-preview"
    assert list(h1) == list(h2) and "x-talk-meta" not in h1
    b1, b2 = k1["content"], k2["content"]
    assert b'{"type":"file","ver":"2.0","name":"IMG_1.jpg"}' in b1
    assert ('filename="%s"\r\nContent-Type: application/octet-stream' % res["upload_name"]).encode() in b1
    assert res["upload_name"].endswith("_encrypted") and res["upload_name"][:36] == res["upload_name"][:36].upper()
    pn = res["preview_name"]
    assert len(pn.split("_")[0]) == 39 and ('{"type":"file","ver":"2.0","name":"%s"}' % pn).encode() in b2
    to, text, ct, meta = c.sent[0]
    assert to == chat and text is None and ct == 1
    assert list(meta) == ["MEDIA_CONTENT_INFO", "e2eeVersion", "SID", "FILE_SIZE", "OID", "ENC_KM", "FILE_NAME"]
    assert meta["OID"] == "OIDMAIN" and meta["SID"] == "emi" and meta["FILE_SIZE"] == str(len(data))
    assert meta["FILE_NAME"] == "IMG_1.jpg"
    # the uploaded bodies decrypt with ENC_KM to the processed copy and a JPEG preview
    def part(body):
        return body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--------b122508----", 1)[0]
    assert NM.decrypt_media(part(b1), meta["ENC_KM"]) == NM.mac_remove_private_exif(data)
    prev = Image.open(io.BytesIO(NM.decrypt_media(part(b2), meta["ENC_KM"])))
    assert prev.format == "JPEG" and prev.size == (400, 300)
    assert NM.mac_preview_size(4000, 3000) == (534, 400) and NM.mac_preview_size(300, 6000) == (33, 678)
    h = hashlib.sha1(b"obs.line-apps.com/r/talk/emi/lABC").hexdigest()
    assert NM.mac_preview_encrypted_name("lABC").startswith(h[1:] + "_")


def test_mac_send_image_flow2_refusals():
    chat = "c" + "e" * 32
    for info in (False, {"allowedTypes": [0], "specVersion": 2}):     # Letter Sealing off / images not allowed
        c = Flow2Client(info)
        http = FakeHTTP([])
        e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _jpeg_bytes(), "a.jpg")
        assert "plain-text" in str(e) and not http.reqs and not c.sent
    c = Flow2Client()
    http = FakeHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _jpeg_bytes(), "a.jpg", "standard")
    assert "chat_image_quality" in str(e) and not http.reqs
    # audio / video with flow 2 stay off (refused before any upload)
    c = SendFlowClient({"function.media.message.flow.v2.audio": "Y"}, [{"flowMap": {3: 2}, "cacheTtlMillis": 9}])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _mac_mp4(1000, video=False), "a.m4a")
    assert "flow 2" in str(e) and not http.reqs and c.acquired == 0


def test_mac_flow2_metadata_pieces():
    plan = {"animated": True, "width": 20, "height": 10}
    meta = NM.mac_image_flow2_metadata(plan, "/x/貓.GIF", 1234, "OBJ1")
    assert list(meta) == ["MEDIA_CONTENT_INFO", "e2eeVersion", "SID", "FILE_SIZE", "OID"]
    assert meta["MEDIA_CONTENT_INFO"] == ('{"category":"original","animated":true,"extension":"GIF",'
                                          '"width":20,"height":10,"fileSize":1234}')
    assert meta["SID"] == "emi" and meta["FILE_SIZE"] == "1234" and meta["e2eeVersion"] == "2"
    assert NM.mac_encrypted_params_json('a"b.jpg') == '{"type":"file","ver":"2.0","name":"a\\"b.jpg"}'


def test_mac_flow2_crypto_pieces():
    km = NM.mac_new_key_material()
    assert len(base64.b64decode(km)) == 32
    data = os.urandom(300_000)
    enc, hashes = NM.mac_encrypt_resource(data, km)
    assert hashes == b"" and NM.decrypt_media(enc, km) == data and len(enc) == len(data) + 32
    enc, hashes = NM.mac_encrypt_resource(data, km, with_hash=True)
    assert len(hashes) == 32 * 3 and NM.decrypt_media(enc, km, True) == data
    n = NM.mac_encrypted_path_name("/tmp/IMG_1.final.jpg")
    assert n.startswith("IMG_1_") and n.endswith("_encrypted") and NM.mac_mime(n) == "application/octet-stream"
    assert NM.mac_encrypted_path_name("/a/v.mp4", True).endswith("_hash")


# ── Mac video / audio, flow-2 files, image groups (AUDIT_MAC_MEDIA §10–§14) ──

def _mac_mp4(ms, video=True, timescale=1000):
    return _mp4_audio(video=video, mvhd_duration=ms * timescale // 1000)


def test_mac_classify():
    assert NM.mac_video_magic(b"\x00\x00\x00\x18ftypisom" + b"\0" * 8)
    assert NM.mac_video_magic(b"\x00\x00\x00\x14ftypXXXX")
    assert NM.mac_video_magic(b"RIFF\x00\x00\x00\x00AVI LIST") and not NM.mac_video_magic(b"RIFF\x00\x00\x00\x00WAVEfmt ")
    assert NM.mac_video_magic(b"FLV\x01\x05") and NM.mac_video_magic(b"\x00\x00\x01\xba")
    assert not NM.mac_video_magic(b"\x00\x00\x00\x18ftypM4A ")
    v = NM.mac_classify(_mac_mp4(12345), "/x/clip.mp4")
    assert v == {"kind": "video", "duration_ms": 12345, "seconds": 12.345, "container": "mp4"}
    assert NM.mac_classify(_mac_mp4(5000, video=False), "v.m4a")["duration_ms"] == 5000
    assert NM.mac_classify(_mac_mp4(5000, video=False), "v.m4a")["kind"] == "audio"
    assert NM.mac_classify(_mac_mp4(300_001), "long.mp4")["kind"] == "file"          # > 5 min → FILE
    assert NM.mac_classify(_mac_mp4(300_000), "max.mov")["kind"] == "video"
    assert NM.mac_classify(_mac_mp4(1_800_001, video=False), "a.m4a")["kind"] == "file"
    assert NM.mac_classify(_mac_mp4(0), "zero.mp4")["kind"] == "file"                 # no duration → FILE
    assert NM.mac_classify(_mac_mp4(1000), "clip.zip")["kind"] == "file"             # suffix set before AVFoundation
    assert NM.mac_classify(b"plain text", "notes")["kind"] == "file"                 # no tracks → FILE
    assert NM.mac_classify(b"\0" * 64, "clip.mp4")["kind"] == "file"
    # float32 duration math: 1001 / 30000 s → (int)(0.0333667f * 1000.0f) = 33
    assert NM.mac_av_probe(_mac_mp4_ts(1001, 30000))["duration_ms"] == 33
    for blob, name in ((b"ID3\x03" + b"\0" * 40, "a.mp3"), (b"\xff\xfb\x90" + b"\0" * 40, "a.mp3"),
                       (b"RIFF\0\0\0\0WAVEfmt " + b"\0" * 30, "a.wav"), (b"RIFF\0\0\0\0AVI LIST" + b"\0" * 30, "a.avi"),
                       (b"\x00\x00\x00\x18ftypisom" + b"\0" * 30, "broken.mp4"), (b"\x0b\x77" + b"\0" * 40, "a.ac3")):
        with NoFF():                                       # without ffprobe: refused, saying so
            assert "ffprobe" in str(raises(NM.MediaUnsupported, NM.mac_classify, blob, name))
        if NM.mac_ff("ffprobe"):                           # with it: unreadable → no duration → FILE
            assert NM.mac_classify(blob, name)["kind"] == "file"
    # Executables / documents in the suffix set never reach AVFoundation
    assert "exe" in NM.MAC_FILE_SET and "pdf" in NM.MAC_FILE_SET and "mp4" not in NM.MAC_FILE_SET
    assert "mp3" not in NM.MAC_FILE_SET and len(NM.MAC_FILE_SET) == 106 + 9 + 7 + 26 + 4 + 1 + 5 + 2 + 5


def _mac_mp4_ts(duration, timescale):
    def box(t, payload):
        return struct.pack(">I", 8 + len(payload)) + t + payload
    mvhd = box(b"mvhd", bytes(12) + struct.pack(">II", timescale, duration) + bytes(80))
    hdlr = box(b"hdlr", bytes(8) + b"vide" + bytes(13))
    return (box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ") + box(b"moov", mvhd + box(b"trak", box(b"mdia", hdlr)))
            + box(b"mdat", b"\0" * 16))


def test_mac_send_video_audio_flow1():
    chat = "c" + "7" * 32
    c = SendFlowClient({}, [])
    c.device = MacDevice("mac")
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "V1"}), FakeResp(201, {"x-obs-oid": "A1"}),
                     FakeResp(201, {"x-obs-oid": "F1"})])
    m = NM.NativeMedia(c, http=http)
    data = _mac_mp4(12345)
    res = m.send(chat, data, "/Users/x/Movies/旅行.mp4")
    assert res["id"] == "V1" and res["content_type"] == 2 and res["flow"] == 1 and res["duration_ms"] == 12345
    method, url, headers, kw = http.reqs[0]
    assert url == "https://obs.line-apps.com/r/talk/m/reqseq" and "x-talk-meta" not in headers
    params = ('{"type":"video","ver":"2.0","name":"旅行.mp4","oid":"reqseq","reqseq":"41","tomid":"%s",'
              '"audlen":"12345","duration":"12345"}' % chat)
    body = kw["content"]
    assert params.encode() in body and data in body
    assert 'filename="旅行.mp4"\r\nContent-Type: video/mp4\r\n'.encode() in body
    res = m.send(chat, _mac_mp4(5000, video=False), "voice.m4a")
    assert res["content_type"] == 3
    b2 = http.reqs[1][3]["content"]
    assert b'"type":"audio"' in b2 and b'"audlen":"5000","duration":"5000"}' in b2 and b"audio/x-m4a" in b2
    res = m.send(chat, _mac_mp4(400_000), "long.mp4")                 # too long → FILE, no duration params
    assert res["content_type"] == 14 and b'"type":"file"' in http.reqs[2][3]["content"]
    assert b"audlen" not in http.reqs[2][3]["content"] and not c.sent
    raises(NM.MediaUnsupported, m.send, chat, data, "clip.mp4", "original", True)   # no "send as file"
    assert len(http.reqs) == 3


def test_mac_video_refusals():
    chat = "u" + "7" * 32
    c = SendFlowClient({"function.video.transcoding": "y"}, [])
    http = FakeHTTP([])
    with NoFF():                                           # transcoding = Y without ffmpeg: refused
        e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _mac_mp4(1000), "v.mp4")
    assert "transcod" in str(e) and "ffmpeg" in str(e) and not http.reqs and c.acquired == 0
    c = SendFlowClient({"function.media.message.flow.v2.video": "Y"}, [{"flowMap": {2: 2}, "cacheTtlMillis": 9}])
    with NoFF():                                           # flow-2 video without ffmpeg: refused
        e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _mac_mp4(1000), "v.mp4")
    assert "thumbnail" in str(e) and "ffmpeg" in str(e) and not http.reqs and c.asked == [chat]
    # audio does not transcode in flow 1 even when the flag is on
    c = SendFlowClient({"function.video.transcoding": "Y"}, [])
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "A"})])
    assert NM.NativeMedia(c, http=http).send(chat, _mac_mp4(900, video=False), "a.m4a")["content_type"] == 3


def test_mac_send_file_flow2():
    chat = "c" + "8" * 32
    c = Flow2Client()
    c.cmap = {"function.media.message.flow.v2.file": "Y"}
    c.answers = [{"flowMap": {14: 2}, "cacheTtlMillis": 60000}]
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "FOID"})])
    m = NM.NativeMedia(c, http=http)
    data = b"%PDF-1.4 " + os.urandom(1000)
    res = m.send(chat, data, "/x/報告.final.pdf")
    assert res["flow"] == 2 and res["id"] == "MSG2" and res["oid"] == "FOID" and c.e2ee.asked == [chat]
    (method, url, headers, kw), = http.reqs
    assert url.startswith("https://obs.line-apps.com/r/talk/emf/reqid-") and "x-talk-meta" not in headers
    body = kw["content"]
    assert '{"type":"file","ver":"2.0","name":"報告.final.pdf"}'.encode() in body
    up = res["upload_name"]
    assert up.startswith("報告_") and up.endswith("_encrypted")
    assert ('filename="%s"\r\nContent-Type: application/octet-stream' % up).encode() in body
    to, text, ct, meta = c.sent[0]
    assert ct == 14 and list(meta) == ["e2eeVersion", "SID", "FILE_SIZE", "OID", "ENC_KM", "FILE_NAME"]
    assert meta["SID"] == "emf" and meta["FILE_SIZE"] == str(len(data)) and meta["OID"] == "FOID"
    assert meta["FILE_NAME"] == "報告.final.pdf"
    enc = body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--------b122508----", 1)[0]
    assert NM.decrypt_media(enc, meta["ENC_KM"]) == data
    # a chat that does not encrypt files: refused before the upload
    c = Flow2Client({"allowedTypes": [0, 1], "specVersion": 2})
    c.cmap = {"function.media.message.flow.v2.file": "Y"}
    c.answers = [{"flowMap": {14: 2}, "cacheTtlMillis": 60000}]
    http = FakeHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, data, "a.pdf")
    assert "plain-text" in str(e) and not http.reqs and not c.sent


def _talk_meta_map(value):
    inner = base64.b64decode(json.loads(base64.b64decode(value))["message"])
    assert inner[:3] == b"\x0d\x00\x12" and inner[3:5] == b"\x0b\x0b" and inner[-1:] == b"\x00"
    n, pos, out = struct.unpack(">i", inner[5:9])[0], 9, {}
    for _ in range(n):
        kl = struct.unpack(">i", inner[pos:pos + 4])[0]
        k = inner[pos + 4:pos + 4 + kl].decode()
        pos += 4 + kl
        vl = struct.unpack(">i", inner[pos:pos + 4])[0]
        out[k] = inner[pos + 4:pos + 4 + vl].decode()
        pos += 4 + vl
    assert pos == len(inner) - 1
    return out


def test_mac_group_pieces():
    assert NM.mac_group_plan([True] * 12) == [list(range(10)), [10, 11]]
    assert NM.mac_group_plan([True, True, False, True]) == [[0, 1]]
    assert NM.mac_group_plan([True, False, True]) == []
    assert NM.mac_group_plan([True] * 11) == [list(range(10))]       # the 11th alone: no group
    v = NM.mac_group_talk_meta({"GTOTAL": "3", "GID": "0", "GSEQ": "1"})
    assert _talk_meta_map(v) == {"GID": "0", "GSEQ": "1", "GTOTAL": "3"}
    inner = base64.b64decode(json.loads(base64.b64decode(v))["message"])
    assert inner.index(b"GID") < inner.index(b"GSEQ") < inner.index(b"GTOTAL")      # std::map order
    assert base64.b64decode(v).startswith(b'{"message":"') and b" " not in base64.b64decode(v)


def _gif(frames=2):
    from PIL import Image
    import io
    ims = [Image.new("RGB", (40, 40), (i * 40, 0, 0)) for i in range(frames)]
    b = io.BytesIO()
    ims[0].save(b, "GIF", save_all=True, append_images=ims[1:])
    return b.getvalue()


def test_mac_send_images_group_flow1():
    chat = "c" + "9" * 32
    c = SendFlowClient({"function.chatroom.multiple.image.grouping": "Y"}, [])
    c.device = MacDevice("mac")
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "I1", "x-line-message-gid": "GIDX"})]
                    + [FakeResp(201, {"x-obs-oid": f"I{i}"}) for i in range(2, 7)])
    m = NM.NativeMedia(c, http=http)
    j = _jpeg_bytes()
    items = [j, j, j, b"text", _gif(), j]
    names = ["a.jpg", "b.jpg", "c.jpg", "d.txt", "e.gif", "f.jpg"]
    res = m.send_images(chat, items, True, names)
    assert [r["id"] for r in res] == ["I1", "I2", "I3", "I4", "I5", "I6"] and not c.sent and not c.asked
    metas = []
    for _, url, headers, kw in http.reqs:
        assert url == "https://obs.line-apps.com/r/talk/m/reqseq"
        metas.append(_talk_meta_map(headers["x-talk-meta"]) if "x-talk-meta" in headers else None)
        if "x-talk-meta" in headers:
            assert list(headers)[:3] == ["x-talk-meta", "x-line-mid", "x-line-access"]
    assert metas[:3] == [{"GID": "0", "GSEQ": "1", "GTOTAL": "3"}, {"GID": "GIDX", "GSEQ": "2", "GTOTAL": "3"},
                         {"GID": "GIDX", "GSEQ": "3", "GTOTAL": "3"}]
    assert metas[3:] == [None, None, None]          # a file, an animated GIF, a lone image
    assert [r["content_type"] for r in res] == [1, 1, 1, 14, 1, 1]
    assert [json.loads(kw["content"].split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0])["reqseq"]
            for _, _, _, kw in http.reqs] == ["41", "42", "43", "44", "45", "46"]
    # grouping off in the configMap: no group metadata
    c = SendFlowClient({}, [])
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "A"}), FakeResp(201, {"x-obs-oid": "B"})])
    NM.NativeMedia(c, http=http).send_images(chat, [j, j], True, ["a.jpg", "b.jpg"])
    assert all("x-talk-meta" not in h for _, _, h, _ in http.reqs)
    # the first answer without x-line-message-gid: the rest is not sent
    c = SendFlowClient({"function.chatroom.multiple.image.grouping": "Y"}, [])
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "A"}), FakeResp(201, {"x-obs-oid": "B"})])
    raises(RuntimeError, NM.NativeMedia(c, http=http).send_images, chat, [j, j], True, ["a.jpg", "b.jpg"])
    assert len(http.reqs) == 1
    # standard quality: refused before anything is sent
    http = FakeHTTP([])
    raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send_images, chat, [j, j], False, ["a.jpg", "b.jpg"])
    assert not http.reqs


class GroupFlow2Client(Flow2Client):
    def __init__(self, gid="GIDX"):
        super().__init__()
        self.gid, self.n = gid, 0

    def send_message(self, to, text=None, *, content_type=0, metadata=None, **kw):
        self.sent.append((to, text, content_type, dict(metadata)))
        self.n += 1
        resp = {"GID": self.gid} if self.gid else {}
        return {"id": f"MSG{self.n}", "contentMetadata": dict(metadata), "responseContentMetadata": resp}


def test_mac_send_images_group_flow2():
    chat = "u" + "9" * 32
    c = GroupFlow2Client()
    c.cmap["function.chatroom.multiple.image.grouping"] = "Y"
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": f"O{i}"}) for i in range(6)])
    res = NM.NativeMedia(c, http=http).send_images(chat, [_jpeg_bytes()] * 3, True, ["a.jpg", "b.jpg", "c.jpg"])
    assert [r["id"] for r in res] == ["MSG1", "MSG2", "MSG3"] and len(http.reqs) == 6
    metas = [m for _, _, _, m in c.sent]
    # first image: GID "0"; the rest: the GID of the first sendMessage response (0x101fbe5f8)
    assert [m["GID"] for m in metas] == ["0", "GIDX", "GIDX"]
    assert [m["GSEQ"] for m in metas] == ["1", "2", "3"] and {m["GTOTAL"] for m in metas} == {"3"}
    assert all(m["SID"] == "emi" and m["OID"] for m in metas)
    # no GID in the first response → stop after the first image (the app stays paused)
    c = GroupFlow2Client(gid=None)
    c.cmap["function.chatroom.multiple.image.grouping"] = "Y"
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": f"O{i}"}) for i in range(4)])
    e = raises(RuntimeError, NM.NativeMedia(c, http=http).send_images, chat, [_jpeg_bytes()] * 2, True,
               ["a.jpg", "b.jpg"])
    assert "no contentMetadata GID" in str(e) and len(c.sent) == 1


def test_mac_audio_flow2_pieces():
    assert NM.mac_audio_transcode_plan("a.m4a", 16000, 16000) is None
    assert NM.mac_audio_transcode_plan("a.M4A", 12000, 8000) == {"format": "aac", "channels": 1,
                                                                 "sample_rate": 8000, "bitrate": 12000}
    assert NM.mac_audio_transcode_plan("a.m4a", 16000.5, 8000)["bitrate"] == 14000
    assert NM.mac_audio_transcode_plan("a.m4a", 12000, 22050) == {"format": "aac", "channels": 1,
                                                                  "sample_rate": 16000, "bitrate": 12000}
    assert NM.mac_audio_transcode_plan("a.mp3", 128000, 44100)["bitrate"] == 14000
    assert NM.mac_audio_transcode_plan("a.wav", 0, 8000)["bitrate"] == 14000
    meta = NM.mac_audio_flow2_metadata(1500, 99, "OA")
    assert list(meta) == ["e2eeVersion", "SID", "DURATION", "FILE_SIZE", "OID"] and meta["SID"] == "ema"


def test_mac_send_audio_flow2():
    if not (NM.mac_ff("ffmpeg") and NM.mac_ff("ffprobe")):
        print("  (skipped: ffmpeg not installed)")
        return
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp()
    chat = "u" + "6" * 32

    def client(flag="Y"):
        c = Flow2Client()
        c.cmap = {"function.media.message.flow.v2.audio": "Y", "function.video.transcoding": flag}
        c.answers = [{"flowMap": {3: 2}, "cacheTtlMillis": 60000}]
        return c

    def part(body):
        return body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--------b122508----", 1)[0]

    src = os.path.join(tmp, "s.mp3")
    subprocess.run([NM.mac_ff("ffmpeg"), "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1.5:sample_rate=44100", "-ac", "2", "-b:a", "128k", src], check=True)
    data = open(src, "rb").read()
    # transcoding off → refused (no OID in the app's message)
    c, http = client("N"), FakeHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, data, "voice.mp3")
    assert "no OID" in str(e) and not http.reqs
    # mp3 → M4A AAC mono 16 kHz 14 kbit/s, upload name l<UUID>_<UUID>_encrypted
    c, http = client(), FakeHTTP([FakeResp(201, {"x-obs-oid": "OIDA"})])
    res = NM.NativeMedia(c, http=http).send(chat, data, "voice.mp3")
    assert res["flow"] == 2 and res["content_type"] == 3 and res["transcoded"]["sample_rate"] == 16000
    (m1, u1, h1, k1), = http.reqs
    assert u1.startswith("https://obs.line-apps.com/r/talk/ema/reqid-")
    assert res["upload_name"].startswith("l") and len(res["upload_name"].split("_")[0]) == 37
    assert ('{"type":"file","ver":"2.0","name":"%s"}' % res["upload_name"]).encode() in k1["content"]
    _, _, ct, meta = c.sent[0]
    assert ct == 3 and list(meta) == ["e2eeVersion", "SID", "DURATION", "FILE_SIZE", "OID", "ENC_KM"]
    m4a = NM.decrypt_media(part(k1["content"]), meta["ENC_KM"])
    assert meta["FILE_SIZE"] == str(len(m4a)) and m4a[4:12] == b"ftypM4A "
    assert abs(int(meta["DURATION"]) - 1500) < 100
    p = os.path.join(tmp, "o.m4a")
    open(p, "wb").write(m4a)
    info = json.loads(subprocess.run([NM.mac_ff("ffprobe"), "-v", "error", "-show_entries",
                                      "stream=codec_name,channels,sample_rate", "-of", "json", p],
                                     capture_output=True, check=True).stdout)["streams"][0]
    assert info["codec_name"] == "aac" and info["channels"] == 1 and info["sample_rate"] == "16000"
    # a small .m4a is sent as is (name from the original)
    c, http = client(), FakeHTTP([FakeResp(201, {"x-obs-oid": "OIDB"})])
    res = NM.NativeMedia(c, http=http).send(chat, m4a, "small.m4a")
    assert res["transcoded"] is None and res["upload_name"].startswith("small_")
    assert NM.decrypt_media(part(http.reqs[0][3]["content"]), c.sent[0][3]["ENC_KM"]) == m4a


def test_mac_no_video_file_preview_download():
    for ct in (2, 3, 14):
        e = raises(NM.MediaUnsupported, NM.mac_download_target, {"id": "1", "contentType": ct, "contentMetadata": {}},
                   True)
        assert "never downloads a preview" in str(e)


# ── Mac flow-2 video, other containers (AUDIT_MAC_MEDIA §15) ──

def test_mac_thumb_pieces():
    import io
    from PIL import Image
    assert NM.mac_thumb_size(1280, 720) == (499, 281)            # measured AVFoundation output
    assert NM.mac_thumb_size(333, 777) == (214, 499) and NM.mac_thumb_size(640, 1138) == (281, 499)
    assert NM.mac_thumb_size(320, 240) == (320, 240) and NM.mac_thumb_size(500, 500) == (500, 500)
    assert NM.mac_thumb_size(384, 288) == (384, 288)
    ex = NM.mac_thumb_exif(499, 281)
    assert ex.hex() == ("4578696600004d4d002a00000008000187690004000000010000001a000000000002a00200040000000100"
                        "0001f3a0030004000000010000011900000000")
    jpg = NM.mac_thumb_jpeg(Image.new("RGB", (499, 281), (90, 120, 200)), hd=True)
    segs, scan = NM._mac_jpeg_segments(jpg)
    assert [s[:2].hex() for s in segs] == ["ffe0", "ffe1", "ffe2", "ffc0", "ffc4", "ffc4", "ffc4", "ffc4",
                                           "ffdb", "ffdb", "ffdd"]
    assert segs[0][4:] == b"JFIF\x00\x01\x01\x00\x00\x48\x00\x48\x00\x00"
    assert segs[1][4:] == ex and [len(s) - 2 for s in segs[4:8]] == [31, 181, 31, 181]
    assert segs[3][4:] == bytes.fromhex("08011901f303012200021101031101")   # 4:2:0
    assert segs[10][4:] == struct.pack(">H", 32)                                         # one MCU row
    im = Image.open(io.BytesIO(jpg))
    assert im.size == (499, 281) and [list(im.quantization[i]) for i in (0, 1)] == [list(t) for t in NM.MAC_THUMB_QTABLES]
    assert len(im.info["icc_profile"]) == 660
    assert len(Image.open(io.BytesIO(NM.mac_thumb_jpeg(Image.new("RGB", (8, 8)), hd=False))).info["icc_profile"]) == 616
    meta = NM.mac_video_flow2_metadata(1234, 999, "OIDV")
    assert list(meta) == ["e2eeVersion", "SID", "DURATION", "FILE_SIZE", "OID"] and meta["SID"] == "emv"
    import hashlib
    h = hashlib.sha1(b"obs.line-apps.com/r/talk/emv/lABC").hexdigest()
    assert NM.mac_preview_encrypted_name("lABC", "emv").startswith(h[1:] + "_")


def _mac_ff_make(tmp, name, *args):
    import subprocess
    out = os.path.join(tmp, name)
    prefix = [] if sys.platform == "win32" else ["nice", "-n", "19"]
    subprocess.run([*prefix, NM.mac_ff("ffmpeg"), "-v", "error", "-nostdin", "-y", *args, out],
                   check=True, capture_output=True, timeout=120)
    return Path(out).read_bytes()


def test_mac_ffprobe_containers():
    if not (NM.mac_ff("ffmpeg") and NM.mac_ff("ffprobe")):
        print("  (skipped: ffmpeg not installed)")
        return
    import tempfile
    tmp = tempfile.mkdtemp()
    sine = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2"]
    vid = ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=2"]
    wav = _mac_ff_make(tmp, "a.wav", *sine)
    assert NM.mac_classify(wav, "a.wav") == {"kind": "audio", "duration_ms": 2000, "seconds": 2.0, "container": "wav"}
    mp3 = _mac_ff_make(tmp, "a.mp3", *sine, "-c:a", "libmp3lame")
    c = NM.mac_classify(mp3, "a.mp3")
    assert c["kind"] == "audio" and c["container"] == "mp3" and 2000 <= c["duration_ms"] <= 2100
    ac3 = _mac_ff_make(tmp, "a.ac3", *sine, "-c:a", "ac3")
    c = NM.mac_classify(ac3, "a.ac3")
    assert c["kind"] == "audio" and c["duration_ms"] in (2020, 2054)       # whole 1536-sample frames
    mpg = _mac_ff_make(tmp, "v.mpg", *vid, "-c:v", "mpeg1video")
    c = NM.mac_classify(mpg, "v.mpg")
    assert c["kind"] == "video" and c["container"] == "mpeg" and 1900 <= c["duration_ms"] <= 2100
    ts = _mac_ff_make(tmp, "v.ts", *vid, "-c:v", "mpeg2video")
    assert NM.mac_classify(ts, "v.ts")["kind"] == "video"
    for name in ("v.avi", "v.mkv", "v.flv"):                # AVFoundation does not open these → FILE
        data = _mac_ff_make(tmp, name, *vid, "-c:v", "mpeg4" if name != "v.flv" else "flv")
        c = NM.mac_classify(data, name)
        assert c["kind"] == "file" and "AVFoundation does not open" in c["reason"]
    # the pure MP4 path stays first
    assert NM.mac_classify(_mac_mp4(1000), "clip.mp4")["container"] == "mp4"
    # flow 1 sends an MP3 as audio with its duration
    chat = "c" + "6" * 32
    cl = SendFlowClient({}, [])
    cl.device = MacDevice("mac")
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "A3"})])
    res = NM.NativeMedia(cl, http=http).send(chat, mp3, "/x/song.mp3")
    assert res["content_type"] == 3 and res["flow"] == 1
    body = http.reqs[0][3]["content"]
    assert ('"type":"audio"' in body.decode("utf-8", "replace") and
            ('"audlen":"%d"' % res["duration_ms"]).encode() in body and ("Content-Type: " + NM.mac_mime("song.mp3")).encode() in body)


def test_mac_send_video_flow2():
    import io
    from PIL import Image
    if not (NM.mac_ff("ffmpeg") and NM.mac_ff("ffprobe")):
        print("  (skipped: ffmpeg not installed)")
        return
    import tempfile
    tmp = tempfile.mkdtemp()
    chat = "u" + "5" * 32

    def client():
        c = Flow2Client()
        c.cmap = {"function.media.message.flow.v2.video": "Y"}
        c.answers = [{"flowMap": {2: 2}, "cacheTtlMillis": 60000}]
        return c

    def part(body):
        return body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--------b122508----", 1)[0]

    for name, args, size in (
            ("clip.mp4", ["-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=2", "-c:v", "mpeg4", "-g", "9"],
             (499, 281)),
            ("clip.mpg", ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-c:v", "mpeg1video"],
             (320, 240))):
        data = _mac_ff_make(tmp, name, *args)
        c = client()
        http = FakeHTTP([FakeResp(201, {"x-obs-oid": "VOID"}), FakeResp(201, {"x-obs-oid": "VOID__ud-preview"}),
                         FakeResp(201, {"x-obs-oid": "VOID__ud-hash"})])
        res = NM.NativeMedia(c, http=http).send(chat, data, "/x/" + name)
        assert res["flow"] == 2 and res["content_type"] == 2 and res["oid"] == "VOID" and res["id"] == "MSG2"
        (_, u1, h1, k1), (_, u2, _, k2), (_, u3, _, k3) = http.reqs
        assert u1.startswith("https://obs.line-apps.com/r/talk/emv/reqid-")
        assert u2 == "https://obs.line-apps.com/r/talk/emv/VOID__ud-preview"
        assert u3 == "https://obs.line-apps.com/r/talk/emv/VOID__ud-hash"
        base = name.split(".")[0]
        up, pn, hn = res["upload_name"], res["preview_name"], res["hash_name"]
        assert up.startswith(base + "_") and up.endswith("_encrypted") and hn.startswith(base + "_") and hn.endswith("_hash")
        assert len(pn.split("_")[0]) == 39
        for body, n in ((k1["content"], up), (k2["content"], pn), (k3["content"], hn)):
            assert ('{"type":"file","ver":"2.0","name":"%s"}' % n).encode() in body
            assert ('filename="%s"\r\nContent-Type: application/octet-stream' % n).encode() in body
        to, text, ct, meta = c.sent[0]
        assert ct == 2 and list(meta) == ["e2eeVersion", "SID", "DURATION", "FILE_SIZE", "OID", "ENC_KM"]
        assert meta["SID"] == "emv" and meta["FILE_SIZE"] == str(len(data)) and meta["OID"] == "VOID"
        assert meta["DURATION"] == str(res["duration_ms"]) and "FILE_NAME" not in meta
        enc = part(k1["content"])
        assert NM.decrypt_media(enc, meta["ENC_KM"], True) == data           # the original container, hashed
        ct_ = enc[:-32]
        import hashlib
        assert part(k3["content"]) == b"".join(hashlib.sha256(ct_[i:i + NM.CHUNK]).digest()
                                               for i in range(0, len(ct_), NM.CHUNK))
        thumb = NM.decrypt_media(part(k2["content"]), meta["ENC_KM"])        # kind 3: no hash
        im = Image.open(io.BytesIO(thumb))
        assert im.format == "JPEG" and im.size == size
    # thumbnail failure → refused before any upload (no FILE fallback)
    orig = NM.mac_video_thumbnail
    NM.mac_video_thumbnail = lambda *a: (_ for _ in ()).throw(NM.MediaUnsupported("thumbnail failed"))
    try:
        c = client()
        http = FakeHTTP([])
        raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _mac_mp4(1000), "v.mp4")
        assert not http.reqs and not c.sent
    finally:
        NM.mac_video_thumbnail = orig
    # a chat that does not encrypt videos: refused before the upload
    c = Flow2Client({"allowedTypes": [0, 1], "specVersion": 2})
    c.cmap = {"function.media.message.flow.v2.video": "Y"}
    c.answers = [{"flowMap": {2: 2}, "cacheTtlMillis": 60000}]
    http = FakeHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, _mac_mp4(1000), "v.mp4")
    assert "plain-text" in str(e) and not http.reqs


# ── Mac video transcoding, function.video.transcoding = Y (AUDIT_MAC_MEDIA §18) ──

def test_mac_video_policy():
    pm = NM.mac_video_policy_map
    assert pm("width=1280,height=720,bitrate=2.5,audio_bitrate=128,profile=main") == {
        "width": "1280", "height": "720", "bitrate": "2.5", "audio_bitrate": "128", "profile": "main"}
    assert pm("a,b=1=2,,width=1,width=2, height=3") == {"b": "1", "width": "2", " height": "3"}
    assert pm("") == {} and pm(None) == {} and pm("k=") == {"k": ""}
    p = NM.mac_video_policy(None)                                   # defaults
    assert (p["width"], p["height"], p["max_width"], p["max_height"]) == (960, 540, 960, 540)
    assert p["video_limit"] == 1800000 and p["audio_limit"] == 96000
    assert p["profile_name"] == "baseline" and p["profile"] == ""   # "baseline" ≠ "base" → @""
    p = NM.mac_video_policy("width=1280,height=720,bitrate=2.5,audio_bitrate=128,profile=MAIN")
    assert (p["max_width"], p["max_height"], p["video_limit"], p["audio_limit"], p["profile"]) == \
        (1280, 720, 2500000, 128000, "main")
    p = NM.mac_video_policy("width=600,height=2000,profile=high")   # floor 640×480 (either side)
    assert (p["max_width"], p["max_height"], p["profile"]) == (640, 480, "high")
    p = NM.mac_video_policy("width=x,bitrate=fast,profile= base")   # present but not a number → 0
    assert p["width"] == 0 and p["video_limit"] == 0 and (p["max_width"], p["max_height"]) == (640, 480)
    assert p["profile"] == ""                                       # no trimming
    assert NM.mac_video_policy("height= 720 ")["height"] == 720 and NM.mac_video_policy("width=1.5")["width"] == 0


def _vprobe(**kw):
    p = {"fourcc": "avc1", "profile_idc": 77, "width": 960, "height": 540, "rotation": 0, "square_pixels": True,
         "video_bitrate": 1_000_000.0, "audio_tracks": 1, "audio_bitrate": 64000.0, "sample_rate": 44100,
         "channels": 2}
    p.update(kw)
    return p


def test_mac_video_transcode_plan():
    plan = NM.mac_video_transcode_plan
    main = NM.mac_video_policy("profile=main")
    assert plan("a.mp4", _vprobe(), main) is None                   # everything fits → keep the original
    assert plan("a.mp4", _vprobe(video_bitrate=1_800_000.0, audio_bitrate=96000.0, audio_tracks=0), main) is None
    for name, kw in (("a.MP4", {}), ("a.mov", {}), ("a.mp4", {"fourcc": "hvc1"}),
                     ("a.mp4", {"video_bitrate": 1_800_001.0}), ("a.mp4", {"profile_idc": 100}),
                     ("a.mp4", {"width": 961}), ("a.mp4", {"height": 541}), ("a.mp4", {"audio_bitrate": 96001.0})):
        assert plan(name, _vprobe(**kw), main) is not None, (name, kw)
    # default policy: profile @"" — only profile_idc 88 / 101 (→ @"") can be kept
    dflt = NM.mac_video_policy(None)
    assert plan("a.mp4", _vprobe(profile_idc=88), dflt) is None and plan("a.mp4", _vprobe(), dflt) is not None
    t = plan("a.mp4", _vprobe(profile_idc=66), dflt)
    assert t["profile"] == "" and "@\"\"" in NM.mac_video_transcode_refusal(_vprobe(), t)
    # size: coded (rotation already swapped) → QSize::scaled(KeepAspectRatio) only when over the box
    t = plan("a.mp4", _vprobe(width=1080, height=1920), main)
    assert (t["width"], t["height"]) == (303, 540)
    t = plan("a.mp4", _vprobe(width=1280, height=720), main)
    assert (t["width"], t["height"]) == (960, 540)
    t = plan("a.mov", _vprobe(width=320, height=240), main)
    assert (t["width"], t["height"]) == (320, 240)
    # video bit rate: source when below the limit, else limit − 100000
    assert plan("a.mov", _vprobe(video_bitrate=1_234_567.8), main)["video_bitrate"] == 1234567
    assert plan("a.mp4", _vprobe(video_bitrate=1_800_000.0, fourcc="x"), main)["video_bitrate"] == 1700000
    assert plan("a.mp4", _vprobe(video_bitrate=5e6), NM.mac_video_policy("bitrate=2.5,profile=main"))[
        "video_bitrate"] == 2400000
    # audio: source channels / rate; bit rate source if 0 < r < limit else limit − 8000; then ≥ 66000
    a = plan("a.mov", _vprobe(audio_bitrate=128000.0, channels=1, sample_rate=48000), main)["audio"]
    assert a == {"channels": 1, "sample_rate": 48000, "bitrate": 88000}
    assert plan("a.mov", _vprobe(audio_bitrate=32000.0), main)["audio"]["bitrate"] == 66000
    assert plan("a.mov", _vprobe(audio_bitrate=80000.5), main)["audio"]["bitrate"] == 80000
    assert plan("a.mov", _vprobe(audio_bitrate=0.0), main)["audio"]["bitrate"] == 88000
    assert plan("a.mov", _vprobe(audio_tracks=0), main)["audio"] is None
    assert NM.mac_video_transcode_refusal(_vprobe(), plan("a.mov", _vprobe(), main)) is None
    assert "non-square" in NM.mac_video_transcode_refusal(_vprobe(square_pixels=False), plan("a.mov", _vprobe(), main))


def test_mac_send_video_transcoded():
    if not (NM.mac_ff("ffmpeg") and NM.mac_ff("ffprobe")):
        print("  (skipped: ffmpeg not installed)")
        return
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp()
    chat = "u" + "4" * 32
    policy = "width=640,height=480,bitrate=0.3,profile=main"
    src = _mac_ff_make(tmp, "src.mp4", "-f", "lavfi", "-i", "testsrc=size=704x400:rate=10:duration=1", "-f", "lavfi",
                       "-i", "sine=frequency=440:sample_rate=22050:duration=1", "-c:v", "libx264", "-profile:v", "high",
                       "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", "-b:a", "48k", "-shortest")
    orig_ms = NM.mac_classify(src, "src.mp4")["duration_ms"]

    def ffinfo(blob):
        p = os.path.join(tmp, "o.mp4")
        open(p, "wb").write(blob)
        return json.loads(subprocess.run([NM.mac_ff("ffprobe"), "-v", "error", "-show_streams", "-of", "json", p],
                                         capture_output=True, check=True).stdout)["streams"]

    def part(body):
        return body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--------b122508----", 1)[0]

    # default policy (profile "baseline" → @""): a transcode is needed → refused, nothing sent
    c, http = SendFlowClient({"function.video.transcoding": "Y"}, []), FakeHTTP([])
    e = raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, src, "clip.mp4")
    assert "NSInvalidArgumentException" in str(e) and not http.reqs
    # everything fits (profile high, default box 960×540) → the original as is
    c = SendFlowClient({"function.video.transcoding": "Y", "function.video.transcoding.policy": "profile=high"}, [])
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "V0"})])
    res = NM.NativeMedia(c, http=http).send(chat, src, "clip.mp4")
    assert "transcoded" not in res and src in http.reqs[0][3]["content"] and b'"name":"clip.mp4"' in http.reqs[0][3]["content"]
    # flow 1: box 640×480 → 704×400 scaled to 640×363 (odd → coded 640×364), main 4.1, 30 fps, AAC mono 22050
    c = SendFlowClient({"function.video.transcoding": "Y", "function.video.transcoding.policy": policy}, [])
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "V1"})])
    res = NM.NativeMedia(c, http=http).send(chat, src, "clip.mp4")
    t = res["transcoded"]
    src_rate = NM.mac_video_probe(src, "clip.mp4")["video_bitrate"]
    assert (t["width"], t["height"], t["profile"]) == (640, 363, "main")
    assert t["video_bitrate"] == (int(src_rate) if src_rate < 300000 else 200000)
    assert t["audio"]["channels"] == 1 and t["audio"]["sample_rate"] == 22050 and t["audio"]["bitrate"] == 66000
    name = res["name"]
    assert name.startswith("l") and name.endswith(".mp4") and len(name) == 41
    body = http.reqs[0][3]["content"]
    assert ('"name":"%s"' % name).encode() in body and ('filename="%s"' % name).encode() in body
    assert ('"audlen":"%d","duration":"%d"}' % (orig_ms, orig_ms)).encode() in body       # the original's
    out = part(body)
    assert out != src and len(out) == res["size"]
    v, a = ffinfo(out)
    assert v["codec_name"] == "h264" and v["profile"] == "Main" and v["level"] == 41
    assert (v["width"], v["height"], v["r_frame_rate"]) == (640, 364, "30/1")
    assert a["codec_name"] == "aac" and a["channels"] == 1 and a["sample_rate"] == "22050"
    # flow 2: thumbnail from the original, main / hash = the output (baseName l<UUID>), DURATION / FILE_SIZE of it
    c = Flow2Client()
    c.cmap = {"function.media.message.flow.v2.video": "Y", "function.video.transcoding": "Y",
              "function.video.transcoding.policy": policy}
    c.answers = [{"flowMap": {2: 2}, "cacheTtlMillis": 60000}]
    http = FakeHTTP([FakeResp(201, {"x-obs-oid": "VOID"}), FakeResp(201, {"x-obs-oid": "VOID__ud-preview"}),
                     FakeResp(201, {"x-obs-oid": "VOID__ud-hash"})])
    res = NM.NativeMedia(c, http=http).send(chat, src, "/x/clip.mp4")
    assert res["flow"] == 2 and res["transcoded"]["height"] == 363
    up, hn = res["upload_name"], res["hash_name"]
    assert up.startswith("l") and up.split("_")[0] == hn.split("_")[0] and len(up.split("_")[0]) == 37
    (_, _, _, k1), (_, _, _, k2), _ = http.reqs
    meta = c.sent[0][3]
    out = NM.decrypt_media(part(k1["content"]), meta["ENC_KM"], True)
    assert out != src and meta["FILE_SIZE"] == str(len(out)) == str(res["size"])
    assert meta["DURATION"] == str(NM.mac_classify(out, "x.mp4")["duration_ms"]) == str(res["duration_ms"])
    from PIL import Image
    import io
    thumb = Image.open(io.BytesIO(NM.decrypt_media(part(k2["content"]), meta["ENC_KM"])))
    assert thumb.size == NM.mac_thumb_size(704, 400)                       # from the original
    # ffmpeg missing → refused
    with NoFF():
        c = SendFlowClient({"function.video.transcoding": "Y", "function.video.transcoding.policy": policy}, [])
        http = FakeHTTP([])
        raises(NM.MediaUnsupported, NM.NativeMedia(c, http=http).send, chat, src, "clip.mp4")
        assert not http.reqs


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native media offline tests passed")
