import base64
import hashlib
import json
import os
import random

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]

from _out import write

import httpx
import qrcode
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from src.android import backend as B
from src.android import config as A
from src.android.client import AndroidClient
from src.android.local_db import AndroidLocalDB, db_file
from src.android.transport import AndroidTransport
from src.common import login_web, token_store
from src.common.qr_text import render_qr_text
from src.common.thrift.protocol import TCompactProtocol, _write_struct_fields
from src.native import keychain as K
from src.native import qr_login as Q
from src.native.local_store import local_file

ME = "u" + "a" * 32
OUR = hashlib.sha256(b"curve").digest()
PHONE = hashlib.sha256(b"phone").digest()
SESSION = "SQ" + "s" * 30
CALLBACK = "https://line.me/R/au/lgn/sq/" + SESSION + "?foo=a+b%21&secret=old&e2eeVersion=9&empty"
POST_LOGIN = {"result": "Success"}


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def reply(method: str, fields: list) -> dict:
    w = TCompactProtocol.Writer()
    w.write_message_begin(method, 2, 1)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return {"content": w.getvalue().hex()}


def ok(method, fields):
    return reply(method, [[12, 0, fields]])


def exc(method, code, message="failed"):
    return reply(method, [[12, 1, [[8, 1, code], [11, 2, message]]]])


TIMEOUT = {"timeout": True}


def key_entry(kid, seed, version=1, created=1700000000000):
    priv = hashlib.sha256(seed).digest()
    pub = X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes_raw()
    return [[8, 1, version], [8, 2, kid], [11, 4, pub], [11, 5, priv], [10, 6, created]]


def meta(entries=None, *, key_id="1001", hash_ok=True, with_hash=True, pad_ok=True, error_code="SUCCESS",
         raw_plain=None):
    our_pub = X25519PrivateKey.from_private_bytes(OUR).public_key().public_bytes_raw()
    phone = X25519PrivateKey.from_private_bytes(PHONE)
    key, iv = K.channel_key_iv(phone.exchange(X25519PublicKey.from_public_bytes(our_pub)))
    if raw_plain is None:
        w = TCompactProtocol.Writer()
        _write_struct_fields(w, [[15, 1, [12, entries if entries is not None else [key_entry(1001, b"k1")]]]])
        w.write_field_stop()
        plain = w.getvalue()
    else:
        plain = raw_plain
    n = 16 - len(plain) % 16
    plain += bytes([n]) * n if pad_ok else bytes(n)
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = enc.update(plain) + enc.finalize()
    out = {"encryptedKeyChain": b64(ct), "publicKey": b64(phone.public_key().public_bytes_raw())}
    if with_hash:
        h = K.key_chain_hash(key, ct)
        out["hashKeyChain"] = b64(h if hash_ok else bytes(16))
    if key_id is not None:
        out["keyId"] = key_id
    if error_code is not None:
        out["errorCode"] = error_code
    return out


def login_response(metadata=None, *, access="ACCESS", refresh="REFRESH", mid=ME, cert=" CERT ", policy=None,
                   v3=True, legacy_access=None):
    fields = [[11, 1, cert]]
    if legacy_access:
        fields.append([11, 2, legacy_access])
    if v3:
        pol = policy if policy is not None else [[10, 1, 1000], [10, 2, 60000], [4, 3, 2.0], [4, 4, 0.1]]
        t = [[11, 1, access], [11, 2, refresh], [10, 3, 2592000]]
        if pol:
            t.append([12, 4, pol])
        t += [[11, 5, "LSID"], [10, 6, 1700000000]]
        fields.append([12, 3, t])
    if mid:
        fields.append([11, 4, mid])
    if metadata is not None:
        fields.append([13, 10, [11, 11, metadata]])
    return ok("qrCodeLoginV2ForSecure", fields)


def start(count=2, interval=150):
    qr = [[11, 1, CALLBACK], [11, 4, "NONCE"]]
    if count is not None:
        qr.append([8, 2, count])
    if interval is not None:
        qr.append([8, 3, interval])
    return [ok("createSession", [[11, 1, SESSION]]), ok("createQrCodeForSecure", qr)]


