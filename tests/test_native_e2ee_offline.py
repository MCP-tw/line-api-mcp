"""Native E2EE (pure Python) cross-checked against the Chrome extension's LTSM WASM. No network.

Both directions for every primitive:
  key chain        Python builds + encrypts → WASM unwrapE2EEKeyChain (keyId / public key match)
  V1               WASM encryptV1 → Python decrypt; Python encrypt → WASM decryptV1
  group key wrap   WASM wrapGroupSharedKey → Python unwrap; Python wrap → WASM unwrapGroupSharedKey
  V2               WASM encryptV2 → Python decrypt; Python encrypt → WASM decryptV2

V2 detail: the WASM takes the Chrome gateway's encrypted mid tokens and decodes them to real mids
before building the AAD. The test recovers that 66-byte AAD prefix from the GCM tags of several
WASM encryptions (GHASH is linear once the key is known) — which also proves the AAD layout
`to ‖ from ‖ senderKeyId ‖ receiverKeyId ‖ 2 ‖ contentType` — then round-trips with it.
Plus the NativeE2EE manager (1:1 + group) against a fake server.
"""
import base64
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.chrome.hmac import HmacSigner  # noqa: E402
from src.native import config, e2ee as E, keychain as KC  # noqa: E402
from src.common.thrift import types  # noqa: E402
from src.common.thrift.protocol import TCompactProtocol  # noqa: E402

S = HmacSigner(mode="server")
b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
ub = base64.b64decode
# Gateway-format mid tokens (public, from examples/); the WASM decodes them for the V2 AAD.
GW_FROM, GW_TO = "UcTdsMFJRMskw7TeUtEsGPnO9Rw1nNVK0dE1TtONcbvE", "UcA8EW5NVl0Eb4ESpY2Uy9LimzvDzNxGUcLbYueauUww"
PT = b'{"text":"hello native"}'


def key_chain_bytes(entries):
    w = TCompactProtocol.Writer()
    w.write_struct_begin()
    w.write_field_begin(types.LIST, 1)
    w.write_list_begin(types.STRUCT, len(entries))
    for kid, priv, pub in entries:
        w.write_struct_begin()
        w.write_field_begin(types.I32, 1); w.write_i32(1)
        w.write_field_begin(types.I32, 2); w.write_i32(kid)
        w.write_field_begin(types.BINARY, 4); w.write_binary(pub)
        w.write_field_begin(types.BINARY, 5); w.write_binary(priv)
        w.write_field_begin(types.I64, 6); w.write_i64(1700000000000)
        w.write_field_stop(); w.write_struct_end()
    w.write_field_stop(); w.write_struct_end()
    return w.getvalue()


def wasm_e2ee_key(kid):
    """A WASM E2EEKey whose private key we know: hand it over through a key chain (as at login)."""
    priv, pub = E.generate_key()
    curve = S.ltsm("curve_generate")
    curve_pub = ub(S.ltsm("key_public", key=curve))
    phone_priv, phone_pub = E.generate_key()
    key, iv = KC.channel_key_iv(E.shared_secret(phone_priv, curve_pub))
    ct = E._cbc(key, iv, key_chain_bytes([(kid, priv, pub)]), True)
    ch = S.ltsm("create_channel", key=curve, peerPublicKey=b64(phone_pub))
    handles = S.ltsm("unwrap_key_chain", channel=ch, keyChain=b64(ct))
    info = S.ltsm("key_info", key=handles[0])
    assert info["keyId"] == kid and ub(S.ltsm("key_public", key=handles[0])) == pub
    return handles[0], priv, pub


A_H, A_PRIV, A_PUB = wasm_e2ee_key(101)
B_H, B_PRIV, B_PUB = wasm_e2ee_key(202)
SHARED = E.shared_secret(A_PRIV, B_PUB)
CH = S.ltsm("create_channel", key=A_H, peerPublicKey=b64(B_PUB))


def test_key_chain_python_unwrap_matches_wasm_format():
    curve = KC.CurveKey()
    phone_priv, phone_pub = E.generate_key()
    key, iv = KC.channel_key_iv(E.shared_secret(phone_priv, curve.public_bytes))
    ct = E._cbc(key, iv, key_chain_bytes([(7, A_PRIV, A_PUB)]), True)
    keys = KC.unwrap_key_chain(curve, {"publicKey": b64(phone_pub), "encryptedKeyChain": b64(ct), "keyId": "7"})
    assert ub(keys[7]["privateKey"]) == A_PRIV


