"""
LINE Letter Sealing (E2EE) for the Chrome gateway client.

A port of the LINE Chrome extension 3.7.2 E2EE manager (`LA` / `vm` classes in
compiled/main.js). All cryptography runs inside the extension's own LTSM WASM
module, hosted by the Node signer process (src/chrome/hmac/signer.js, `/ltsm` route);
this module only does key bookkeeping, API calls and chunk (de)serialisation.

Key material:
  - Your own E2EE private keys come from the QR login: the phone sends its key
    chain encrypted to a Curve25519 key we generate (see `unwrap_login_key_chain`).
    They are exported and stored in ~/.line-client/e2ee_keys.json (0600).
  - Peer public keys and group shared keys are fetched from the server on demand
    and cached in memory only.

Message format (contentMetadata.e2eeVersion = "2"):
  chunks = base64 of [salt(16), ciphertext, nonce(12), senderKeyId(4 BE), receiverKeyId(4 BE)]
  plaintext = JSON {"text": ..., "location": ..., "REPLACE": ...}
"""

from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .client import LineChromeClient
    from .hmac import HmacSigner


KEY_STORE = Path.home() / ".line-client" / "e2ee_keys.json"

DEFAULT_SPEC_VERSION = 2
KEY_VERSION = 1

# ContentType values that may be E2EE-encrypted (NONE, IMAGE, VIDEO, AUDIO, FILE, LOCATION).
# Only text (0) and location (15) carry their payload in the encrypted body;
# media goes through a separate OBS flow that this module does not implement.
ENCRYPTABLE_CONTENT_TYPES = {0, 15}
MEDIA_CONTENT_TYPES = {1, 2, 3, 14}   # sent encrypted only in the V2 media flow (ENC_KM present)
MEDIA_FLOW_V1, MEDIA_FLOW_V2 = 1, 2
MEDIA_FLOW_FLAGS = {1: "function.media.message.flow.v2.image", 2: "function.media.message.flow.v2.video",
                    3: "function.media.message.flow.v2.audio", 14: "function.media.message.flow.v2.file"}
DECRYPTABLE_CONTENT_TYPES = {0, 1, 2, 3, 14, 15}

# TalkException codes
NOT_FOUND = 5
E2EE_RECREATE_GROUP_KEY = 99

TO_TYPE_USER = 0


class E2EEError(Exception):
    pass


class NotE2EEChat(E2EEError):
    """The peer / group has no usable E2EE key; send in plaintext."""


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _b64d(s: str) -> bytes:
    return base64.b64decode(s)


def _int_be(n: int, size: int = 4) -> bytes:
    return int(n).to_bytes(size, "big")


def _talk_code(exc: Exception) -> int | None:
    """Extract TalkException.code from an APIError raised by LineChromeClient._call."""
    data = getattr(exc, "data", None)
    if isinstance(data, dict):
        return data.get("code")
    return None


# ── Key store ──