class Resp:
    def __init__(self, status, content):
        self.status_code, self.content, self.headers = status, content, {}
        self.text = content.decode("utf-8", "replace")


class FakeHttp:
    def __init__(self, script):
        self.script, self.requests = list(script), []

    def post(self, url, content, headers, timeout):
        self.requests.append({"path": url[len(A.HOST):], "body": content.hex(),
                              "headers": [[k, v] for k, v in headers.items()], "timeout": timeout.read})
        step = self.script.pop(0)
        if step.get("timeout"):
            raise httpx.ReadTimeout("timed out")
        return Resp(step.get("status", 200), bytes.fromhex(step.get("content", "")))

    def close(self):
        pass


def clean():
    for f in (A.TOKENS_FILE, A.E2EE_KEYS_FILE, A.CERT_FILE, local_file(A.TOKENS_FILE), db_file(A.TOKENS_FILE)):
        f.unlink(missing_ok=True)


def state():
    tokens = json.loads(A.TOKENS_FILE.read_text()) if A.TOKENS_FILE.exists() else None
    if tokens:
        tokens = {k: v for k, v in tokens.items() if k not in ("saved_at", "login_at")}
    keys = json.loads(A.E2EE_KEYS_FILE.read_text()) if A.E2EE_KEYS_FILE.exists() else None
    return {"tokens": tokens, "e2ee_keys": keys, "certificate": A.CERT_FILE.exists()}


def login_case(name, script, *, saved=None, post_login=None, cert=None):
    global POST_LOGIN
    clean()
    if saved:
        token_store.save(saved, A.TOKENS_FILE)
    if cert:
        A.CERT_FILE.write_text(cert)
    POST_LOGIN = post_login or {"result": "Success"}
    http = FakeHttp(script)
    t = AndroidTransport(client=http, device=A.ANDROID_TABLET)
    events = []
    login = Q.NativeQRLogin(transport=t, status=lambda m: events.append(["status", m]),
                            on_qr=lambda u: events.append(["qr", u]), on_pin=lambda p: events.append(["pin", p]))
    try:
        r = login.login()
        result = {"mid": r.mid, "access_token": r.access_token, "refresh_token": r.refresh_token,
                  "token_v3": r.token_v3, "certificate": r.certificate, "e2ee_key_ids": r.e2ee_key_ids,
                  "e2ee_error": r.e2ee_error, "post_login": r.post_login}
    except Exception as e:
        result = {"error": str(e)}
    assert not http.script, name
    return {"name": name, "saved": saved, "certificate_before": cert, "post_login": POST_LOGIN,
            "script": script, "requests": http.requests, "events": events, "result": result, **state()}


def logout_case(name, *, saved, keys=True, local=True, db=True, cert=True, forget=False, server=None):
    clean()
    if saved is not None:
        token_store.save(saved, A.TOKENS_FILE)
    mid = (saved or {}).get("mid") or ME
    if keys:
        K.save_keys(mid, {1001: {"keyId": 1001, "version": 1, "publicKey": b64(bytes(32)),
                                 "privateKey": b64(bytes(32)), "createdTime": 0}}, A.E2EE_KEYS_FILE)
    if local:
        local_file(A.TOKENS_FILE).write_text(json.dumps({mid: {"contacts": {"u1": {"mid": "u1"}}}}))
    if db:
        AndroidLocalDB(db_file(A.TOKENS_FILE), mid).add_message(
            "u" + "b" * 32, {"id": "1", "from": "u" + "b" * 32, "to": mid, "createdTime": 1, "contentType": 0,
                             "text": "hi"}, count_unread=False)
    if cert:
        A.CERT_FILE.write_text("CERT")
    script = [server] if server else []
    http = FakeHttp(script)
    B.AndroidPlatform.transport = lambda self: AndroidTransport(client=http, device=A.ANDROID_TABLET)
    result = B.AndroidPlatform().logout(None, forget_certificate=forget)
    assert not http.script, name
    return {"name": name, "saved": saved, "keys": keys, "local": local, "db": db, "certificate_before": cert,
            "forget_certificate": forget, "script": script, "requests": http.requests, "result": result,
            **state()}


