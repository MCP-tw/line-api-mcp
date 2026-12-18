"""
Letter Sealing (E2EE) for the native client — pure Python, no WASM.

Every primitive below was cross-checked offline against the LINE Chrome extension's LTSM WASM
(tests/test_native_e2ee_offline.py): both directions (WASM encrypts → Python decrypts and
Python encrypts → WASM decrypts) for V1, V2, the group shared key wrap and the login key chain.

    shared            X25519(my private, peer public)
    V1  (spec 1)      salt 8 B; key = SHA256(shared‖salt‖"Key"), iv = fold(SHA256(shared‖salt‖"IV"))
                      ct = AES-256-CBC/PKCS7; mac = AES-256-ECB(key, fold(SHA256(ct)))
                      chunks = [salt, ct, mac, senderKeyId BE4, receiverKeyId BE4]
    V2  (spec 2)      salt 16 B; key = SHA256(shared‖salt‖"Key"); nonce = seq BE8 ‖ random 4
                      aad = to ‖ from ‖ senderKeyId BE4 ‖ receiverKeyId BE4 ‖ 2 BE4 ‖ contentType BE4
                      ct = AES-256-GCM(key, nonce, aad) (tag appended)
                      chunks = [salt, ct‖tag, nonce, senderKeyId BE4, receiverKeyId BE4]
    group key wrap    AES-256-CBC/PKCS7(SHA256(shared‖"Key"), fold(SHA256(shared‖"IV")), group private 32 B)
    fold(h)           h[0:16] XOR h[16:32]

`to` / `from` in the AAD are the real mids (u… / c…) the native app sees; the Chrome gateway's
mids are encrypted tokens that its WASM decodes back to these before building the AAD.

Group chats: sender and receivers derive X25519(group private, sender public); senderKeyId is
the sender's key, receiverKeyId the group key id.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from . import config

if TYPE_CHECKING:
    from .client import NativeClient

KEY_VERSION = 1
DEFAULT_SPEC_VERSION = 2
ENCRYPTABLE_CONTENT_TYPES = {0, 15}          # text, location
STICKER_CONTENT_TYPE = 7                      # never encrypted (not in allowedTypes), see _pass_sticker
MEDIA_CONTENT_TYPES = {1, 2, 3, 14}          # encrypted only in the V2 media flow (ENC_KM present)
DECRYPTABLE_CONTENT_TYPES = {0, 1, 2, 3, 14, 15}
TO_TYPE_USER = 0

# TalkException codes
NOT_FOUND = 5
E2EE_RECREATE_GROUP_KEY = 99


class E2EEError(Exception):
    pass


class NotE2EEChat(E2EEError):
    pass


# ── primitives ──

def _sha(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _fold(h: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(h[:16], h[16:32]))


def be4(n: int) -> bytes:
    return int(n).to_bytes(4, "big", signed=True)


def public_of(private: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def generate_key() -> tuple[bytes, bytes]:
    k = X25519PrivateKey.generate()
    return (k.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()),
            k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def shared_secret(private: bytes, peer_public: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private).exchange(X25519PublicKey.from_public_bytes(peer_public))


def _cbc(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    c = Cipher(algorithms.AES(key), modes.CBC(iv))
    if encrypt:
        p = padding.PKCS7(128).padder()
        e = c.encryptor()
        return e.update(p.update(data) + p.finalize()) + e.finalize()
    d = c.decryptor()
    raw = d.update(data) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(raw) + u.finalize()


def wrap_group_key(shared: bytes, group_private: bytes) -> bytes:
    return _cbc(_sha(shared, b"Key"), _fold(_sha(shared, b"IV")), group_private, True)


def unwrap_group_key(shared: bytes, wrapped: bytes) -> bytes:
    priv = _cbc(_sha(shared, b"Key"), _fold(_sha(shared, b"IV")), wrapped, False)
    if len(priv) != 32:
        raise E2EEError("group shared key did not unwrap to a 32-byte key")
    return priv


def encrypt_v1(shared: bytes, plaintext: bytes, salt: bytes | None = None) -> tuple[bytes, bytes, bytes]:
    salt = salt or os.urandom(8)
    key, iv = _sha(shared, salt, b"Key"), _fold(_sha(shared, salt, b"IV"))
    ct = _cbc(key, iv, plaintext, True)
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    mac = e.update(_fold(_sha(ct))) + e.finalize()
    return salt, ct, mac


def decrypt_v1(shared: bytes, salt: bytes, ct: bytes, mac: bytes) -> bytes:
    key, iv = _sha(shared, salt, b"Key"), _fold(_sha(shared, salt, b"IV"))
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    if e.update(_fold(_sha(ct))) + e.finalize() != mac:
        raise E2EEError("V1 message MAC mismatch")
    return _cbc(key, iv, ct, False)


def v2_aad(to: str, from_: str, sender_key_id: int, receiver_key_id: int, content_type: int) -> bytes:
    return to.encode() + from_.encode() + be4(sender_key_id) + be4(receiver_key_id) + be4(2) + be4(content_type)


def encrypt_v2(shared: bytes, plaintext: bytes, aad: bytes, sequence: int,
               salt: bytes | None = None) -> tuple[bytes, bytes, bytes]:
    salt = salt or os.urandom(16)
    nonce = int(sequence).to_bytes(8, "big") + os.urandom(4)
    ct = AESGCM(_sha(shared, salt, b"Key")).encrypt(nonce, plaintext, aad)
    return salt, ct, nonce


def decrypt_v2(shared: bytes, salt: bytes, ct: bytes, nonce: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(_sha(shared, salt, b"Key")).decrypt(nonce, ct, aad)
    except Exception:
        raise E2EEError("V2 message authentication failed") from None


# ── key store ──

def load_my_keys(mid: str, path=None) -> dict[int, dict]:
    path = path or config.E2EE_KEYS_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return {int(k): v for k, v in (data.get(mid) or {}).items()}


def _b(v) -> bytes:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    return base64.b64decode(v)


# ── manager ──

class NativeE2EE:
    """Encrypts outgoing / decrypts incoming Letter Sealing messages for NativeClient.

    Negotiate per chat, group key renew / register, crypto done locally. What differs per app
    (client.platform):
      contentMetadata  Mac: contentType + e2eeVersion before encrypting, e2eeMark after
                       (encryptE2EEMessageInternal 0x101d579a8–0x101d57a38, 0x101d58dc8–0x101d58e10);
                       Android: e2eeVersion only (mk8.a.B()).
      fileName         Mac: when contentInfo has one (0x101d23808 adds it only when non-empty: images
                       and files; a flow-2 video sends no FILE_NAME, AUDIT_MAC_MEDIA §15.2); Android:
                       FILE only.
      V2 nonce counter persistent, one per chat, first value 1 (both apps).
                       Mac: `seq = load(info) + 1; store(info, seq)` (0x101d58fe8, key "chatCounter"
                       0x101dd303c / 0x101c28980) on the chat's E2EE key info from
                       getChatE2EEKey(msg.chatId) (0x101d5714c–0x101d57188), saved to the database
                       (insertOrUpdate 0x101add18c); AUDIT_MAC_UNKNOWNS2 §10.
                       Android: mk8.b.a(), j + 1, 0 after Long.MAX_VALUE.
                       Here: <platform>_counters.json in the state dir, key "<mid>:e2eeSeq:<chat>".
    Retries are bounded: register_group_key tries at most `attempts` times; the per-message
    limit of sendMessage lives in NativeClient.send_message."""

    def __init__(self, client: "NativeClient"):
        self.client = client
        self.my_mid: str = client.mid
        self.sequence_numbers: dict[str, int] = {}   # in-memory fallback (client keeps no counters)
        self._my_keys: dict[int, bytes] = {}                     # keyId -> private
        self._public_keys: dict[str, dict[int, dict]] = {}       # mid -> keyId -> {keyId, keyData(bytes), allowedTypes, specVersion}
        self._group_keys: dict[str, dict[int, dict]] = {}        # chatMid -> groupKeyId -> {..., "private": bytes}
        self._negotiation: dict[str, dict | None] = {}
        device = getattr(client, "device", None)
        for kid, k in load_my_keys(self.my_mid, device.e2ee_keys_file if device else None).items():
            self._my_keys[kid] = _b(k["privateKey"])
        if not self._my_keys:
            raise E2EEError("No E2EE keys stored for this account; run the native QR login again")

    @property
    def latest_my_key_id(self) -> int:
        return max(self._my_keys)

    def _my_private(self, key_id: int | None = None) -> bytes:
        key_id = self.latest_my_key_id if key_id is None else key_id
        if key_id not in self._my_keys:
            raise E2EEError(f"E2EE private key {key_id} not available; run the native QR login again")
        return self._my_keys[key_id]

    # public keys

    def _add_public_key(self, mid: str, pk: dict, allowed=None, spec=None) -> dict:
        slot = self._public_keys.setdefault(mid, {})
        prev = slot.get(pk["keyId"], {})
        entry = {**pk, "keyData": _b(pk["keyData"]),
                 "allowedTypes": allowed if allowed is not None else prev.get("allowedTypes"),
                 "specVersion": spec if spec is not None else prev.get("specVersion")}
        slot[pk["keyId"]] = entry
        return entry

    def fetch_public_key(self, mid: str, key_id: int) -> dict:
        if mid == self.my_mid and key_id in self._my_keys:
            return {"keyId": key_id, "keyData": public_of(self._my_keys[key_id])}
        cached = self._public_keys.get(mid, {}).get(key_id)
        if cached:
            return cached
        return self._add_public_key(mid, self.client.get_e2ee_public_key(mid, KEY_VERSION, key_id))

    def renew_latest_public_keys(self, chat_mid: str) -> dict:
        keys = self.client.get_last_e2ee_public_keys(chat_mid) or {}
        for mid, pk in keys.items():
            self._add_public_key(mid, pk)
        return keys

    # group keys

    def _unwrap(self, chat_mid: str, sk: dict) -> dict:
        creator_pk = self.fetch_public_key(sk["creator"], sk["creatorKeyId"])
        my_key_id = sk.get("receiverKeyId") if sk.get("receiverKeyId") in self._my_keys else None
        private = unwrap_group_key(shared_secret(self._my_private(my_key_id), creator_pk["keyData"]),
                                   _b(sk["encryptedSharedKey"]))
        if chat_mid not in self._group_keys:
            self._group_keys[chat_mid] = {}
            try:
                self.renew_latest_public_keys(chat_mid)
            except Exception:
                pass
        self._group_keys[chat_mid][sk["groupKeyId"]] = {**sk, "private": private}
        return {"allowedTypes": list(sk.get("allowedTypes") or []),
                "specVersion": sk.get("specVersion") or DEFAULT_SPEC_VERSION}

    def fetch_group_key(self, chat_mid: str, group_key_id: int) -> dict:
        gk = self._group_keys.get(chat_mid, {}).get(group_key_id)
        if gk:
            return gk
        self._unwrap(chat_mid, self.client.get_e2ee_group_shared_key(KEY_VERSION, chat_mid, group_key_id))
        return self._group_keys[chat_mid][group_key_id]

    def renew_latest_group_key(self, chat_mid: str) -> dict:
        try:
            sk = self.client.get_last_e2ee_group_shared_key(KEY_VERSION, chat_mid)
        except Exception as e:
            if getattr(e, "code", None) == NOT_FOUND:
                return self.register_group_key(chat_mid)
            raise
        return self._unwrap(chat_mid, sk)

    def _max_attempts(self) -> int:
        policy = getattr(self.client, "e2ee_policy", None)
        return getattr(policy, "max_attempts", 3) if policy else 3

    def register_group_key(self, chat_mid: str, attempts: int | None = None) -> dict:
        """New group shared key wrapped for every member (getLastE2EEPublicKeys → wrap →
        registerE2EEGroupKey, Android lh8.h0.b()). A 99 RECREATE_GROUP_KEY reply starts over, at
        most `attempts` registrations in all (default: the platform's per-message limit)."""
        attempts = self._max_attempts() if attempts is None else attempts
        for attempt in range(1, max(1, attempts) + 1):
            group_private, _ = generate_key()
            members = self.renew_latest_public_keys(chat_mid)
            if not members:
                raise NotE2EEChat(f"{chat_mid}: no member public keys")
            mine = self._my_private()
            mids, key_ids, wrapped = [], [], []
            for mid, pk in members.items():
                wrapped.append(wrap_group_key(shared_secret(mine, _b(pk["keyData"])), group_private))
                mids.append(mid)
                key_ids.append(pk["keyId"])
            try:
                sk = self.client.register_e2ee_group_key(KEY_VERSION, chat_mid, mids, key_ids, wrapped)
            except Exception as e:
                if getattr(e, "code", None) == E2EE_RECREATE_GROUP_KEY and attempt < attempts:
                    continue
                raise
            return self._unwrap(chat_mid, sk)
        raise E2EEError("unreachable")

    # negotiation

    def negotiate(self, chat_mid: str, force: bool = False) -> dict | None:
        """{specVersion, allowedTypes} for an E2EE chat, None for a plaintext chat."""
        if not force and chat_mid in self._negotiation:
            return self._negotiation[chat_mid]
        try:
            if chat_mid[:1] in ("u", "U"):
                res = self.client.negotiate_e2ee_public_key(chat_mid)
                if not res or not res.get("publicKey"):
                    raise NotE2EEChat(chat_mid)
                allowed = list(res.get("allowedTypes") or [])
                spec = res.get("specVersion") or DEFAULT_SPEC_VERSION
                self._add_public_key(chat_mid, res["publicKey"], allowed, spec)
                info = {"specVersion": spec, "allowedTypes": allowed}
            else:
                info = self.renew_latest_group_key(chat_mid)
        except NotE2EEChat:
            info = None
        except Exception as e:
            if getattr(e, "code", None) is not None:      # TalkException: not an E2EE chat
                info = None
            else:
                raise
        self._negotiation[chat_mid] = info
        return info

    def mark_plain(self, chat_mid: str) -> None:
        self._negotiation[chat_mid] = None

    # encrypt / decrypt

    def _channel_secret_for_send(self, to: str, my_key_id: int) -> tuple[bytes, int]:
        """(shared secret, receiverKeyId) for a message we send to `to`."""
        if to[:1] in ("u", "U"):
            candidates = {k: v for k, v in self._public_keys.get(to, {}).items() if v.get("allowedTypes")}
            if not candidates:
                raise E2EEError(f"No usable public key for {to}")
            peer_key_id = max(candidates)
            return shared_secret(self._my_private(my_key_id), candidates[peer_key_id]["keyData"]), peer_key_id
        groups = self._group_keys.get(to)
        if not groups:
            raise E2EEError(f"No group key for {to}")
        gid = max(groups)
        return shared_secret(groups[gid]["private"], public_of(self._my_private(my_key_id))), gid

    def encrypt_message(self, message: dict) -> dict:
        """Encrypted copy of `message` (Message dict with names), or the original if not E2EE."""
        ctype = message.get("contentType", 0)
        meta = dict(message.get("contentMetadata") or {})
        if message.get("chunks"):
            return message
        if ctype in MEDIA_CONTENT_TYPES:
            if not meta.get("ENC_KM"):
                return message
        elif ctype == STICKER_CONTENT_TYPE and self._platform() == "android":
            self._pass_sticker(message["to"])
            return message
        elif ctype not in ENCRYPTABLE_CONTENT_TYPES:
            return message
        to = message["to"]
        info = self.negotiate(to)
        if not info or ctype not in info["allowedTypes"]:
            return message
        spec = info.get("specVersion") or DEFAULT_SPEC_VERSION
        my_key_id = self.latest_my_key_id
        shared, receiver_key_id = self._channel_secret_for_send(to, my_key_id)

        android = self._platform() == "android"
        with_name = meta.get("ENC_KM") and (ctype == 14 or not android)
        body = {"text": message.get("text"), "location": message.get("location"),
                "keyMaterial": meta.get("ENC_KM"), "fileName": meta.get("FILE_NAME") if with_name else None}
        if "REPLACE" in meta:
            try:
                body["REPLACE"] = json.loads(meta["REPLACE"]) if isinstance(meta["REPLACE"], str) else meta["REPLACE"]
            except ValueError:
                pass
        if android:
            # mk8.a: an org.json JSONObject filled location, text, keyMaterial, fileName, REPLACE (in
            # that order, insertion ordered); JSONObject.toString() escapes "/" as "\/" (a base64
            # keyMaterial usually has one) and U+2028 / U+2029
            body = {k: body.get(k) for k in ("location", "text", "keyMaterial", "fileName", "REPLACE")}
        text = json.dumps({k: v for k, v in body.items() if v is not None},
                          ensure_ascii=False, separators=(",", ":"))
        if android:
            text = text.replace("/", "\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        plaintext = text.encode()

        if spec == 1:
            parts = list(encrypt_v1(shared, plaintext))
        elif spec == 2:
            seq = self._next_nonce_counter(to)
            aad = v2_aad(to, message["from"], my_key_id, receiver_key_id, ctype)
            parts = list(encrypt_v2(shared, plaintext, aad, seq))
        else:
            raise E2EEError(f"Unsupported E2EE spec version {spec}")

        meta.pop("REPLACE", None)
        if meta.get("ENC_KM"):
            meta.pop("ENC_KM", None)
            meta.pop("FILE_NAME", None)
        if not android:
            meta["contentType"] = str(ctype)
        meta["e2eeVersion"] = str(spec)
        if not android:
            meta["e2eeMark"] = str(spec)          # written after a successful encryption
        out = {**message, "contentMetadata": meta,
               "chunks": parts + [be4(my_key_id), be4(receiver_key_id)]}
        out.pop("text", None)
        out.pop("location", None)
        return out

    def _pass_sticker(self, to: str) -> None:
        """A sticker goes out in plain text (allowedTypes [0, 1, 2, 3, 14, 15] lacks 7, jd13 mk8/a.java:56)
        but takes the same path as text before that (mk8/b.java:46-52, 83-90): the chat is negotiated
        (negotiateE2EEPublicKey for a 1:1 chat never checked) and, in a spec-V2 chat with keys, the nonce
        counter is incremented and saved whatever the type."""
        info = self.negotiate(to)
        if info and (info.get("specVersion") or DEFAULT_SPEC_VERSION) == 2:
            self._next_nonce_counter(to)

    def _platform(self) -> str:
        return getattr(self.client, "platform", "mac")

    def _next_nonce_counter(self, to: str) -> int:
        """Leading 8 bytes of the V2 nonce: persistent counter, first value 1 (see class doc)."""
        counter = getattr(self.client, "next_counter", None)
        if counter is None:
            self.sequence_numbers[to] = self.sequence_numbers.get(to, 0) + 1
            return self.sequence_numbers[to]
        return counter(f"e2eeSeq:{to}", 1, 2 ** 63 - 1)

    def decrypt_message(self, message: dict) -> dict:
        chunks = [_b(c) for c in (message.get("chunks") or [])]
        if not chunks:
            return message
        if message.get("contentType", 0) not in DECRYPTABLE_CONTENT_TYPES:
            raise E2EEError(f"Not decryptable content type {message.get('contentType')}")
        if len(chunks) < 5:
            raise E2EEError("Unsupported chunk layout")
        sender_key_id = int.from_bytes(chunks[3], "big", signed=True)
        receiver_key_id = int.from_bytes(chunks[4], "big", signed=True)
        spec = int((message.get("contentMetadata") or {}).get("e2eeVersion") or DEFAULT_SPEC_VERSION)

        if message.get("toType", TO_TYPE_USER) == TO_TYPE_USER:
            sent_by_me = message.get("from") == self.my_mid
            peer = message["to"] if sent_by_me else message["from"]
            my_key_id = sender_key_id if sent_by_me else receiver_key_id
            peer_key_id = receiver_key_id if sent_by_me else sender_key_id
            shared = shared_secret(self._my_private(my_key_id), self.fetch_public_key(peer, peer_key_id)["keyData"])
        else:
            gk = self.fetch_group_key(message["to"], receiver_key_id)
            sender_pk = self.fetch_public_key(message["from"], sender_key_id)["keyData"]
            shared = shared_secret(gk["private"], sender_pk)

        if spec == 1:
            pt = decrypt_v1(shared, chunks[0], chunks[1], chunks[2])
        elif spec == 2:
            aad = v2_aad(message["to"], message["from"], sender_key_id, receiver_key_id, message.get("contentType", 0))
            pt = decrypt_v2(shared, chunks[0], chunks[1], chunks[2], aad)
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
        out = []
        for m in messages or []:
            try:
                out.append(self.decrypt_message(m))
            except Exception as e:
                out.append({**m, "_e2eeError": str(e)})
        return out
