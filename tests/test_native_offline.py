"""Native (DESKTOPMAC) QR login, offline: a fake legy answers the TCompact calls.

Checks the request encoding (method, struct, long-poll headers), the PIN path (only on
verifyCertificate code 2), long-poll re-sends only on HTTP 408 (Mac) / read timeouts
(Android), Mac timeouts max(interval, 120) / PIN 120 s, getServerTime after getEncryptedIdentity, token / certificate
persistence, X-Line-Next-Access and the Letter Sealing key chain unwrap (phone side simulated with a
second X25519 key). No network; state files go to a temp dir.
"""
import base64
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.common.thrift import types  # noqa: E402
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402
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
    pad = 16 - len(data) % 16                        # PKCS7 (Android checks it; Mac ignores the tail)
    return data + bytes([pad]) * pad


class Resp:
    def __init__(self, content, status=200, headers=None):
        self.content, self.status_code, self.text = content, status, ""
        self.headers = headers or {}


class FakeLegy:
    """requests.Session stand-in implementing SecondaryQrCodeLoginService."""

    def __init__(self, with_cert_ok=False, poll_timeouts=1, verify_code=2):
        self.calls = []
        self.with_cert_ok = with_cert_ok
        self.poll_timeouts = poll_timeouts
        self.verify_code = verify_code
        self.lp_count, self.lp_interval = 2, 150         # createQrCodeForSecure fields 2 / 3
        self.local_timeouts = False                      # Mac: httpx timeout instead of HTTP 408
        self.timeouts = []
        self.seqid = 0                                   # TMessage seqid the device must send
        self.phone = keychain.CurveKey()
        self.qr_secret = None
        self.my_key = (b"\x11" * 32, b"\x22" * 32)

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        name, args = read_call(content)
        assert TCompactProtocol.Reader(content).read_message_begin()[2] == self.seqid   # Mac 0
        req = args.get(1, {})
        self.calls.append((url, name, req, dict(headers or {})))
        self.timeouts.append((name, timeout))
        if name == "createSession":
            return Resp(reply(name, [[12, 0, [[11, 1, "SQ-SESSION"]]]]))
        if name == "getEncryptedIdentity":
            assert args == {} and headers["x-line-access"] == "ACCESS"
            return Resp(reply(name, [[11, 0, "0123456789abcdef0123456789abcdef"]]))
        if name == "getServerTime":
            assert url.endswith("/S4") and args == {} and headers["x-line-access"] == "ACCESS"
            return Resp(reply(name, [[10, 0, 1764200000000]]))
        assert req[1] == b"SQ-SESSION"
        if name not in ("checkQrCodeVerified", "checkPinCodeVerified"):
            assert "x-line-access" not in {k.lower() for k in (headers or {})}, name   # other login calls
        if name == "createQrCodeForSecure":
            return Resp(reply(name, [[12, 0, [[11, 1, "https://line.me/R/au/lgn/sq/SQ-SESSION?x=1"],
                                             [8, 2, self.lp_count], [8, 3, self.lp_interval],
                                             [11, 4, "NONCE-1"]]]]))
        if name in ("checkQrCodeVerified", "checkPinCodeVerified"):
            assert url.endswith(config.SQR_LP_PATH)
            assert headers == {"x-line-access": "SQ-SESSION"}               # no x-lst
            mac = self.seqid == 0
            if mac and name == "checkPinCodeVerified":
                assert timeout == 120 + 10                                    # Mac PIN poll: fixed 120 s
            elif mac:
                assert timeout == max(self.lp_interval, 120) + 10, timeout    # Mac: max(field 3, 120)
            elif name == "checkPinCodeVerified":
                assert timeout == 120                                         # Android PIN: withTimeout(120 s), fg5.o.J
            else:
                assert timeout == self.lp_interval + 10                       # Android: field 3 as given
            if self.poll_timeouts:
                self.poll_timeouts -= 1
                if mac and not self.local_timeouts:
                    return Resp(b"", status=408)                              # server ended the hold
                raise httpx.ReadTimeout("timeout")
            return Resp(reply(name, [[12, 0, []]]))
        if name == "verifyCertificate":
            self.cert_checked = True
            if self.with_cert_ok and req.get(2) == b"CERT-OLD":
                return Resp(reply(name, [[12, 0, []]]))
            return Resp(reply(name, [[12, 1, [[8, 1, self.verify_code], [11, 2, "certificate invalid"]]]]))
        if name == "createPinCode":
            if not getattr(self, "cert_checked", False):     # live server, 2026-11-27
                return Resp(reply(name, [[12, 1, [[8, 1, 100], [11, 2, "Your QR code has expired."]]]]))
            return Resp(reply(name, [[12, 0, [[11, 1, "123456"]]]]))
        if name == "qrCodeLoginV2ForSecure":
            assert 4 not in req and req[5] == b"NONCE-1"                     # Mac: no autoLoginIsRequired
            assert req[2] == config.system_name().encode() and req[3] == config.model_name().encode()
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
                         [11, 5, "LSID"], [10, 6, int(time.time())]]],
                [11, 4, "u0123456789abcdef0123456789abcdef"],
                [13, 10, [11, 11, meta]],
            ]]]))
        raise AssertionError(name)