def login_fixture():
    Q.CurveKey = lambda: K.CurveKey(X25519PrivateKey.from_private_bytes(OUR))
    AndroidClient.post_login_sync = lambda self: POST_LOGIN
    full = meta([key_entry(1002, b"k2", created=5), key_entry(1001, b"k1", version=0)])
    cases = [
        login_case("certificate_accepted", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                                      login_response(full)]),
        login_case("pin", start() + [ok("checkQrCodeVerified", []), exc("verifyCertificate", 2),
                                     ok("createPinCode", [[11, 1, "123456"]]), ok("checkPinCodeVerified", []),
                                     login_response(meta())], cert="OLD"),
        login_case("qr_poll_retries", start(count=3, interval=40) + [TIMEOUT, TIMEOUT, ok("checkQrCodeVerified", []),
                                                                     ok("verifyCertificate", []),
                                                                     login_response(meta())]),
        login_case("qr_poll_exhausted", start(count=2) + [TIMEOUT, TIMEOUT]),
        login_case("qr_poll_defaults", start(count=None, interval=None) + [TIMEOUT]),
        login_case("qr_poll_zero", start(count=0, interval=0) + [ok("checkQrCodeVerified", []),
                                                                 ok("verifyCertificate", []),
                                                                 login_response(meta(), cert="")]),
        login_case("pin_poll_timeout", start() + [ok("checkQrCodeVerified", []), exc("verifyCertificate", 2),
                                                  ok("createPinCode", [[11, 1, "654321"]]), TIMEOUT]),
        login_case("verify_other_error", start() + [ok("checkQrCodeVerified", []), exc("verifyCertificate", 3, "bad")]),
        login_case("poll_http_error", start() + [{"status": 500, "content": b"oops".hex()}]),
        login_case("create_session_error", [exc("createSession", 1, "nope")]),
        login_case("no_metadata", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                             login_response()]),
        login_case("no_hash", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                         login_response(meta(with_hash=False))]),
        login_case("hash_mismatch", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                               login_response(meta(hash_ok=False))]),
        login_case("bad_padding", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                             login_response(meta(pad_ok=False))]),
        login_case("missing_key_id", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                                login_response(meta(key_id="999"))]),
        login_case("error_code", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                            login_response(meta(error_code="FAIL"))]),
        login_case("empty_chain", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                             login_response(meta([]))]),
        login_case("short_key", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                           login_response(meta([[[8, 2, 7], [11, 4, b"x"], [11, 5, b"y"]]]))]),
        login_case("partial_policy", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                                login_response(meta(), policy=[[10, 1, 500]])]),
        login_case("legacy_access", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                               login_response(meta(), v3=False, legacy_access="LEGACY")]),
        login_case("no_access", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                           login_response(meta(), v3=False)]),
        login_case("merge_saved", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                             login_response(meta(), refresh="")],
                   saved={"auth_token": "OLD", "refresh_token": "OLDR", "mid": "u" + "e" * 32,
                          "token_v3": {"refreshToken": "OLDR", "refreshInvalidFor": "X", "accessToken": "OLD"}}),
        login_case("post_login_failure", start() + [ok("checkQrCodeVerified", []), ok("verifyCertificate", []),
                                                    login_response(meta())],
                   post_login={"result": "Failure", "failed_at": "getProfile", "error": "getProfile: code=1 x"}),
    ]
    logout_ok = ok("logoutV2", [])
    logouts = [
        logout_case("server_ok", saved={"auth_token": "TOKEN", "mid": ME}, server=logout_ok),
        logout_case("server_error", saved={"auth_token": "TOKEN", "mid": ME}, server=exc("logoutV2", 1, "invalid"),
                    forget=True),
        logout_case("http_error", saved={"auth_token": "TOKEN", "mid": ME}, server={"status": 401, "content": ""},
                    keys=False, db=False),
        logout_case("no_mid", saved={"auth_token": "TOKEN"}),
        logout_case("no_token", saved={"mid": ME}, cert=False, forget=True),
        logout_case("nothing_saved", saved=None, keys=False, local=False, db=False, cert=False),
    ]
    return {"me": ME, "curve_private": b64(OUR), "login": cases, "logout": logouts}


