import base64
import json
import os
import re
import tempfile
import time
from pathlib import Path

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]

from _out import ROOT, write

import httpx

from src.android import client as AC
from src.android import config as A
from src.android.settings import AndroidAccountState, device_file, state_file
from src.common.thrift import types
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields
from src.native import media as NM
from src.native.transport import NativeTransport

MEDIA = Path(os.environ["MEDIA_FIXTURES"])
NOW = [1_800_000_000.0]
ME = "u" + "0" * 32
PEER = "u" + "1" * 32
GROUP = "c" + "2" * 32
SQUARE = "m" + "3" * 32
TRANSCODED = b"TRANSCODED-VIDEO-BYTES" * 40
FLOW_ALL = {"function.media.message.flow.v2.image": "Y", "function.media.message.flow.v2.video": "Y",
            "function.media.message.flow.v2.audio": "Y", "function.media.message.flow.v2.file": "Y"}

time.time = lambda: NOW[0]
_counter = [0]


def urandom(n):
    out = bytes((_counter[0] + i) & 0xFF for i in range(n))
    _counter[0] += n
    return out


os.urandom = urandom

NM.android_transcode_video = lambda data, info, policy, tools=None: {"args": [], "data": TRANSCODED}
NM.android_video_frame = lambda data, duration, tools=None: (MEDIA / "frame_1920x1080.png").read_bytes()
NM.android_video_tools = lambda: ("ffmpeg", "ffprobe")

SYMBOL = re.compile(r"\b[a-z]{1,3}\d{1,3}[./$][A-Za-z0-9]")
PAREN = re.compile(r" \((?:[^()]|\([^()]*\))*\)")


def clean(text):
    if text == NM.ANDROID_VIDEO_V2_OFF:
        return "@V2_OFF"
    text = text.replace(" (ffmpeg standing in for MediaCodec)", " by the OS media framework")
    text = text.replace("re-encoded with ffmpeg to", "re-encoded by the OS media framework to")
    return PAREN.sub(lambda m: "" if SYMBOL.search(m.group(0)) else m.group(0), text)


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def exc(name, code):
    return reply(name, [[12, 1, [[8, 1, code], [11, 2, "x"]]]])


class Log:
    def __init__(self, script):
        self.events = []
        self.script = {k: list(v) for k, v in script.items()}

    def next(self, kind, default):
        queue = self.script.get(kind)
        return queue.pop(0) if queue else default


class Resp:
    def __init__(self, content, status=200, headers=None):
        self.content, self.status_code, self.text = content, status, ""
        self.headers = headers or {}


class Legy:
    def __init__(self, log):
        self.log, self.tokens = log, 0

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        _read_struct(r)
        if name == "acquireEncryptedAccessToken":
            self.tokens += 1
            default = reply(name, [[11, 0, f"3600\x1eOBS-TOKEN-{self.tokens}"]])
        elif name == "determineMediaMessageFlow":
            default = reply(name, [[12, 0, [[13, 1, [8, 8, {1: 1, 2: 1, 3: 1, 14: 1}]], [10, 2, 60000]]]])
        else:
            raise AssertionError(name)
        body = self.log.next(name, default)
        self.log.events.append({"kind": "rpc", "path": url.split("legy.line-apps.com", 1)[1], "method": name,
                                "body": content.hex(), "reply": body.hex()})
        return Resp(body)

    def post_exact(self, url, content, headers, timeout=None):
        status, rh = self.log.next("copy", (200, {"x-obs-oid": "COPIED-OID"}))
        self.log.events.append({"kind": "copy", "path": url.split("legy.line-apps.com", 1)[1],
                                "headers": [list(h) for h in headers], "body": content.decode("ascii"),
                                "timeout": timeout, "reply": {"status": status, "headers": list(rh.items())}})
        return Resp(b"", status, rh)


