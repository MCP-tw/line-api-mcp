"""Offline tests for sending media: V1 / V2 request sequence, headers, metadata, encryption.

No network: requests are captured by a fake session. Uses the real LTSM WASM for the E2EE
message part (two curve keys + real-format gateway mids, as in test_e2ee_offline.py).
"""
import base64
import copy
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
import src.chrome.client as CC  # noqa: E402
from src.chrome import e2ee as M  # noqa: E402
from src.chrome.hmac import HmacSigner  # noqa: E402

signer = HmacSigner(mode="server")
ME, PEER = "UcTdsMFJRMskw7TeUtEsGPnO9Rw1nNVK0dE1TtONcbvE", "UcA8EW5NVl0Eb4ESpY2Uy9LimzvDzNxGUcLbYueauUww"
keys = {m: signer.ltsm("curve_generate") for m in (ME, PEER)}
pub = {m: signer.ltsm("key_public", key=h) for m, h in keys.items()}
KEYID = {ME: 101, PEER: 202}


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Session:
    """Captures gateway + OBS requests and answers like the servers would."""

    def __init__(self, flow_map):
        self.log, self.flow_map = [], flow_map

    def post(self, url, data=None, headers=None, timeout=None):
        if "line-chrome-gw" in url:
            ep = url.rsplit("/", 1)[-1]
            params = json.loads(data)
            self.log.append(("gw", ep, params))
            if ep == "acquireEncryptedAccessToken":
                return Resp(body={"code": 0, "data": "hdr\x1eENC-TOKEN\x1fx"})
            if ep == "determineMediaMessageFlow":
                return Resp(body={"code": 0, "data": {"flowMap": self.flow_map, "cacheTtlMillis": "60000"}})
            if ep == "negotiateE2EEPublicKey":
                return Resp(body={"code": 0, "data": {"publicKey": {"keyId": KEYID[PEER], "keyData": pub[PEER]},
                                                      "allowedTypes": [0, 1, 14], "specVersion": 2}})
            if ep == "getE2EEPublicKey":
                mid, _, kid = params
                return Resp(body={"code": 0, "data": {"keyId": kid, "keyData": pub[mid]}})
            if ep == "sendMessage":
                msg = params[1]
                return Resp(body={"code": 0, "data": {**msg, "id": "900001", "createdTime": "1"}})
            if ep == "unsendMessage":
                return Resp(body={"code": 0, "data": {}})
            raise AssertionError(ep)
        self.log.append(("obs", url, headers, data))
        return Resp(headers={"x-obs-oid": "OIDXYZ"})


def make_client(flow_map, e2ee=True):
    c = CC.LineChromeClient.__new__(CC.LineChromeClient)
    c.auth_token, c._hmac, c.mid, c.profile, c._msg_seq = "t", signer, ME, {}, 1000
    c.config_map = {"function.media.message.flow.v2.image": "Y"}
    c._session = Session(flow_map)
    c.e2ee = None
    if e2ee:
        mgr = M.E2EEManager.__new__(M.E2EEManager)
        mgr.client, mgr.signer, mgr.my_mid, mgr.sequence_number = c, signer, ME, 0
        mgr._my_keys = {KEYID[ME]: keys[ME]}
        mgr._public_keys, mgr._group_keys, mgr._channels, mgr._negotiation = {}, {}, {}, {}
        c.e2ee = mgr
    return c


def jpeg(w=1600, h=1200):
    b = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 200)).save(b, "JPEG")
    return b.getvalue()


def params(h):
    return json.loads(base64.b64decode(h["X-Obs-Params"]))


# ── V1: non-E2EE chat → sendMessage first, then upload to /r/talk/m/{id} ──
c = make_client({}, e2ee=False)
res = c.send_media(PEER, jpeg(), "photo.jpg")
log = c._session.log
assert [x[1] if x[0] == "gw" else "OBS" for x in log] == ["sendMessage", "acquireEncryptedAccessToken", "OBS"], log
sent = log[0][2][1]
assert sent["contentType"] == 1 and sent["hasContent"] is True and "chunks" not in sent
assert json.loads(sent["contentMetadata"]["MEDIA_CONTENT_INFO"])["category"] == "original"
_, url, h, body = log[2]
assert url.endswith("/r/talk/m/900001"), url
assert params(h) == {"ver": "2.0", "name": "photo.jpg", "type": "image", "cat": "original"}
assert h["X-Line-Access"] == "ENC-TOKEN" and h["X-Line-Application"].startswith("CHROMEOS\t3.7.2")
assert body[:2] == b"\xff\xd8" and res["flow"] == 1
print("V1 image: sendMessage → upload /r/talk/m/{id}, params/headers OK")