def test_v1_both_directions():
    ct = ub(S.ltsm("encrypt_v1", channel=CH, plaintext=b64(PT)))
    assert E.decrypt_v1(SHARED, ct[:8], ct[8:-16], ct[-16:]) == PT
    salt, body, mac = E.encrypt_v1(SHARED, b'{"text":"py v1"}')
    assert ub(S.ltsm("decrypt_v1", channel=CH, ciphertext=b64(salt + body + mac))) == b'{"text":"py v1"}'


def test_group_key_wrap_both_directions():
    g = S.ltsm("curve_generate")
    g_pub = ub(S.ltsm("key_public", key=g))
    wrapped = ub(S.ltsm("wrap_group_key", channel=CH, groupKey=g))
    assert E.public_of(E.unwrap_group_key(SHARED, wrapped)) == g_pub
    gp, gpub = E.generate_key()
    h = S.ltsm("unwrap_group_key", channel=CH, encryptedSharedKey=b64(E.wrap_group_key(SHARED, gp)))
    assert ub(S.ltsm("key_public", key=h)) == gpub


# ── V2: recover the AAD prefix the WASM used, from GCM tags ──

def _gmul(x, y):
    r, z, v = 0xE1 << 120, 0, x
    for i in range(127, -1, -1):
        if (y >> i) & 1:
            z ^= v
        v = (v >> 1) ^ r if v & 1 else v >> 1
    return z


def _gpow(x, n):
    r = 1 << 127
    while n:
        if n & 1:
            r = _gmul(r, x)
        x = _gmul(x, x)
        n >>= 1
    return r


def _blocks(b):
    b = b + b"\0" * (-len(b) % 16)
    return [int.from_bytes(b[i:i + 16], "big") for i in range(0, len(b), 16)]


def _wasm_v2_samples(n):
    out = []
    for i in range(n):
        sk, rk, ctype = random.randint(1, 2**31 - 1), random.randint(1, 2**31 - 1), random.choice([0, 15])
        c = ub(S.ltsm("encrypt_v2", channel=CH, to=GW_TO, **{"from": GW_FROM}, senderKeyId=sk, receiverKeyId=rk,
                      contentType=ctype, sequenceNumber=str(i + 1), plaintext=b64(PT)))
        salt, nonce, body = c[:16], c[16:28], c[28:]
        assert nonce[:8] == (i + 1).to_bytes(8, "big")                 # nonce = sequence BE8 ‖ random 4
        aes = Cipher(algorithms.AES(E._sha(SHARED, salt, b"Key")), modes.ECB()).encryptor()
        h = int.from_bytes(aes.update(b"\0" * 16), "big")
        ej0 = int.from_bytes(aes.update(nonce + b"\0\0\0\1"), "big")
        out.append(dict(sk=sk, rk=rk, ct=ctype, H=h, C=body[:-16], S=int.from_bytes(body[-16:], "big") ^ ej0))
    return out


def _solve_prefix(samples, prefix_len, suffix):
    """Solve the unknown AAD prefix blocks; returns prefix bytes or None if inconsistent."""
    k = (prefix_len + 15) // 16
    rows = []
    for s in samples:
        a_known = b"\0" * prefix_len + suffix(s)
        seq = _blocks(a_known) + _blocks(s["C"]) + [((len(a_known) * 8) << 64) | (len(s["C"]) * 8)]
        m = len(seq)
        rhs = s["S"]
        for j, x in enumerate(seq):
            rhs ^= _gmul(x, _gpow(s["H"], m - j))
        rows.append([_gpow(s["H"], m - j) for j in range(k)] + [rhs])
    for col in range(k):
        piv = next((r for r in range(col, len(rows)) if rows[r][col]), None)
        if piv is None:
            return None
        rows[col], rows[piv] = rows[piv], rows[col]
        inv = _gpow(rows[col][col], (1 << 128) - 2)
        rows[col] = [_gmul(v, inv) for v in rows[col]]
        for r in range(len(rows)):
            if r != col and rows[r][col]:
                f = rows[r][col]
                rows[r] = [a ^ _gmul(f, b) for a, b in zip(rows[r], rows[col])]
    if any(rows[r][k] for r in range(k, len(rows))):
        return None
    return b"".join(rows[j][k].to_bytes(16, "big") for j in range(k))[:prefix_len]