def load_stored_keys(mid: str) -> dict[int, dict]:
    if not KEY_STORE.exists():
        return {}
    try:
        data = json.loads(KEY_STORE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {int(k): v for k, v in data.get(mid, {}).items()}


def save_stored_keys(mid: str, keys: dict[int, dict]) -> None:
    KEY_STORE.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if KEY_STORE.exists():
        try:
            data = json.loads(KEY_STORE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    existing = data.get(mid, {})
    existing.update({str(k): v for k, v in keys.items()})
    data[mid] = existing
    KEY_STORE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(KEY_STORE, stat.S_IRUSR | stat.S_IWUSR)


def remove_stored_keys(mid: str) -> bool:
    """Forget an account's exported E2EE keys (logout)."""
    if not KEY_STORE.exists():
        return False
    try:
        data = json.loads(KEY_STORE.read_text(encoding="utf-8"))
    except Exception:
        return False
    if mid not in data:
        return False
    del data[mid]
    KEY_STORE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(KEY_STORE, stat.S_IRUSR | stat.S_IWUSR)
    return True


def unwrap_login_key_chain(signer: "HmacSigner", curve_key: int, meta_data: dict) -> dict[int, dict]:
    """
    Decrypt the E2EE key chain delivered in qrCodeLoginV2's `metaData`.

    curve_key: LTSM handle from signer.ltsm("curve_generate") whose public key was
               put into the QR URL as `secret`.
    Returns {keyId: exported_key} ready for save_stored_keys().
    """
    if not meta_data or "keyId" not in meta_data:
        raise E2EEError(f"Login metaData has no E2EE key chain (errorCode={meta_data and meta_data.get('errorCode')})")
    if meta_data.get("errorCode") not in (None, "SUCCESS"):
        raise E2EEError(f"Login metaData errorCode={meta_data.get('errorCode')}")

    channel = signer.ltsm("create_channel", key=curve_key, peerPublicKey=meta_data["publicKey"])
    try:
        handles = signer.ltsm("unwrap_key_chain", channel=channel, keyChain=meta_data["encryptedKeyChain"])
    finally:
        signer.ltsm("channel_free", channel=channel)

    out: dict[int, dict] = {}
    for h in handles:
        info = signer.ltsm("key_info", key=h)
        out[int(info["keyId"])] = signer.ltsm("key_export", key=h)
        signer.ltsm("key_free", key=h)
    return out


# ── Manager ──

class E2EEManager:
    """Encrypts outgoing and decrypts incoming Letter Sealing messages."""

    def __init__(self, client: "LineChromeClient"):
        self.client = client
        self.signer = client._hmac
        self.my_mid: str = client.mid
        self.sequence_number = 0

        self._my_keys: dict[int, int] = {}                       # keyId -> LTSM handle
        self._public_keys: dict[str, dict[int, dict]] = {}      # mid -> keyId -> {keyId, keyData, allowedTypes, specVersion}
        self._group_keys: dict[str, dict[int, dict]] = {}       # chatMid -> groupKeyId -> {handle, ...}
        self._channels: dict[tuple, int] = {}                   # cache key -> LTSM channel handle
        self._negotiation: dict[str, dict | None] = {}          # chatMid -> {specVersion, allowedTypes} | None (plain)

        self._load_my_keys()

    # ── setup ──

    def _load_my_keys(self) -> None:
        stored = load_stored_keys(self.my_mid)
        if not stored:
            raise E2EEError(
                "No E2EE keys stored for this account. Re-run QR login "
                "(scripts/qr_login_standalone.py) to receive the key chain."
            )
        for key_id, exported in stored.items():
            self._my_keys[key_id] = self.signer.ltsm("key_load", exported=exported)

    @property
    def latest_my_key_id(self) -> int:
        return max(self._my_keys)

    def check_has_latest_key(self) -> bool:
        """Compare our stored keys with the server's list (getE2EEPublicKeysEx)."""
        server_keys = self.client._call("getE2EEPublicKeysEx", [False, 1]) or []
        if not server_keys:
            return False
        return max(k["keyId"] for k in server_keys) <= self.latest_my_key_id

    # ── public keys ──

    def _add_public_key(self, mid: str, pk: dict, allowed_types=None, spec_version=None) -> dict:
        slot = self._public_keys.setdefault(mid, {})
        prev = slot.get(pk["keyId"], {})
        entry = {
            **pk,
            "allowedTypes": allowed_types if allowed_types is not None else prev.get("allowedTypes"),
            "specVersion": spec_version if spec_version is not None else prev.get("specVersion"),
        }
        slot[pk["keyId"]] = entry
        return entry

    def fetch_public_key(self, mid: str, key_id: int) -> dict:
        if mid == self.my_mid and key_id > self.latest_my_key_id:
            raise E2EEError("Our E2EE key is outdated; re-run QR login")
        cached = self._public_keys.get(mid, {}).get(key_id)
        if cached:
            return cached
        pk = self.client._call("getE2EEPublicKey", [mid, KEY_VERSION, key_id])
        return self._add_public_key(mid, pk)

    def renew_latest_public_keys(self, chat_mid: str) -> dict:
        keys = self.client._call("getLastE2EEPublicKeys", [chat_mid]) or {}
        for mid, pk in keys.items():
            self._add_public_key(mid, pk)
        return keys

    # ── channels ──

    def _channel(self, cache_key: tuple, key_handle: int, peer_key_data: str) -> int:
        ch = self._channels.get(cache_key)
        if ch is None:
            ch = self.signer.ltsm("create_channel", key=key_handle, peerPublicKey=peer_key_data)
            self._channels[cache_key] = ch
        return ch

    def _my_key_handle(self, key_id: int | None = None) -> int:
        key_id = self.latest_my_key_id if key_id is None else key_id
        h = self._my_keys.get(key_id)
        if h is None:
            raise E2EEError(f"E2EE private key {key_id} not available; re-run QR login")
        return h

    def _user_channel(self, peer_mid: str, my_key_id: int, peer_key_id: int) -> int:
        pk = self.fetch_public_key(peer_mid, peer_key_id)
        return self._channel(("user", peer_mid, my_key_id, peer_key_id),
                             self._my_key_handle(my_key_id), pk["keyData"])

    def _group_channel(self, chat_mid: str, group_key_id: int, member_mid: str, member_key_id: int) -> int:
        gk = self.fetch_group_key(chat_mid, group_key_id)
        pk = self.fetch_public_key(member_mid, member_key_id)
        return self._channel(("group", chat_mid, group_key_id, member_mid, member_key_id),
                             gk["handle"], pk["keyData"])

    # ── group keys ──

    def _unwrap_group_key(self, chat_mid: str, sk: dict) -> dict:
        creator_pk = self.fetch_public_key(sk["creator"], sk["creatorKeyId"])
        my_key_id = sk.get("receiverKeyId") if sk.get("receiverKeyId") in self._my_keys else None
        ch = self.signer.ltsm("create_channel", key=self._my_key_handle(my_key_id),
                              peerPublicKey=creator_pk["keyData"])
        try:
            handle = self.signer.ltsm("unwrap_group_key", channel=ch,
                                      encryptedSharedKey=sk["encryptedSharedKey"])
        finally:
            self.signer.ltsm("channel_free", channel=ch)

        if chat_mid not in self._group_keys:
            self._group_keys[chat_mid] = {}
            try:
                self.renew_latest_public_keys(chat_mid)
            except Exception:
                pass
        self._group_keys[chat_mid][sk["groupKeyId"]] = {**sk, "handle": handle}
        return {"allowedTypes": sk.get("allowedTypes") or [], "specVersion": sk.get("specVersion") or DEFAULT_SPEC_VERSION}

    def fetch_group_key(self, chat_mid: str, group_key_id: int) -> dict:
        gk = self._group_keys.get(chat_mid, {}).get(group_key_id)
        if gk:
            return gk
        sk = self.client._call("getE2EEGroupSharedKey", [KEY_VERSION, chat_mid, group_key_id])
        self._unwrap_group_key(chat_mid, sk)
        return self._group_keys[chat_mid][group_key_id]

    def renew_latest_group_key(self, chat_mid: str) -> dict:
        try:
            sk = self.client._call("getLastE2EEGroupSharedKey", [KEY_VERSION, chat_mid])
        except Exception as e:
            if _talk_code(e) == NOT_FOUND:
                return self.register_group_key(chat_mid)
            raise
        return self._unwrap_group_key(chat_mid, sk)

    def register_group_key(self, chat_mid: str) -> dict:
        """Create a new group shared key and distribute it to all members (same as the extension)."""
        group_key = self.signer.ltsm("curve_generate")
        members = self.renew_latest_public_keys(chat_mid)
        if not members:
            raise NotE2EEChat(f"{chat_mid}: no member public keys")
        mids, key_ids, wrapped = [], [], []
        for mid, pk in members.items():
            ch = self.signer.ltsm("create_channel", key=self._my_key_handle(), peerPublicKey=pk["keyData"])
            try:
                wrapped.append(self.signer.ltsm("wrap_group_key", channel=ch, groupKey=group_key))
            finally:
                self.signer.ltsm("channel_free", channel=ch)
            mids.append(mid)
            key_ids.append(pk["keyId"])
        try:
            sk = self.client._call("registerE2EEGroupKey", [KEY_VERSION, chat_mid, mids, key_ids, wrapped])
        except Exception as e:
            if _talk_code(e) == E2EE_RECREATE_GROUP_KEY:
                return self.register_group_key(chat_mid)
            raise
        finally:
            self.signer.ltsm("key_free", key=group_key)
        return self._unwrap_group_key(chat_mid, sk)

    # ── negotiation ──

    def negotiate(self, chat_mid: str, force: bool = False) -> dict | None:
        """Returns {specVersion, allowedTypes} for an E2EE chat, or None for a plaintext chat."""
        if not force and chat_mid in self._negotiation:
            return self._negotiation[chat_mid]
        try:
            if chat_mid.startswith("U"):
                res = self.client._call("negotiateE2EEPublicKey", [chat_mid])
                if not res or not res.get("publicKey"):
                    raise NotE2EEChat(chat_mid)
                allowed = res.get("allowedTypes") or []
                spec = res.get("specVersion") or DEFAULT_SPEC_VERSION
                self._add_public_key(chat_mid, res["publicKey"], allowed, spec)
                info = {"specVersion": spec, "allowedTypes": allowed}
            else:
                info = self.renew_latest_group_key(chat_mid)
        except NotE2EEChat:
            info = None
        except Exception as e:
            if _talk_code(e) is not None:  # server says: no E2EE for this chat
                info = None
            else:
                raise
        self._negotiation[chat_mid] = info
        return info

    def media_flow(self, chat_mid: str, content_type: int) -> int:
        """V1 (plain upload) or V2 (encrypted media) for a chat — 3.7.2 checkAndGetMediaMessageFlow.

        V2 only when the chat negotiated E2EE spec >= 2 allowing this type, at least one
        function.media.message.flow.v2.* config flag is "Y", and determineMediaMessageFlow's
        flowMap says 2 (cached per chat for cacheTtlMillis)."""
        import time as _t
        info = self.negotiate(chat_mid)
        if not info or (info.get("specVersion") or 0) < 2 or content_type not in (info.get("allowedTypes") or []):
            return MEDIA_FLOW_V1
        cfg = getattr(self.client, "config_map", {}) or {}
        if not any(cfg.get(k) == "Y" for k in MEDIA_FLOW_FLAGS.values()):
            return MEDIA_FLOW_V1
        cache = self.__dict__.setdefault("_media_flows", {})
        hit = cache.get(chat_mid)
        if not hit or hit[0] < _t.time():
            res = self.client._call("determineMediaMessageFlow", [{"chatMid": chat_mid}]) or {}
            ttl = int(res.get("cacheTtlMillis") or 86_400_000) / 1000
            cache[chat_mid] = hit = (_t.time() + ttl, res.get("flowMap") or {})
        flow_map = hit[1]
        return int(flow_map.get(str(content_type), flow_map.get(content_type, MEDIA_FLOW_V1)) or MEDIA_FLOW_V1)

    def mark_plain(self, chat_mid: str) -> None:
        """Treat a chat as non-E2EE (server asked for plaintext)."""
        self._negotiation[chat_mid] = None

    # ── encrypt ──

    def _encrypt_with_channel(self, channel: int, spec: int, sender_key_id: int,
                              receiver_key_id: int, message: dict) -> dict:
        meta = dict(message.get("contentMetadata") or {})
        # 3.7.2 gL: media key and file name travel inside the encrypted body
        body = {"text": message.get("text"), "location": message.get("location"),
                "keyMaterial": meta.get("ENC_KM"), "fileName": meta.get("FILE_NAME") if meta.get("ENC_KM") else None}
        if "REPLACE" in meta:
            try:
                body["REPLACE"] = json.loads(meta["REPLACE"]) if isinstance(meta["REPLACE"], str) else meta["REPLACE"]
            except ValueError:
                pass
        plaintext = json.dumps({k: v for k, v in body.items() if v is not None},
                               ensure_ascii=False, separators=(",", ":")).encode()

        if spec == 1:
            ct = _b64d(self.signer.ltsm("encrypt_v1", channel=channel, plaintext=_b64e(plaintext)))
            parts = [ct[:8], ct[8:-16], ct[-16:]]
        elif spec == 2:
            seq = self.sequence_number
            self.sequence_number += 1
            ct = _b64d(self.signer.ltsm(
                "encrypt_v2", channel=channel, to=message["to"], **{"from": message["from"]},
                senderKeyId=sender_key_id, receiverKeyId=receiver_key_id,
                contentType=message.get("contentType", 0), sequenceNumber=str(seq),
                plaintext=_b64e(plaintext)))
            parts = [ct[:16], ct[28:], ct[16:28]]
        else:
            raise E2EEError(f"Unsupported E2EE spec version {spec}")

        chunks = [_b64e(p) for p in parts] + [_b64e(_int_be(sender_key_id)), _b64e(_int_be(receiver_key_id))]
        meta.pop("REPLACE", None)
        if meta.get("ENC_KM"):  # 3.7.2 EL strips them from the cleartext metadata
            meta.pop("ENC_KM", None)
            meta.pop("FILE_NAME", None)
        meta["e2eeVersion"] = str(spec)
        out = {**message, "contentMetadata": meta, "chunks": chunks}
        out.pop("text", None)
        out.pop("location", None)
        return out

    def encrypt_message(self, message: dict) -> dict:
        """Return an encrypted copy of `message`, or the original if the chat is not E2EE."""
        ct = message.get("contentType", 0)
        if message.get("chunks"):
            return message
        if ct in MEDIA_CONTENT_TYPES:
            # 3.7.2: media is encrypted only in the V2 flow (sP sets ENC_KM); V1 media goes plain
            if not (message.get("contentMetadata") or {}).get("ENC_KM"):
                return message
        elif ct not in ENCRYPTABLE_CONTENT_TYPES:
            return message
        to = message["to"]
        info = self.negotiate(to)
        if not info or message.get("contentType", 0) not in info["allowedTypes"]:
            return message
        spec = info.get("specVersion") or DEFAULT_SPEC_VERSION
        my_key_id = self.latest_my_key_id

        if to.startswith("U"):
            candidates = {k: v for k, v in self._public_keys.get(to, {}).items() if v.get("allowedTypes")}
            if not candidates:
                raise E2EEError(f"No usable public key for {to}")
            peer_key_id = max(candidates)
            ch = self._user_channel(to, my_key_id, peer_key_id)
            return self._encrypt_with_channel(ch, spec, my_key_id, peer_key_id, message)

        group_keys = self._group_keys.get(to)
        if not group_keys:
            raise E2EEError(f"No group key for {to}")
        group_key_id = max(group_keys)
        ch = self._group_channel(to, group_key_id, self.my_mid, my_key_id)
        return self._encrypt_with_channel(ch, spec, my_key_id, group_key_id, message)

    # ── decrypt ──

    def decrypt_message(self, message: dict) -> dict:
        """Return a decrypted copy of `message` (text/location filled, chunks cleared)."""
        chunks = message.get("chunks")
        if not chunks:
            return message
        if message.get("contentType", 0) not in DECRYPTABLE_CONTENT_TYPES:
            raise E2EEError(f"Not decryptable content type {message.get('contentType')}")
        if len(chunks) < 5:
            raise E2EEError("Unsupported chunk layout")

        sender_key_id = int.from_bytes(_b64d(chunks[3]), "big")
        receiver_key_id = int.from_bytes(_b64d(chunks[4]), "big")
        spec = int((message.get("contentMetadata") or {}).get("e2eeVersion") or DEFAULT_SPEC_VERSION)

        is_user = message.get("toType") == TO_TYPE_USER
        if is_user:
            sent_by_me = message.get("from") == self.my_mid
            peer = message["from"] if message.get("to") == self.my_mid else message["to"]
            private_key_id = sender_key_id if sent_by_me else receiver_key_id
            public_key_id = receiver_key_id if sent_by_me else sender_key_id
            ch = self._user_channel(peer, private_key_id, public_key_id)
        else:
            ch = self._group_channel(message["to"], receiver_key_id, message["from"], sender_key_id)

        if spec == 1:
            ct = b"".join(_b64d(c) for c in chunks[:3])
            pt = _b64d(self.signer.ltsm("decrypt_v1", channel=ch, ciphertext=_b64e(ct)))
        elif spec == 2:
            ct = _b64d(chunks[0]) + _b64d(chunks[2]) + _b64d(chunks[1])
            pt = _b64d(self.signer.ltsm(
                "decrypt_v2", channel=ch, to=message["to"], **{"from": message["from"]},
                senderKeyId=sender_key_id, receiverKeyId=receiver_key_id,
                contentType=message.get("contentType", 0), ciphertext=_b64e(ct)))
        else:
            raise E2EEError(f"Unsupported E2EE spec version {spec}")

        body = json.loads(pt.decode("utf-8", errors="replace"), strict=False)
        out = {**message, "chunks": []}
        meta = dict(out.get("contentMetadata") or {})
        if body.get("text"):
            out["text"] = body["text"]
        if body.get("REPLACE"):
            meta["REPLACE"] = json.dumps(body["REPLACE"], ensure_ascii=False)
        if body.get("location"):
            out["location"] = body["location"]
        if body.get("keyMaterial"):
            meta["ENC_KM"] = body["keyMaterial"]
        if body.get("fileName"):
            meta["FILE_NAME"] = body["fileName"]
        out["contentMetadata"] = meta
        return out

    def decrypt_messages(self, messages: list[dict]) -> list[dict]:
        """Best-effort decrypt; messages that fail keep their chunks and get `_e2eeError`."""
        out = []
        for m in messages or []:
            try:
                out.append(self.decrypt_message(m))
            except Exception as e:
                out.append({**m, "_e2eeError": str(e)})
        return out