def run_login(fake: FakeLegy, tmp: Path, cert=None):
    config.STATE_DIR = tmp
    config.TOKENS_FILE = tmp / "native_tokens.json"
    config.CERT_FILE = tmp / "native_sqr_cert"
    config.E2EE_KEYS_FILE = tmp / "native_e2ee_keys.json"
    config.DB_KEYS_FILE = tmp / "native_db_keys.json"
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
    assert h["x-line-application"].startswith("DESKTOPMAC\t26.5.0.3975\tMAC\t")
    assert h["x-line-application"].split("\t")[3] == config.os_version_tag()
    assert h["user-agent"] == f"DESKTOP:MAC:{config.os_version_tag()}(26.5.0.3975)"
    assert h["content-type"] == "application/x-thrift" and h["accept-encoding"] == "gzip, deflate"
    assert h["x-lal"] == "zh-Hant_TW"
    assert set(h) == {"accept-encoding", "content-type", "user-agent", "x-line-application", "x-lal"}
    # what httpx would put on the wire (built locally, not sent): no httpx Accept / User-Agent
    t = NativeTransport()
    req = t.client.build_request("POST", t.host + "/S4", content=b"", headers={"x-line-access": "T"})
    t.close()
    sent = {k.lower() for k in req.headers}
    assert "accept" not in sent and "accept-language" not in sent and "connection" not in sent
    assert req.headers["user-agent"] == h["user-agent"] and "python-httpx" not in str(req.headers)


def test_lal_and_login_names():
    assert config.lal("zh_TW") == "zh-Hant_TW" and config.lal("zh_CN") == "zh-Hans_CN"
    assert config.lal("zh-TW") == "zh-Hant_TW" and config.lal("es_ES") == "es-es_ES"
    assert config.lal("ja_JP") == "ja_JP" and config.lal("en_US") == "en_US"
    # 0x1000d48ac: only ja / ko / zh-CN / zh-TW / es-ES survive, everything else en_US
    assert config.lal("fr_FR") == "en_US" and config.lal("ko") == "ko_KR" and config.lal("es-MX") == "en_US"
    assert config.lal("zh-Hant-TW") == "zh-Hant_TW" and config.lal("zh-Hans") == "zh-Hans_CN"
    import socket
    orig = socket.gethostname
    try:
        socket.gethostname = lambda: "My-Mac.local"
        assert config.system_name() == "My-Mac"
        socket.gethostname = lambda: "a.b.local"
        assert config.system_name() == "a.b"
        socket.gethostname = lambda: "plain"
        assert config.system_name() == "plain"
    finally:
        socket.gethostname = orig
    assert config.model_name()                       # sysctl hw.model, or "macOS"


def test_mac_paths():
    from src.native.device import MAC
    assert MAC.talk_path_candidates == ("/S4",) and MAC.auth_paths == ("/api/v4p/rs",)
    assert MAC.profile_path == "/PFS4" and MAC.thrift_seqid == 0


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
                         "verifyCertificate", "createPinCode", "checkPinCodeVerified", "qrCodeLoginV2ForSecure",
                         "getEncryptedIdentity", "getServerTime"], names
        assert res.server_time == 1764200000000
        verify = next(c for c in fake.calls if c[1] == "verifyCertificate")
        assert verify[2][2] == b""                       # no certificate saved yet: sent empty, as the Mac app
        assert pins == ["123456"] and len(qrs) == 1
        assert res.mid.startswith("u0123") and res.access_token == "ACCESS" and res.refresh_token == "REFRESH"
        assert res.token_v3["durationUntilRefreshInSec"] == 604800 and res.token_v3["loginSessionId"] == "LSID"
        assert res.e2ee_key_ids == [4242], res.e2ee_error
        assert res.encrypted_identity == "0123456789abcdef0123456789abcdef", res.db_key_error
        import json
        keys = json.loads(config.E2EE_KEYS_FILE.read_text())[res.mid]["4242"]
        assert base64.b64decode(keys["privateKey"]) == fake.my_key[1]
        db_keys = json.loads(config.DB_KEYS_FILE.read_text())
        assert db_keys[res.mid] == "0123456789abcdef0123456789abcdef"
        rec = json.loads(config.TOKENS_FILE.read_text())
        assert rec["auth_token"] == "ACCESS" and rec["device_type"] == "DESKTOPMAC"
        assert config.CERT_FILE.read_text() == "CERT-NEW"
        assert all(c[0].startswith(config.HOST) for c in fake.calls)


