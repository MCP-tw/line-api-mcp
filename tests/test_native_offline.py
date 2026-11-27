"""Native (DESKTOPMAC) QR login, offline: a fake legy answers the TCompact calls.

Checks the request encoding (method, struct, long-poll headers), the PIN path, token /
certificate persistence and the Letter Sealing key chain unwrap (phone side simulated with a
second X25519 key). No network; state files go to a temp dir.
"""
import base64
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

from src.thrift import types  # noqa: E402
from src.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402
from src.native import config, keychain  # noqa: E402
from src.native.qr_login import NativeQRLogin, qr_url  # noqa: E402
from src.native.transport import NativeError, NativeTransport, unwrap_result  # noqa: E402


def reply(name: str, fields: list, msg_type=types.REPLY) -> bytes:
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, msg_type, 0)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def read_call(body: bytes):
    r = TCompactProtocol.Reader(body)
    name, mtype, _ = r.read_message_begin()
    assert mtype == types.CALL
    return name, _read_struct(r)


def key_chain_plain(entries) -> bytes:
    w = TCompactProtocol.Writer()
    w.write_struct_begin()
    w.write_field_begin(types.LIST, 1)
    w.write_list_begin(types.STRUCT, len(entries))
    for e in entries:
        w.write_struct_begin()
        w.write_field_begin(types.I32, 1); w.write_i32(1)
        w.write_field_begin(types.I32, 2); w.write_i32(e["keyId"])
        w.write_field_begin(types.BINARY, 4); w.write_binary(e["pub"])
        w.write_field_begin(types.BINARY, 5); w.write_binary(e["priv"])
        w.write_field_begin(types.I64, 6); w.write_i64(1700000000000)
        w.write_field_stop(); w.write_struct_end()
    w.write_field_stop(); w.write_struct_end()
    data = w.getvalue()
    return data + b"\x00" * (-len(data) % 16)


class Resp:
    def __init__(self, content, status=200):
        self.content, self.status_code, self.text = content, status, ""


class FakeLegy:
    """requests.Session stand-in implementing SecondaryQrCodeLoginService."""

    def __init__(self, with_cert_ok=False, poll_timeouts=1):
        self.calls = []
        self.with_cert_ok = with_cert_ok
        self.poll_timeouts = poll_timeouts
        self.phone = keychain.CurveKey()
        self.qr_secret = None
        self.my_key = (b"\x11" * 32, b"\x22" * 32)

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        name, args = read_call(content)
        req = args.get(1, {})
        self.calls.append((url, name, req, dict(headers or {})))
        if name == "createSession":
            return Resp(reply(name, [[12, 0, [[11, 1, "SQ-SESSION"]]]]))
        assert req[1] == b"SQ-SESSION"
        if name == "createQrCodeForSecure":
            return Resp(reply(name, [[12, 0, [[11, 1, "https://line.me/R/au/lgn/sq/SQ-SESSION?x=1"],
                                             [8, 2, 2], [8, 3, 150], [11, 4, "NONCE-1"]]]]))
        if name in ("checkQrCodeVerified", "checkPinCodeVerified"):
            assert url.endswith(config.SQR_LP_PATH)
            assert headers["x-line-access"] == "SQ-SESSION" and headers["x-lst"] == "150000"  # from field 3
            if self.poll_timeouts:
                self.poll_timeouts -= 1
                raise httpx.ReadTimeout("timeout")
            return Resp(reply(name, [[12, 0, []]]))
        if name == "verifyCertificate":
            if self.with_cert_ok and req.get(2) == b"CERT-OLD":
                return Resp(reply(name, [[12, 0, []]]))
            return Resp(reply(name, [[12, 1, [[8, 1, 20], [11, 2, "certificate invalid"]]]]))
        if name == "createPinCode":
            return Resp(reply(name, [[12, 0, [[11, 1, "123456"]]]]))
        if name == "qrCodeLoginV2ForSecure":
            assert req[4] is True and req[2] and req[3] == b"MAC" and req[5] == b"NONCE-1"
            shared = self.phone.shared(base64.b64decode(self.qr_secret))
            key, iv = keychain.channel_key_iv(shared)
            enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
            plain = key_chain_plain([{"keyId": 4242, "pub": self.my_key[0], "priv": self.my_key[1]}])
            ct = enc.update(plain) + enc.finalize()
            meta = {"encryptedKeyChain": base64.b64encode(ct).decode(), "keyId": "4242",
                    "publicKey": self.phone.public_b64, "e2eeVersion": "1", "errorCode": "SUCCESS"}
            return Resp(reply(name, [[12, 0, [
                [11, 1, "CERT-NEW"],
                [12, 3, [[11, 1, "ACCESS"], [11, 2, "REFRESH"], [10, 3, 604800],
                         [11, 5, "LSID"], [10, 6, 1700000000]]],
                [11, 4, "u0123456789abcdef0123456789abcdef"],
                [13, 10, [11, 11, meta]],
            ]]]))
        raise AssertionError(name)