def test_v2_aad_layout_and_both_directions():
    samples = _wasm_v2_samples(8)
    layout = lambda s: E.be4(s["sk"]) + E.be4(s["rk"]) + E.be4(2) + E.be4(s["ct"])  # noqa: E731
    swapped = lambda s: E.be4(s["rk"]) + E.be4(s["sk"]) + E.be4(2) + E.be4(s["ct"])  # noqa: E731
    assert _solve_prefix(samples, 64, layout) is None and _solve_prefix(samples, 68, layout) is None
    assert _solve_prefix(samples, 66, swapped) is None
    prefix = _solve_prefix(samples, 66, layout)
    assert prefix is not None
    real_to, real_from = prefix[:33].decode(), prefix[33:].decode()
    assert real_to[0] == "u" and real_from[0] == "u" and real_to != real_from   # two real user mids

    c = ub(S.ltsm("encrypt_v2", channel=CH, to=GW_TO, **{"from": GW_FROM}, senderKeyId=101, receiverKeyId=202,
                  contentType=0, sequenceNumber="9", plaintext=b64(PT)))
    aad = E.v2_aad(real_to, real_from, 101, 202, 0)
    assert E.decrypt_v2(SHARED, c[:16], c[28:], c[16:28], aad) == PT
    salt, ct, nonce = E.encrypt_v2(SHARED, b'{"text":"py v2"}', aad, 42)
    back = S.ltsm("decrypt_v2", channel=CH, to=GW_TO, **{"from": GW_FROM}, senderKeyId=101, receiverKeyId=202,
                  contentType=0, ciphertext=b64(salt + nonce + ct))
    assert ub(back) == b'{"text":"py v2"}'


# ── manager against a fake server ──

ME, PEER, OTHER, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "c" * 32, "c" + "d" * 32


class TalkError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"code={code}")


class FakeClient:
    def __init__(self, mid, keys, pubs):
        self.mid, self.keys, self.pubs, self.group_sk = mid, keys, pubs, None

    def negotiate_e2ee_public_key(self, mid):
        kid, pub = self.pubs[mid]
        return {"allowedTypes": [0, 15], "publicKey": {"keyId": kid, "keyData": pub}, "specVersion": 2}

    def get_e2ee_public_key(self, mid, ver, kid):
        assert self.pubs[mid][0] == kid
        return {"keyId": kid, "keyData": self.pubs[mid][1]}

    def get_last_e2ee_public_keys(self, chat):
        return {m: {"keyId": k, "keyData": p} for m, (k, p) in self.pubs.items()}

    def get_last_e2ee_group_shared_key(self, ver, chat):
        if not self.group_sk:
            raise TalkError(5)
        return self.group_sk[self.mid]

    def get_e2ee_group_shared_key(self, ver, chat, gid):
        return self.group_sk[self.mid]

    def register_e2ee_group_key(self, ver, chat, mids, kids, wrapped):
        creator_kid = self.pubs[self.mid][0]
        SERVER["group_sk"] = {m: {"keyVersion": 1, "groupKeyId": 9, "creator": self.mid, "creatorKeyId": creator_kid,
                                  "receiver": m, "receiverKeyId": k, "encryptedSharedKey": w,
                                  "allowedTypes": [0, 15], "specVersion": 2}
                              for m, k, w in zip(mids, kids, wrapped)}
        self.group_sk = SERVER["group_sk"]
        return self.group_sk[self.mid]


SERVER: dict = {}


def _account(mid, kid, tmp):
    priv, pub = E.generate_key()
    KC.save_keys(mid, {kid: {"keyId": kid, "privateKey": b64(priv), "publicKey": b64(pub)}}, tmp / "keys.json")
    return kid, priv, pub


def test_manager_one_to_one_and_group():
    with tempfile.TemporaryDirectory() as d:
        config.E2EE_KEYS_FILE = Path(d) / "keys.json"
        accts = {m: _account(m, kid, Path(d)) for m, kid in ((ME, 11), (PEER, 22), (OTHER, 33))}
        pubs = {m: (a[0], a[2]) for m, a in accts.items()}
        me = E.NativeE2EE(FakeClient(ME, accts, pubs))
        peer = E.NativeE2EE(FakeClient(PEER, accts, pubs))

        msg = {"from": ME, "to": PEER, "toType": 0, "contentType": 0, "text": "嗨 1:1", "contentMetadata": {}}
        enc = me.encrypt_message(msg)
        assert "text" not in enc and len(enc["chunks"]) == 5 and enc["contentMetadata"]["e2eeVersion"] == "2"
        assert peer.decrypt_message(enc)["text"] == "嗨 1:1"
        assert me.decrypt_message(enc)["text"] == "嗨 1:1"               # own sent message

        gmsg = {"from": ME, "to": GROUP, "toType": 2, "contentType": 0, "text": "嗨 group", "contentMetadata": {}}
        genc = me.encrypt_message(gmsg)                                   # registers the group key
        other = E.NativeE2EE(FakeClient(OTHER, accts, pubs))
        other.client.group_sk = SERVER["group_sk"]
        assert other.decrypt_message(genc)["text"] == "嗨 group"
        assert int.from_bytes(genc["chunks"][4], "big") == 9            # receiverKeyId = group key id


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native E2EE offline tests passed")