def obs_handler(log):
    def handle(request):
        status, rh, body = log.next("obs", (201, {"x-obs-oid": "OID-NEW", "x-obs-hash": "HASH"}, b""))
        log.events.append({"kind": "obs", "method": request.method, "url": str(request.url),
                           "headers": [[k.decode(), v.decode()] for k, v in request.headers.raw],
                           "body": base64.b64encode(request.content).decode(),
                           "reply": {"status": status, "headers": list(rh.items()),
                                     "body": base64.b64encode(body).decode()}})
        return httpx.Response(status, headers=rh, content=body)
    return handle


def use_tmp(tmp: Path):
    A.TOKENS_FILE = tmp / "android_tokens.json"
    A.CERT_FILE = tmp / "android_sqr_cert"
    A.E2EE_KEYS_FILE = tmp / "android_e2ee_keys.json"
    A.DB_KEYS_FILE = tmp / "android_db_keys.json"
    device_file(A.TOKENS_FILE).write_text(json.dumps({"android_id": "0123456789abcdef"}))


def state():
    return AndroidAccountState(state_file(A.TOKENS_FILE), ME)


def jsonable(v):
    if isinstance(v, bytes):
        return {"bytes": base64.b64encode(v).decode()}
    if isinstance(v, dict):
        return {k: jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    return v


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def run(fn):
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        AC._REQ_SEQ.clear()
        AC._STARTED.clear()
        _counter[0] = 0
        NOW[0] = 1_800_000_000.0
        spec = fn()
        setup = {"config": spec.get("config", {}), "obs_cache": spec.get("obs_cache", []),
                 "media_flow": spec.get("media_flow", []), "refusal": spec.get("refusal"),
                 "density": spec.get("density")}
        if setup["config"]:
            state().apply_configurations(1, setup["config"])
        for table, row in setup["obs_cache"]:
            state().obs_cache_put(table, row)
        for chat, flows, expires in setup["media_flow"]:
            state().save_media_flow(chat, flows, expires)
        if setup["density"]:
            os.environ["LINE_ANDROID_DENSITY_DPI"] = str(setup["density"])
        else:
            os.environ.pop("LINE_ANDROID_DENSITY_DPI", None)
        log = Log(spec.get("script", {}))
        legy = Legy(log)
        c = AC.AndroidClient("TOKEN", ME, transport=NativeTransport(client=legy, device=A.ANDROID_TABLET),
                             e2ee=False)
        sends = list(spec.get("sends", []))

        def send_message(to, text=None, *, content_type=0, metadata=None, require_encrypted=False, seq=None,
                         forward_from=None, **kw):
            assert text is None and require_encrypted and not kw
            answer = sends.pop(0) if sends else {"id": "SENT-ID", "createdTime": 1700000000000,
                                                 "contentMetadata": {**metadata, "e2eeVersion": "2"}}
            log.events.append({"kind": "send", "to": to, "content_type": content_type,
                               "metadata": [[k, v] for k, v in metadata.items()], "seq": seq,
                               "forward_from": forward_from, "reply": answer})
            return answer

        if not spec.get("real_client"):
            c.send_message = send_message
            c.v2_media_refusal = lambda to, ct: setup["refusal"]
        http = httpx.Client(http2=False, timeout=120, transport=httpx.MockTransport(obs_handler(log)))
        for name in list(http.headers.keys()):
            http.headers.pop(name, None)
        media = NM.NativeMedia(c, http=http)
        results = []
        for call in spec["calls"]:
            NOW[0] = call.get("now", NOW[0])
            prepared = []
            orig = (NM.android_standard_image, NM.android_original_image, NM.android_thumbnail)

            def capture(f, slot):
                def inner(data, *a):
                    out = f(data, *a)
                    if slot == "body":
                        prepared.append({"source": base64.b64encode(data).decode(), "body": out})
                    else:
                        prepared[-1]["thumb"] = out
                    return out
                return inner

            NM.android_standard_image = capture(orig[0], "body")
            NM.android_original_image = capture(orig[1], "body")
            NM.android_thumbnail = capture(orig[2], "thumb")
            try:
                out = {"ok": jsonable(run_call(media, call))}
            except Exception as e:  # noqa: BLE001
                out = {"error": clean(str(e)), "type": type(e).__name__}
            finally:
                NM.android_standard_image, NM.android_original_image, NM.android_thumbnail = orig
            if prepared:
                call["prepared"] = [{k: (base64.b64encode(v).decode() if isinstance(v, bytes) else v)
                                     for k, v in p.items()} for p in prepared]
            results.append(out)
        path = state_file(A.TOKENS_FILE)
        rec = json.loads(path.read_text()).get(ME, {}) if path.exists() else {}
        return {"name": fn.__name__, "setup": setup, "calls": spec["calls"], "results": results,
                "events": log.events,
                "after": {"obs_cache": rec.get("obsCache") or {}, "media_flow": rec.get("mediaFlow") or {}}}


def run_call(media, call):
    op = call["op"]
    if op == "send":
        data = (MEDIA / call["file"]).read_bytes() if call.get("file") else base64.b64decode(call.get("data", ""))
        res = media.send(call["to"], data, call.get("name", call.get("file", "")),
                         "original" if call.get("original", True) else "standard", call.get("as_file", False))
    elif op == "images":
        res = media.send_images(call["to"], [(MEDIA / f).read_bytes() for f in call["files"]], call["original"])
        return [clean_result(r) for r in res]
    elif op == "download":
        out = media.download(call["message"], call.get("preview", False), call.get("max_bytes", 100 * 1024 * 1024))
        return {**out, "data": base64.b64encode(out["data"]).decode()}
    elif op == "forward":
        res = media.forward_android_media(call["message"], call["to"])
    elif op == "talk_forward":
        from types import SimpleNamespace
        from src.android.backend import AndroidBackend
        backend = SimpleNamespace(c=media.c, mid=ME)
        res = AndroidBackend.forward_message(backend, call["from"], call["message"], call["to"])
    else:
        raise AssertionError(op)
    return clean_result(res)


def clean_result(res):
    res = {k: v for k, v in res.items() if k != "ffmpeg_args" and v is not None}
    res["notes"] = [clean(n) for n in res.get("notes", [])]
    return res


def jpg(name="small_640x480.jpg"):
    return {"op": "send", "to": PEER, "file": name}


@case
def image_v1_standard():
    return {"calls": [{**jpg(), "original": False}]}


@case
def image_v1_original():
    return {"calls": [{**jpg("exif3_300x200.jpg"), "original": True}]}


@case
def image_v1_png_group_chat():
    return {"calls": [{"op": "send", "to": GROUP, "file": "exif_20x10.png", "original": True}]}


@case
def image_v1_retry_after_401():
    return {"script": {"obs": [(401, {}, b""), (201, {"x-obs-oid": "OID-2"}, b"")]}, "calls": [jpg()]}


@case
def image_v1_401_twice():
    return {"script": {"obs": [(401, {}, b""), (401, {}, b"")]}, "calls": [jpg()]}


@case
def image_v1_server_error():
    return {"script": {"obs": [(500, {}, b"")]}, "calls": [jpg()]}


@case
def image_v1_without_oid():
    return {"script": {"obs": [(201, {}, b"")]}, "calls": [jpg()]}


@case
def image_square():
    return {"config": FLOW_ALL, "calls": [{**jpg(), "to": SQUARE}]}


@case
def image_v2():
    return {"config": FLOW_ALL,
            "script": {"determineMediaMessageFlow": [reply("determineMediaMessageFlow",
                                                           [[12, 0, [[13, 1, [8, 8, {1: 2, 2: 1}]],
                                                                     [10, 2, 86400000]]]])]},
            "calls": [{**jpg(), "original": False}]}


@case
def image_v2_original_premium():
    return {"config": {**FLOW_ALL, "function.premium.common.service": "Y",
                       "function.premium.common.mute_message": "Y"},
            "media_flow": [[PEER, {"image": 2, "video": 1, "audio": 1, "file": 1}, 1_800_000_000_000 + 5000]],
            "sends": [{"id": "77", "createdTime": 1700000000001,
                       "contentMetadata": {"OID": "OID-NEW", "e2eeVersion": "2", "ENC_KM": "x"}}],
            "calls": [{**jpg("exif3_300x200.jpg"), "original": True}]}


@case
def image_v2_refused():
    return {"config": FLOW_ALL, "refusal": "the chat negotiated as not encrypted",
            "media_flow": [[PEER, {"image": 2, "video": 1, "audio": 1, "file": 1}, 1_800_000_000_000 + 5000]],
            "calls": [jpg()]}


@case
def image_flow_failed():
    return {"config": FLOW_ALL,
            "media_flow": [[PEER, {"image": 2, "video": 1, "audio": 1, "file": 1}, 1_800_000_000_000 - 1]],
            "script": {"determineMediaMessageFlow": [exc("determineMediaMessageFlow", 20)]},
            "calls": [jpg()]}


@case
def image_flow_empty_answer():
    return {"config": FLOW_ALL,
            "script": {"determineMediaMessageFlow": [reply("determineMediaMessageFlow", [])]},
            "calls": [jpg()]}


def v1_row(body_file, original=True, chat_type=0):
    body = NM.strip_private_exif((MEDIA / body_file).read_bytes()) if original else None
    return ["message_content_obs_id_cache", {"file_hash": NM.android_file_hash(body),
                                             "sampled_data_hash": NM.android_sampled_hash(body),
                                             "obs_id": "CACHED-OBS", "chat_type": chat_type}]


def v2_row(body, sid="emi"):
    return ["message_content_encryption_cache", {"file_hash": NM.android_file_hash(body),
                                                 "sampled_data_hash": NM.android_sampled_hash(body),
                                                 "key_material": base64.b64encode(b"K" * 32).decode(),
                                                 "server_message_id": "555", "space_id": sid,
                                                 "object_id": "CACHED-OID", "file_size": 1234}]


@case
def image_v1_copy():
    return {"obs_cache": [v1_row("small_640x480.jpg", chat_type=1)],
            "script": {"copy": [(200, {"x-obs-oid": "COPY-1", "x-line-message-gid": "G"})]},
            "calls": [jpg()]}


@case
def image_v1_copy_fallback():
    return {"obs_cache": [v1_row("small_640x480.jpg")], "script": {"copy": [(500, {})]}, "calls": [jpg()]}


@case
def image_v1_copy_401_twice():
    return {"obs_cache": [v1_row("small_640x480.jpg")], "script": {"copy": [(401, {}), (401, {})]},
            "calls": [jpg()]}


def v2_flow():
    return {"config": FLOW_ALL,
            "media_flow": [[PEER, {"image": 2, "video": 2, "audio": 2, "file": 2}, 1_800_000_000_000 + 5000]]}


@case
def image_v2_copy():
    body = NM.strip_private_exif((MEDIA / "small_640x480.jpg").read_bytes())
    return {**v2_flow(), "obs_cache": [v2_row(body)], "script": {"copy": [(200, {"x-obs-oid": "NEW-OID"})]},
            "calls": [jpg()]}


@case
def image_v2_copy_without_oid():
    body = NM.strip_private_exif((MEDIA / "small_640x480.jpg").read_bytes())
    return {**v2_flow(), "obs_cache": [v2_row(body)], "script": {"copy": [(200, {})]}, "calls": [jpg()]}


@case
def group_v1():
    return {"script": {"obs": [(201, {"x-obs-oid": "G1", "x-line-message-gid": "GID-9"}, b""),
                               (201, {"x-obs-oid": "G2"}, b""), (201, {"x-obs-oid": "G3"}, b"")]},
            "calls": [{"op": "images", "to": GROUP, "original": True,
                       "files": ["small_640x480.jpg", "exif3_300x200.jpg", "plain_20x10.bmp"]}]}


@case
def group_v1_square_without_gid():
    return {"script": {"obs": [(201, {"x-obs-oid": "G1"}, b"")]},
            "calls": [{"op": "images", "to": SQUARE, "original": False,
                       "files": ["small_640x480.jpg", "exif3_300x200.jpg"]}]}


@case
def group_v2():
    return {**v2_flow(),
            "sends": [{"id": "101", "createdTime": 1, "contentMetadata": {"GID": "x"},
                       "responseContentMetadata": {"GID": "SERVER-GID"}},
                      {"id": "102", "createdTime": 2, "contentMetadata": {}}],
            "calls": [{"op": "images", "to": PEER, "original": True,
                       "files": ["small_640x480.jpg", "exif8_300x200.jpg"]}]}


@case
def image_too_few():
    return {"calls": [{"op": "images", "to": PEER, "original": True, "files": ["small_640x480.jpg"]}]}


@case
def image_bad_chat():
    return {"calls": [{**jpg(), "to": "x123"}]}


@case
def animated_refused():
    return {"calls": [{**jpg("animated.gif")}]}


@case
def not_sendable():
    return {"calls": [{"op": "send", "to": PEER, "data": base64.b64encode(b"plain text").decode(), "name": "a.txt"}]}


@case
def voice_v1():
    return {"calls": [{"op": "send", "to": PEER, "file": "voice.m4a"}]}


@case
def voice_v2():
    return {**v2_flow(), "calls": [{"op": "send", "to": PEER, "file": "voice.m4a"}]}


@case
def voice_square():
    return {"calls": [{"op": "send", "to": SQUARE, "file": "voice.m4a"}]}


@case
def video_v1():
    return {"config": {"function.video.transcoding.policy": "width=1280,height=720,bitrate=2"},
            "calls": [{"op": "send", "to": PEER, "file": "land_audio.mp4"}]}


@case
def video_v1_copy():
    data = (MEDIA / "rot90.mp4").read_bytes()
    return {"obs_cache": [["message_content_obs_id_cache", {"file_hash": NM.android_file_hash(data),
                                                             "sampled_data_hash": NM.android_sampled_hash(data),
                                                             "obs_id": "VID", "chat_type": 0}]],
            "calls": [{"op": "send", "to": PEER, "file": "rot90.mp4"}]}


@case
def video_v2():
    return {**v2_flow(), "density": 320, "calls": [{"op": "send", "to": PEER, "file": "cover.mp4"}]}


@case
def video_v2_hash_retry():
    return {**v2_flow(), "density": 480,
            "script": {"obs": [(201, {"x-obs-oid": "V"}, b""), (201, {}, b""), (500, {}, b""), (201, {}, b"")]},
            "calls": [{"op": "send", "to": PEER, "file": "portrait_silent.mp4"}]}


@case
def video_v2_copy():
    data = (MEDIA / "cover.mp4").read_bytes()
    return {**v2_flow(), "density": 160, "obs_cache": [v2_row(data, "emv")],
            "calls": [{"op": "send", "to": PEER, "file": "cover.mp4"}]}


@case
def video_v2_without_density():
    return {**v2_flow(), "calls": [{"op": "send", "to": PEER, "file": "cover.mp4"}]}


WHITELIST = {"function.file.extension.whitelist": "pdf,txt,zip"}


@case
def file_v1():
    return {"config": WHITELIST,
            "calls": [{"op": "send", "to": PEER, "as_file": True, "name": "dir/report.PDF",
                       "data": base64.b64encode(b"%PDF-1.4 fake").decode()}]}


@case
def file_v1_image_as_file():
    return {"config": {"function.file.extension.whitelist": "jpg"},
            "calls": [{"op": "send", "to": GROUP, "as_file": True, "file": "small_640x480.jpg"}]}


@case
def file_v2():
    return {**v2_flow(), "config": {**FLOW_ALL, **WHITELIST},
            "calls": [{"op": "send", "to": PEER, "as_file": True, "name": "notes.txt",
                       "data": base64.b64encode(b"hello file").decode()}]}


@case
def file_refused_extension():
    return {"config": WHITELIST,
            "calls": [{"op": "send", "to": PEER, "as_file": True, "name": "run.exe",
                       "data": base64.b64encode(b"MZ").decode()},
                      {"op": "send", "to": SQUARE, "as_file": True, "name": "noext",
                       "data": base64.b64encode(b"x").decode()}]}


@case
def file_without_name():
    return {"calls": [{"op": "send", "to": PEER, "as_file": True, "name": "dir/",
                       "data": base64.b64encode(b"x").decode()}]}


def message(ct, meta, mid="4242"):
    return {"id": mid, "contentType": ct, "contentMetadata": meta}


@case
def download_v1_and_cache():
    msg = message(1, {"OBS_POP": "b7"})
    return {"script": {"obs": [(200, {"content-type": "image/jpeg"}, b"JPEGDATA"),
                               (200, {"content-type": "image/jpeg"}, b"PREVIEW")]},
            "calls": [{"op": "download", "message": msg}, {"op": "download", "message": msg},
                      {"op": "download", "message": msg, "preview": True}]}


@case
def download_e2ee_video():
    km = base64.b64encode(bytes(range(32))).decode()
    plain = b"VIDEO" * 30000
    enc = NM.encrypt_media(plain, km, is_video=True)
    msg = message(2, {"e2eeVersion": "2", "ENC_KM": km, "SID": "emv", "OID": "OBJ"})
    return {"script": {"obs": [(200, {"content-type": "video/mp4"}, enc),
                               (200, {}, NM.encrypt_media(b"THUMB", km))]},
            "calls": [{"op": "download", "message": msg}, {"op": "download", "message": msg, "preview": True}]}


@case
def download_errors():
    return {"script": {"obs": [(404, {}, b""), (401, {}, b""), (403, {}, b""), (200, {}, b"0123456789")]},
            "calls": [{"op": "download", "message": message(14, {})},
                      {"op": "download", "message": message(3, {}, "43")},
                      {"op": "download", "message": message(2, {"OBS_POP": "p"}, "44")},
                      {"op": "download", "message": message(1, {}, "45"), "max_bytes": 5},
                      {"op": "download", "message": message(0, {})},
                      {"op": "download", "message": message(3, {}), "preview": True},
                      {"op": "download", "message": {**message(1, {"e2eeVersion": "2"}), "chunks": ["a"]}},
                      {"op": "download", "message": message(1, {"e2eeVersion": "2", "ENC_KM": "k"})}]}


@case
def download_override():
    return {"script": {"obs": [(200, {"content-type": "image/png"}, b"OBS"), (200, {}, b"CDN")]},
            "calls": [{"op": "download", "message": message(1, {"DOWNLOAD_URL": "https://OBS.line-apps.com/x/y"})},
                      {"op": "download", "message": message(1, {"PREVIEW_URL": "https://cdn.example.com/p.jpg"}),
                       "preview": True}]}


@case
def token_refresh_after_lifetime():
    msg = message(14, {})
    return {"script": {"obs": [(200, {}, b"A"), (200, {}, b"B"), (200, {}, b"C")]},
            "calls": [{"op": "download", "message": message(14, {}, "1")},
                      {"op": "download", "message": message(14, {}, "2"), "now": 1_800_000_000.0 + 3419},
                      {"op": "download", "message": msg, "now": 1_800_000_000.0 + 3421}]}


@case
def forward_v1_video():
    return {"calls": [{"op": "forward", "to": GROUP,
                       "message": message(2, {"DURATION": "1500", "FILE_SIZE": "99", "OBS_POP": "x"}, "9001")},
                      {"op": "forward", "to": PEER, "message": message(1, {"MEDIA_CONTENT_INFO": "{}"}, "9002")},
                      {"op": "forward", "to": PEER, "message": message(14, {"FILE_NAME": "a.pdf"}, 9003)}]}


@case
def forward_v1_copy_failed():
    return {"script": {"copy": [(403, {})]},
            "calls": [{"op": "forward", "to": PEER, "message": message(1, {}, "9001")}]}


@case
def forward_v2_file():
    return {**v2_flow(),
            "sends": [{"id": "8888", "createdTime": 1700000000002, "contentMetadata": {"e2eeVersion": "2"}}],
            "calls": [{"op": "forward", "to": PEER,
                       "message": message(14, {"FILE_NAME": "a.pdf", "FILE_SIZE": "321", "ENC_KM": "S00=",
                                               "OID": "SRC-OID", "SID": "emf", "e2eeVersion": "2"}, "9100")},
                      {"op": "forward", "to": PEER,
                       "message": message(2, {"DURATION": "0", "FILE_SIZE": "x", "ENC_KM": "S00=",
                                              "OID": "SRC2", "SID": "emv"}, "9101")}]}


@case
def forward_refusals():
    enc = {"ENC_KM": "S00=", "OID": "O", "SID": "emi"}
    return {**v2_flow(), "refusal": "no E2EE keys are loaded for this account",
            "calls": [{"op": "forward", "to": SQUARE, "message": message(1, {})},
                      {"op": "forward", "to": PEER, "message": message(7, {})},
                      {"op": "forward", "to": PEER, "message": message(1, {}, "0")},
                      {"op": "forward", "to": PEER, "message": message(1, {"DOWNLOAD_URL": "https://x"})},
                      {"op": "forward", "to": PEER, "message": message(1, {})},
                      {"op": "forward", "to": PEER, "message": message(1, {"OID": "O", "SID": "emi"})},
                      {"op": "forward", "to": PEER, "message": message(1, enc)},
                      {"op": "forward", "to": GROUP, "message": message(1, enc)}]}


@case
def forward_v2_into_v1_chat():
    return {"calls": [{"op": "forward", "to": PEER,
                       "message": message(1, {"ENC_KM": "S00=", "OID": "O", "SID": "emi"})}]}


@case
def talk_forward_v1():
    return {"real_client": True, "script": {"copy": [(401, {}), (200, {"x-obs-oid": "70001"}),
                                                     (200, {"x-obs-oid": "70002"}), (200, {"x-obs-oid": "70003"})]},
            "calls": [{"op": "talk_forward", "from": PEER, "to": GROUP, "message": message(1, {}, "3001")},
                      {"op": "talk_forward", "from": PEER, "to": GROUP,
                       "message": message(2, {"DURATION": "12345"}, "3002")},
                      {"op": "talk_forward", "from": GROUP, "to": PEER,
                       "message": message(14, {"FILE_NAME": "r.pdf", "FILE_SIZE": "10"}, "3003")}]}


@case
def talk_forward_refusals():
    enc = {"ENC_KM": "S00=", "OID": "O", "SID": "emi", "e2eeVersion": "2"}
    return {**v2_flow(), "real_client": True,
            "calls": [{"op": "talk_forward", "from": PEER, "to": PEER, "message": message(1, enc, "3001")},
                      {"op": "talk_forward", "from": PEER, "to": PEER, "message": message(1, {}, "3002")},
                      {"op": "talk_forward", "from": SQUARE, "to": PEER, "message": message(1, {}, "3003")},
                      {"op": "talk_forward", "from": PEER, "to": PEER, "message": message(2, {}, "x")}]}


def main():
    cases = [run(fn) for fn in CASES]
    write("media_flow.json", {"me": ME, "now": 1_800_000_000.0, "transcoded": base64.b64encode(TRANSCODED).decode(),
                              "cases": cases})


if __name__ == "__main__":
    main()