def test_other_verify_error_aborts():
    """Only code 2 leads to the PIN; anything else ends the login without createPinCode."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=0, verify_code=5)
        try:
            run_login(fake, Path(d), cert="CERT-OLD")
        except NativeError as e:
            assert e.code == 5
        else:
            raise AssertionError("login went on")
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified", "verifyCertificate"]
        assert config.CERT_FILE.read_text() == "CERT-OLD"            # kept: not a rejection


def test_rejected_certificate_deleted():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=0)
        res, pins, _ = run_login(fake, Path(d), cert="CERT-BAD")
        verify = next(c for c in fake.calls if c[1] == "verifyCertificate")
        assert verify[2][2] == b"CERT-BAD" and pins == ["123456"]        # Mac sends the saved one
        assert config.CERT_FILE.read_text() == "CERT-NEW"


def test_long_poll_limits():
    """Mac: HTTP 408 re-sent on the same session up to longPollingMaxCount (2) requests, then the
    login fails; no new session / QR code."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=5)
        try:
            run_login(fake, Path(d))
        except TimeoutError:
            pass
        else:
            raise AssertionError("no timeout")
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified", "checkQrCodeVerified"]


def test_long_poll_mac_local_timeout_not_resent():
    """Mac: a local httpx timeout is not the app's 408 → the login ends, nothing re-sent."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=5)
        fake.local_timeouts = True
        try:
            run_login(fake, Path(d))
        except TimeoutError:
            pass
        else:
            raise AssertionError("no timeout")
        assert [c[1] for c in fake.calls] == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified"]


def test_long_poll_mac_floors_and_pin_not_resent():
    """Mac: timeout max(interval, 120), count max(count, 1) (server 60 s / 0 → 120 s / 1); the PIN
    poll has a fixed 120 s timeout and a 408 there is not re-sent."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=1)
        fake.lp_count, fake.lp_interval = 0, 60
        try:
            run_login(fake, Path(d))
        except TimeoutError:
            pass
        else:
            raise AssertionError("no timeout")
        assert [c[1] for c in fake.calls] == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified"]
        assert fake.timeouts[-1] == ("checkQrCodeVerified", 130)
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=0)
        orig = fake.post
        state = {"pin": 0}

        def post(url, content=None, headers=None, timeout=None):
            if read_call(content)[0] == "checkPinCodeVerified":
                state["pin"] += 1
                fake.calls.append((url, "checkPinCodeVerified", {}, dict(headers or {})))
                assert timeout == 130 and headers == {"x-line-access": "SQ-SESSION"}
                return Resp(b"", status=408)
            return orig(url, content=content, headers=headers, timeout=timeout)
        fake.post = post
        try:
            run_login(fake, Path(d))
        except TimeoutError:
            pass
        else:
            raise AssertionError("no error")
        assert state["pin"] == 1


def test_long_poll_5xx_not_retried():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(poll_timeouts=0)
        orig = fake.post

        def post(url, content=None, headers=None, timeout=None):
            if read_call(content)[0] == "checkQrCodeVerified":
                fake.calls.append((url, "checkQrCodeVerified", {}, dict(headers or {})))
                return Resp(b"", status=502)
            return orig(url, content=content, headers=headers, timeout=timeout)
        fake.post = post
        try:
            run_login(fake, Path(d))
        except NativeError as e:
            assert e.status == 502
        else:
            raise AssertionError("no error")
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified"]


def test_next_access_rotates_token():
    seen, got = [], []

    class Fake:
        def post(self, url, content=None, headers=None, timeout=None):
            seen.append(dict(headers))
            hdrs = {"X-Line-Next-Access": "NEW"} if len(seen) == 1 else {}
            return Resp(reply("getProfile", [[12, 0, []]]), headers=hdrs)

    t = NativeTransport(client=Fake())
    t.on_next_access = got.append
    t.call("/S4", "getProfile", [], headers={"x-line-access": "OLD"})
    t.call("/S4", "getProfile", [], headers={"x-line-access": "OLD"})
    t.call("/acct/lp/lgn/sq/v1", "checkQrCodeVerified", [], headers={"x-line-access": "SQ-SESSION"})
    assert got == ["NEW"] and t.access_token == "NEW"
    assert [h["x-line-access"] for h in seen] == ["OLD", "NEW", "SQ-SESSION"]


def test_certificate_skips_pin():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeLegy(with_cert_ok=True, poll_timeouts=0)
        res, pins, _ = run_login(fake, Path(d), cert="CERT-OLD")
        names = [c[1] for c in fake.calls]
        assert names == ["createSession", "createQrCodeForSecure", "checkQrCodeVerified", "verifyCertificate",
                         "qrCodeLoginV2ForSecure", "getEncryptedIdentity", "getServerTime"], names
        assert pins == [] and res.access_token == "ACCESS" and res.encrypted_identity == "0123456789abcdef0123456789abcdef"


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
        assert e.code == 20 and "invalid" in e.message and e.declared
    else:
        raise AssertionError("no exception")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native offline tests passed")