def run_login(fake: FakeLegy, tmp: Path, cert=None):
    config.STATE_DIR = tmp
    config.TOKENS_FILE = tmp / "native_tokens.json"
    config.CERT_FILE = tmp / "native_sqr_cert"
    config.E2EE_KEYS_FILE = tmp / "native_e2ee_keys.json"
    if cert:
        config.CERT_FILE.write_text(cert)
    pins, qrs, log = [], [], []

    def on_qr(url):
        qrs.append(url)
        fake.qr_secret = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["secret"]
        from urllib.parse import unquote
        fake.qr_secret = unquote(fake.qr_secret)

    t = NativeTransport(client=fake)
    res = NativeQRLogin(transport=t, status=log.append, on_qr=on_qr, on_pin=pins.append).login()
    return res, pins, qrs


def test_headers():
    h = NativeTransport.base_headers()
    assert h["x-line-application"].startswith("DESKTOPMAC\t26.5.0\tMAC\t")
    assert h["user-agent"].startswith("DESKTOP:MAC:") and h["content-type"] == "application/x-thrift"
    assert "x-hmac" not in h and "origin" not in h
    assert "x-lal" not in h and "x-lpv" not in h and h["accept-language"] == "zh-TW"


def test_qr_url():
    c = keychain.CurveKey()
    u = qr_url("https://line.me/R/au/lgn/sq/ABC?secret=old&foo=1", c)
    assert "secret=old" not in u and "foo=1" in u and u.endswith("&e2eeVersion=1")


def test_pin_flow_and_key_chain():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy()
        res, pins, qrs = run_login(fake, Path(d))
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified", "checkQrCodeVerified",
                         "createPinCode", "checkPinCodeVerified", "qrCodeLoginV2ForSecure"], names
        assert "verifyCertificate" not in names          # no certificate saved yet
        assert pins == ["123456"] and len(qrs) == 1
        assert res.mid.startswith("u0123") and res.access_token == "ACCESS" and res.refresh_token == "REFRESH"
        assert res.token_v3["durationUntilRefreshInSec"] == 604800 and res.token_v3["loginSessionId"] == "LSID"
        assert res.e2ee_key_ids == [4242], res.e2ee_error
        import json
        keys = json.loads(config.E2EE_KEYS_FILE.read_text())[res.mid]["4242"]
        assert base64.b64decode(keys["privateKey"]) == fake.my_key[1]
        rec = json.loads(config.TOKENS_FILE.read_text())
        assert rec["auth_token"] == "ACCESS" and rec["device_type"] == "DESKTOPMAC"
        assert config.CERT_FILE.read_text() == "CERT-NEW"
        assert all(c[0].startswith(config.HOST) for c in fake.calls)


def test_certificate_skips_pin():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(with_cert_ok=True, poll_timeouts=0)
        res, pins, _ = run_login(fake, Path(d), cert="CERT-OLD")
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified", "verifyCertificate",
                         "qrCodeLoginV2ForSecure"], names
        assert pins == [] and res.access_token == "ACCESS"


def test_wrong_channel_key_rejected():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=0)
        orig = fake.post

        def post(url, content=None, headers=None, timeout=None):
            if read_call(content)[0] == "qrCodeLoginV2ForSecure":
                fake.qr_secret = keychain.CurveKey().public_b64      # phone used another key
            return orig(url, content=content, headers=headers, timeout=timeout)
        fake.post = post
        res, _, _ = run_login(fake, Path(d))
        assert res.access_token == "ACCESS" and res.e2ee_key_ids == [] and res.e2ee_error


def test_declared_exception():
    try:
        unwrap_result("verifyCertificate", {1: {1: 20, 2: b"certificate invalid"}})
    except NativeError as e:
        assert e.code == 20 and "invalid" in e.message
    else:
        raise AssertionError("no exception")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native offline tests passed")