def qr_fixture():
    rnd = random.Random(7)
    texts = ["", "hello", "12345678901234567890", "123456789012345678901", "HELLO WORLD",
             "HTTPS://LINE.ME/R/AU/LGN/SQ/ABCDEFGHIJKLMNOPQRSTUVWXYZ",
             "abc" + "0" * 25 + "def" + "XYZ" * 8 + "ghi", "日本語テキスト", "a" * 300, "1" * 700]
    for _ in range(30):
        sec = b64(bytes(rnd.randrange(256) for _ in range(32)))
        sid = "".join(rnd.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(30))
        texts.append(Q.qr_url(f"https://line.me/R/au/lgn/sq/SQ{sid}", type("C", (), {"public_b64": sec})()))
    matrices = []
    for text in texts:
        for ec, name in ((qrcode.constants.ERROR_CORRECT_L, "L"), (qrcode.constants.ERROR_CORRECT_M, "M")):
            q = qrcode.QRCode(border=0, error_correction=ec)
            q.add_data(text)
            q.make(fit=True)
            matrices.append({"text": text, "ec": name,
                             "rows": ["".join("1" if c else "0" for c in row) for row in q.get_matrix()]})
    rendered = [{"text": t, "theme": theme, "out": render_qr_text(t, theme)}
                for t in texts[:3] + texts[-3:] for theme in ("dark", "light")]
    urls = [{"callback": c, "secret": "ab+/c=", "url": Q.qr_url(c, type("C", (), {"public_b64": "ab+/c="})())}
            for c in (CALLBACK, "https://line.me/R/au/lgn/sq/X", "https://h/p?a=1&a=2&b=%E4%BD%A0#frag",
                      "https://h/p?x=%zz&y=a%2", "https://h/p?=v&k")]
    return {"matrices": matrices, "text": rendered, "qr_url": urls}


def status_fixture():
    class Res:
        mid = ME
        e2ee_key_ids = [1, 2]

    login_web.threading.Timer = lambda *a, **k: type("T", (), {"start": lambda self: None})()
    steps = []
    s = login_web.LoginSession(lambda *a: None)

    def snap(action, arg=None):
        st = s.status()
        steps.append({"action": action, "arg": arg, "status": st, "active": s.active,
                      "qr_text": s.qr_text("dark"), "png": s.qr_png_b64 is not None})

    snap("start")
    s._on_status("Scan the QR code with LINE on your phone")
    snap("status", "Scan the QR code with LINE on your phone")
    s._on_qr("https://line.me/R/au/lgn/sq/SQx?secret=a&e2eeVersion=1")
    snap("qr", "https://line.me/R/au/lgn/sq/SQx?secret=a&e2eeVersion=1")
    s._on_qr("https://line.me/R/au/lgn/sq/SQy?secret=b&e2eeVersion=1")
    snap("qr", "https://line.me/R/au/lgn/sq/SQy?secret=b&e2eeVersion=1")
    s._on_status("verifyCertificate: code 2 → PIN")
    snap("status", "verifyCertificate: code 2 → PIN")
    s._on_pin("123456")
    snap("pin", "123456")
    s._on_status("PIN confirmed")
    snap("status", "PIN confirmed")
    s.flow = lambda *a: Res()
    s._run()
    snap("done")
    f = login_web.LoginSession(lambda *a: (_ for _ in ()).throw(TimeoutError("checkQrCodeVerified: no answer from the phone")))
    f._run()
    steps.append({"action": "failed", "arg": "checkQrCodeVerified: no answer from the phone", "status": f.status(),
                  "active": f.active, "qr_text": None, "png": False})
    q = qrcode.QRCode(box_size=8, border=2)
    q.add_data(steps[2]["arg"])
    q.make()
    png = {"url": steps[2]["arg"], "side": (q.modules_count + 4) * 8}
    return {"steps": steps, "png": png}


write("qr.json", qr_fixture())
write("login.json", {**login_fixture(), "status": status_fixture()})
