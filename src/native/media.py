"""
Images / files over OBS (obs.line-apps.com) for the native client.

Same object store and layout as the Chrome extension — the app binary builds
"%s://%s/r/%s/%s/%s" (/r/talk/{sid}/{oid}) and has __ud-preview, reqid-, x-obs-oid,
X-Talk-Meta, object_info.obs, ENC_KM, MEDIA_CONTENT_INFO and the same media crypto
(CommLib::E2EEUtil extractHKDF "FileEncryption" / encryptByAes256Ctr / chunked HMAC).

Not yet confirmed against the app (checked on the first live run):
  * the upload-parameters header — the Chrome flow's "X-Obs-Params" has no literal in the app;
  * OBS auth — we use acquireEncryptedAccessToken(featureType 2) like the extension.

Flows (decided per chat by determineMediaMessageFlow, as in the extension):
  V1  sendMessage (plain) → upload /r/talk/m/{messageId}
  V2  encrypt → upload /r/talk/{emi|emv|ema|emf}/reqid-<uuid> (server returns x-obs-oid)
      → upload {oid}__ud-preview → E2EE sendMessage with ENC_KM/SID/OID in the encrypted body
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac as _hmac
import json
import mimetypes
import os
import re
import struct
import time
import uuid
from typing import TYPE_CHECKING

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..media import CONTENT_IMAGE, obs_params, prepare
from . import config

if TYPE_CHECKING:
    from .client import NativeClient

OBS_BASE = "https://obs.line-apps.com"
MEDIA_CONTENT_TYPES = {1: "image", 2: "video", 3: "audio", 14: "file"}
V2_SID = {1: "emi", 2: "emv", 3: "ema", 14: "emf"}
MEDIA_FLOW_FLAGS_CT = {1, 2, 3, 14}
CHUNK = 131072


def _keys(km_b64: str) -> tuple[bytes, bytes, bytes]:
    okm = HKDF(hashes.SHA256(), 76, salt=b"", info=b"FileEncryption").derive(base64.b64decode(km_b64))
    return okm[:32], okm[32:64], okm[64:]


def encrypt_media(data: bytes, km_b64: str, is_video: bool = False) -> bytes:
    enc, mac, nonce = _keys(km_b64)
    e = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\0\0\0\0")).encryptor()
    ct = e.update(data) + e.finalize()
    signed = b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK)) if is_video else ct
    return ct + _hmac.new(mac, signed, hashlib.sha256).digest()


def decrypt_media(blob: bytes, km_b64: str, is_video: bool = False) -> bytes:
    enc, mac, nonce = _keys(km_b64)
    if len(blob) < 32:
        raise ValueError("media blob too short")
    ct, tag = blob[:-32], blob[-32:]
    signed = b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK)) if is_video else ct
    if not _hmac.compare_digest(_hmac.new(mac, signed, hashlib.sha256).digest(), tag):
        raise ValueError("E2EE_HMAC_NOT_MATCHED: media integrity check failed")
    d = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\0\0\0\0")).decryptor()
    return d.update(ct) + d.finalize()


def talk_meta(message_id: str) -> str:
    """X-Talk-Meta: base64(JSON{"message": base64(TBinary Message{4: id, 27: []})})."""
    mid = str(message_id).encode()
    buf = (b"\x0b" + struct.pack(">h", 4) + struct.pack(">i", len(mid)) + mid
           + b"\x0f" + struct.pack(">h", 27) + b"\x0c" + struct.pack(">i", 0) + b"\x00")
    inner = base64.b64encode(buf).decode()
    return base64.b64encode(json.dumps({"message": inner}, separators=(",", ":")).encode()).decode()


def media_path(message: dict, preview: bool = False) -> str:
    meta = message.get("contentMetadata") or {}
    q = f"?p={meta['OBS_POP']}" if meta.get("OBS_POP") else ""
    if meta.get("e2eeVersion") and meta.get("ENC_KM"):
        sid = meta.get("SID") or "m"
        oid = meta.get("OID") or message["id"]
        return f"/r/talk/{sid}/{oid}{'__ud-preview' if preview else ''}{q}"
    try:
        info = json.loads(meta.get("MEDIA_CONTENT_INFO") or "{}")
    except ValueError:
        info = {}
    tid = "/preview" if preview else ("/original" if info.get("category") == "original" else "")
    return f"/r/talk/m/{message['id']}{tid}{q}"


class NativeMedia:
    CACHE_BYTES = 64 * 1024 * 1024

    def __init__(self, client: "NativeClient", http: httpx.Client | None = None):
        self.c = client
        self.http = http or httpx.Client(http2=True, timeout=120)
        self._token: str | None = None
        self._flows: dict[str, tuple[float, dict]] = {}
        self._cache: "collections.OrderedDict" = collections.OrderedDict()

    # auth

    def _obs_token(self, renew: bool = False) -> str:
        if renew or not self._token:
            raw = self.c.acquire_encrypted_access_token(2)
            token = None
            if isinstance(raw, str):
                recs = [r.split("\x1f") for r in raw.split("\x1e")]
                token = recs[1][0] if len(recs) > 1 and recs[1] and recs[1][0] else None
                token = token or (raw if "\x1e" not in raw else None)
            if not token:
                raise RuntimeError(f"unexpected acquireEncryptedAccessToken response: {str(raw)[:60]!r}")
            self._token = token
        return self._token

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"user-agent": config.user_agent(), "x-line-application": config.app_name(),
             "x-line-access": self._obs_token()}
        h.update(extra or {})
        return h

    def _request(self, method: str, url: str, extra: dict | None = None, **kw) -> httpx.Response:
        """One retry on network / 5xx, token renew once on 401 (as the extension's OBS client)."""
        renewed = False
        for attempt in range(3):
            try:
                r = self.http.request(method, url, headers=self._headers(extra), **kw)
            except httpx.TransportError:
                if attempt >= 1:
                    raise
                time.sleep(1)
                continue
            if r.status_code == 401 and not renewed:
                renewed = True
                self._obs_token(renew=True)
                continue
            if r.status_code >= 500 and attempt == 0:
                time.sleep(1)
                continue
            return r
        return r

    # download

    def download(self, message: dict, preview: bool = False, max_bytes: int = 100 * 1024 * 1024) -> dict:
        meta = message.get("contentMetadata") or {}
        ct = message.get("contentType")
        if ct not in MEDIA_CONTENT_TYPES:
            raise ValueError(f"not a media message (contentType {ct})")
        override = meta.get("PREVIEW_URL" if preview else "DOWNLOAD_URL")
        if override:
            r = self.http.get(override, headers={"user-agent": config.user_agent()})
            r.raise_for_status()
            return {"data": r.content, "mime": r.headers.get("content-type"), "encrypted": False, "path": override}
        km = meta.get("ENC_KM")
        if meta.get("e2eeVersion") and not km and (message.get("chunks") or message.get("_e2eeError")):
            raise ValueError("message is still encrypted; decrypt it first")
        path = media_path(message, preview)
        key = (path, km)
        if key in self._cache:
            self._cache.move_to_end(key)
            return {**self._cache[key], "cached": True}
        r = self._request("GET", OBS_BASE + path, {"x-talk-meta": talk_meta(message["id"])} if km else None)
        if r.status_code == 404:
            raise FileNotFoundError("media no longer available on the server (expired or deleted)")
        r.raise_for_status()
        if len(r.content) > max_bytes:
            raise ValueError(f"media too large ({len(r.content)} bytes)")
        data = decrypt_media(r.content, km, is_video=(ct == 2 and not preview)) if km else r.content
        out = {"data": data, "mime": r.headers.get("content-type"), "encrypted": bool(km), "path": path}
        self._cache[key] = out
        while sum(len(v["data"]) for v in self._cache.values()) > self.CACHE_BYTES and len(self._cache) > 1:
            self._cache.popitem(last=False)
        return out

    # upload / send

    def upload(self, sid: str, oid: str, data: bytes, params_b64: str, content_type: str | None = None) -> httpx.Response:
        extra = {"x-obs-params": params_b64}
        if content_type:
            extra["content-type"] = content_type
        r = self._request("POST", f"{OBS_BASE}/r/talk/{sid}/{oid}", extra, content=data, timeout=300)
        r.raise_for_status()
        return r

    def flow(self, chat_mid: str, content_type: int) -> int:
        e2ee = self.c.e2ee
        info = e2ee.negotiate(chat_mid) if e2ee else None
        if not info or (info.get("specVersion") or 0) < 2 or content_type not in (info.get("allowedTypes") or []):
            return 1
        hit = self._flows.get(chat_mid)
        if not hit or hit[0] < time.time():
            res = self.c.determine_media_message_flow(chat_mid) or {}
            ttl = int(res.get("cacheTtlMillis") or 86_400_000) / 1000
            hit = self._flows[chat_mid] = (time.time() + ttl, res.get("flowMap") or {})
        fm = hit[1]
        return int(fm.get(str(content_type), fm.get(content_type, 1)) or 1)

    def send(self, to: str, data: bytes, name: str, photo_resolution: str = "original", as_file: bool = False) -> dict:
        att = prepare(data, name, photo_resolution, as_file)
        ct = att.content_type
        flow = self.flow(to, ct)
        meta: dict = {}
        if ct == CONTENT_IMAGE:
            if att.media_content_info:
                meta["MEDIA_CONTENT_INFO"] = json.dumps(att.media_content_info, separators=(",", ":"))
        else:
            meta.update({"FILE_NAME": att.name, "FILE_SIZE": str(len(att.data))})

        if flow != 2:
            res = self.c.send_message(to, None, content_type=ct, metadata=meta, _plain=True)
            msg_id = res.get("id")
            if not msg_id or str(msg_id).startswith("local-"):
                raise RuntimeError(f"sendMessage returned no id: {res}")
            up_name = att.name if (ct != CONTENT_IMAGE or att.original) else re.sub(r"\.[^.]+$", "", att.name) + ".jpg"
            mime = mimetypes.guess_type(att.name)[0] or "application/octet-stream"
            try:
                self.upload("m", msg_id, att.data, obs_params(
                    up_name, "image" if ct == CONTENT_IMAGE else "file",
                    "original" if (ct == CONTENT_IMAGE and att.original) else None), content_type=mime)
            except Exception:
                try:
                    self.c.unsend_message(msg_id)
                except Exception:
                    pass
                raise
            return {**res, "flow": 1, "content_type": ct, "name": att.name, "notes": att.notes}

        km = base64.b64encode(os.urandom(32)).decode()
        sid = V2_SID[ct]
        r = self.upload(sid, f"reqid-{uuid.uuid4()}", encrypt_media(att.data, km),
                        obs_params(str(int(time.time() * 1000)), "file"))
        oid = r.headers.get("x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload returned no x-obs-oid")
        if att.preview is not None:
            self.upload(sid, f"{oid}__ud-preview", encrypt_media(att.preview, km),
                        obs_params(att.preview_name, "file"), content_type="image/jpeg")
            meta["MEDIA_THUMB_INFO"] = json.dumps(att.preview_size, separators=(",", ":"))
        meta.update({"ENC_KM": km, "SID": sid, "OID": oid, "FILE_NAME": att.name})
        if ct == CONTENT_IMAGE:
            meta["FILE_SIZE"] = str(len(att.data))
        res = self.c.send_message(to, None, content_type=ct, metadata=meta)
        return {**res, "flow": 2, "content_type": ct, "name": att.name, "notes": att.notes}