c = make_client({}, e2ee=False)
c.send_media(PEER, b"%PDF-1.7 hello", "報告.pdf")
sent = c._session.log[0][2][1]
assert sent["contentType"] == 14 and sent["contentMetadata"] == {"FILE_NAME": "報告.pdf", "FILE_SIZE": "14"}
assert params(c._session.log[2][2]) == {"ver": "2.0", "name": "報告.pdf", "type": "file"}
print("V1 file: FILE_NAME/FILE_SIZE metadata, type=file OK")

c = make_client({}, e2ee=False)
c.send_media(PEER, jpeg(), "photo.png.jpg", photo_resolution="standard")
p = params(c._session.log[2][2])
assert p == {"ver": "2.0", "name": "photo.png.jpg", "type": "image"}, p   # non-original: base + .jpg
print("V1 standard image: no cat, .jpg name OK")

# ── E2EE chat, server flowMap says V1 for images → plain upload, message NOT encrypted ──
c = make_client({"1": 1})
c.send_media(PEER, jpeg(), "photo.jpg")
eps = [x[1] for x in c._session.log if x[0] == "gw"]
assert "determineMediaMessageFlow" in eps and eps.index("sendMessage") < len(eps)
sent = [x for x in c._session.log if x[0] == "gw" and x[1] == "sendMessage"][0][2][1]
assert "chunks" not in sent and "ENC_KM" not in sent["contentMetadata"]
print("E2EE chat + flowMap V1: plain media message, sendMessage before upload OK")

# ── V2: encrypted upload first (reqid → x-obs-oid), preview, then encrypted sendMessage ──
c = make_client({"1": 2})
img = jpeg()
res = c.send_media(PEER, img, "photo.jpg")
seq = [(x[1] if x[0] == "gw" else "OBS " + x[1].split("/r/talk/")[1][:14]) for x in c._session.log]
obs = [x for x in c._session.log if x[0] == "obs"]
assert obs[0][1].split("/r/talk/")[1].startswith("emi/reqid-"), obs[0][1]
assert obs[1][1].endswith("/r/talk/emi/OIDXYZ__ud-preview")
assert params(obs[0][2])["type"] == "file" and params(obs[0][2])["name"].isdigit()
assert params(obs[1][2]) == {"ver": "2.0", "name": "photo.jpg", "type": "file"}
send_idx = next(i for i, x in enumerate(c._session.log) if x[0] == "gw" and x[1] == "sendMessage")
assert send_idx > c._session.log.index(obs[1]), seq
sent = c._session.log[send_idx][2][1]
meta = sent["contentMetadata"]
assert meta["e2eeVersion"] == "2" and len(sent["chunks"]) == 5
assert "ENC_KM" not in meta and "FILE_NAME" not in meta, meta
assert meta["SID"] == "emi" and meta["OID"] == "OIDXYZ" and meta["FILE_SIZE"] == str(len(img))
assert json.loads(meta["MEDIA_THUMB_INFO"])["width"] <= 384

# receiver decrypts the message → gets ENC_KM + FILE_NAME back → decrypts the uploaded blob
peer = make_client({}).e2ee
peer.my_mid, peer._my_keys = PEER, {KEYID[PEER]: keys[PEER]}
peer.client.mid = PEER
dec = peer.decrypt_message(copy.deepcopy(sent))
km = dec["contentMetadata"]["ENC_KM"]
assert dec["contentMetadata"]["FILE_NAME"] == "photo.jpg"
assert CC.LineChromeClient.decrypt_media(obs[0][3], km) == img
pv = CC.LineChromeClient.decrypt_media(obs[1][3], km)
assert Image.open(io.BytesIO(pv)).format == "JPEG"
local = res["local_message"]  # what the MCP caches after sending: must be the decrypted view
assert local["contentMetadata"]["ENC_KM"] == km and local["id"] == "900001"
assert CC.LineChromeClient.media_path(local) == "/r/talk/emi/OIDXYZ"
print("V2 image: upload → preview → encrypted sendMessage; receiver recovers ENC_KM/FILE_NAME and decrypts OK")
print("   sequence:", seq)

# ── V1 upload failure → message is retracted ──
c = make_client({}, e2ee=False)
orig = c._session.post


def failing(url, data=None, headers=None, timeout=None):
    if "obs.line-apps.com" in url:
        c._session.log.append(("obs", url, headers, data))
        return Resp(status=413)
    return orig(url, data, headers, timeout)


c._session.post = failing
try:
    c.send_media(PEER, b"data", "a.txt")
    raise AssertionError("expected failure")
except RuntimeError:
    pass
assert c._session.log[-1][1] == "unsendMessage", c._session.log[-1]
print("V1 upload failure → empty message unsent OK")
print("ALL MEDIA TESTS PASSED")
