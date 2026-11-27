"""
Letter Sealing key chain handed over at QR login, decrypted without the Chrome WASM.

The QR URL carries our Curve25519 public key (`secret`). After the phone approves, the login
result's metaData holds the phone's ephemeral public key and our account's key chain encrypted
for that channel:

    shared  = X25519(our private, metaData.publicKey)
    key     = SHA256(shared || "Key")
    iv      = SHA256(shared || "IV")[0:16] XOR SHA256(shared || "IV")[16:32]
    plain   = AES-256-CBC-decrypt(key, iv, metaData.encryptedKeyChain)
    plain   = TCompact struct E2EEKeyChain { 1: list<E2EEKey> }
    E2EEKey = { 1: version i32, 2: keyId i32, 4: publicKey, 5: privateKey, 6: createdTime i64 }
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ..thrift.protocol import TCompactProtocol, _read_struct
from . import config


class KeyChainError(Exception):
    pass


class CurveKey:
    """The login channel key whose public half goes into the QR URL as `secret`."""

    def __init__(self, private: X25519PrivateKey | None = None):
        self.private = private or X25519PrivateKey.generate()

    @property
    def public_bytes(self) -> bytes:
        return self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    @property
    def public_b64(self) -> str:
        return base64.b64encode(self.public_bytes).decode()

    def shared(self, peer_public: bytes) -> bytes:
        return self.private.exchange(X25519PublicKey.from_public_bytes(peer_public))


def _sha(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def channel_key_iv(shared: bytes) -> tuple[bytes, bytes]:
    key = _sha(shared, b"Key")
    h = _sha(shared, b"IV")
    return key, bytes(a ^ b for a, b in zip(h[:16], h[16:]))


def _b64(v) -> bytes:
    if isinstance(v, (bytes, bytearray)):
        v = v.decode()
    return base64.b64decode(v)


def unwrap_key_chain(curve: CurveKey, meta: dict) -> dict[int, dict]:
    """metaData (str→str) → {keyId: {keyId, version, publicKey, privateKey (b64), createdTime}}."""
    meta = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in (meta or {}).items()}
    if meta.get("errorCode") not in (None, "", "SUCCESS"):
        raise KeyChainError(f"login metaData errorCode={meta.get('errorCode')}")
    if "encryptedKeyChain" not in meta or "publicKey" not in meta:
        raise KeyChainError("login metaData has no E2EE key chain")

    key, iv = channel_key_iv(curve.shared(_b64(meta["publicKey"])))
    ct = _b64(meta["encryptedKeyChain"])
    if not ct or len(ct) % 16:
        raise KeyChainError("encryptedKeyChain is not a whole number of AES blocks")
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(ct) + dec.finalize()

    try:
        chain = _read_struct(TCompactProtocol.Reader(plain))
    except Exception as e:
        raise KeyChainError(f"key chain did not decode (wrong channel key?): {e}") from None
    keys = chain.get(1)
    if not isinstance(keys, list) or not keys:
        raise KeyChainError("key chain is empty")

    out: dict[int, dict] = {}
    for k in keys:
        pub, priv = k.get(4), k.get(5)
        if not (isinstance(pub, bytes) and isinstance(priv, bytes) and len(pub) == 32 and len(priv) == 32):
            raise KeyChainError("key chain entry has no 32-byte key pair")
        out[int(k[2])] = {
            "keyId": int(k[2]), "version": int(k.get(1) or 1),
            "publicKey": base64.b64encode(pub).decode(), "privateKey": base64.b64encode(priv).decode(),
            "createdTime": int(k.get(6) or 0),
        }
    expected = meta.get("keyId")
    if expected and str(expected).lstrip("-").isdigit() and int(expected) not in out:
        raise KeyChainError(f"key chain does not contain keyId {expected}")
    return out


def save_keys(mid: str, keys: dict[int, dict], path=None) -> None:
    path = path or config.E2EE_KEYS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError:
            data = {}
    data.setdefault(mid, {}).update({str(k): v for k, v in keys.items()})
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    tmp.replace(path)
