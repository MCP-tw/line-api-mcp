import json
import os
import random
import tempfile
import time
from pathlib import Path

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]

from _out import write

from src.android import client as AC
from src.android import config as A
from src.android.settings import AndroidDeviceState, device_file, state_file
from src.common import token_store as TS
from src.common.thrift import types
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields
from src.native.transport import NativeTransport

NOW = 1_800_000_000
ME = "u" + "0" * 32
ANDROID_ID = "0123456789abcdef"
V3 = {"accessToken": "TOKEN", "refreshToken": "REFRESH", "durationUntilRefreshInSec": 10}
SETTING_VALUE = [[12, 1, [[12, 1, [[12, 1, [[2, 1, True]]], [10, 2, 1700000000000]]]]]]

time.time = lambda: float(NOW)
random.uniform = lambda a, b: a + (b - a) * 0.25


class IOFailure(Exception):
    pass


import httpx  # noqa: E402


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def exc(name, code):
    return reply(name, [[12, 1, [[8, 1, code], [11, 2, "x"]]]])


class Resp:
    def __init__(self, content, status=200, headers=None):
        self.content, self.status_code, self.text = content, status, ""
        self.headers = headers or {}


def default_answer(name, args, config):
    if name == "getProfile":
        return Resp(reply(name, [[12, 0, [[11, 1, ME], [11, 20, "Me"], [11, 12, "TW"]]]]))
    if name == "bulkGetSetting":
        keys = [e[1].decode() for e in args[2][1]]
        return Resp(reply(name, [[12, 0, [[13, 1, [11, 12, {k: SETTING_VALUE for k in keys}]]]]]))
    if name == "getConfigurations":
        return Resp(reply(name, [[12, 0, [[10, 1, 7], [13, 2, [11, 11, config]]]]]))
    if name == "getSettings":
        return Resp(reply(name, [[12, 0, [[2, 61, True]]]]))
    if name == "notifyRegistrationComplete":
        return Resp(reply(name, []))
    if name == "refresh":
        return Resp(reply(name, [[12, 0, [[11, 1, "TOKEN2"], [10, 2, 3600], [10, 4, 1]]]]))
    if name == "reportRefreshedAccessToken":
        return Resp(reply(name, [[12, 0, []]]))
    raise AssertionError(name)


class Fake:
    def __init__(self, script=None, config=None):
        self.calls = []
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.config = config if config is not None else {"function.e2ee": "Y",
                                                          "function.media.message.flow.v2.image": "Y"}

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        args = _read_struct(r)
        rec = {"path": url.split("legy.line-apps.com", 1)[1], "method": name,
               "headers": [[k, v] for k, v in (headers or {}).items()], "body": content.hex()}
        self.calls.append(rec)
        queue = self.script.get(name)
        ans = queue.pop(0) if queue else default_answer(name, args, self.config)
        if isinstance(ans, Exception):
            rec["reply"] = {"io": str(ans)}
            raise ans
        rec["reply"] = {"status": ans.status_code, "body": ans.content.hex(),
                        "headers": [[k, v] for k, v in ans.headers.items()]}
        return ans


def use_tmp(tmp: Path):
    A.TOKENS_FILE = tmp / "android_tokens.json"
    A.CERT_FILE = tmp / "android_sqr_cert"
    A.E2EE_KEYS_FILE = tmp / "android_e2ee_keys.json"
    A.DB_KEYS_FILE = tmp / "android_db_keys.json"
    device_file(A.TOKENS_FILE).write_text(json.dumps({"android_id": ANDROID_ID}))


def new_process():
    AC._REQ_SEQ.clear()
    AC._STARTED.clear()


def client(fake, *, token="TOKEN", refresh=None, v3=None, saved_at=None, save=False, sleeps=None):
    new_process()
    c = AC.AndroidClient(token, ME, transport=NativeTransport(client=fake, device=A.ANDROID_TABLET), e2ee=False,
                         refresh_token=refresh, token_v3=dict(v3) if v3 is not None else None,
                         token_saved_at=saved_at,
                         on_token_refresh=(lambda v: TS.save_token_v3(v, path=A.TOKENS_FILE)) if save else None)
    if sleeps is not None:
        c._sleep = sleeps.append
    return c


def refresh_client(fake, sleeps, **kw):
    kw.setdefault("refresh", "REFRESH")
    kw.setdefault("v3", V3)
    kw.setdefault("saved_at", NOW - 3600)
    return client(fake, save=True, sleeps=sleeps, **kw)


def tokens():
    rec = TS.load(A.TOKENS_FILE)
    if not rec:
        return None
    return {k: rec.get(k) for k in ("auth_token", "refresh_token", "mid", "token_v3", "saved_at")}


def state():
    rec = json.loads(state_file(A.TOKENS_FILE).read_text()).get(ME, {}) if state_file(A.TOKENS_FILE).exists() else {}
    local = A.TOKENS_FILE.with_name("android_local.json")
    profile = (json.loads(local.read_text()).get(ME) or {}).get("profile") if local.exists() else None
    return {"configMap": rec.get("configMap") or {}, "e2eeEnable": bool(rec.get("e2eeEnable", False)),
            "retryNotify": AndroidDeviceState(device_file(A.TOKENS_FILE)).retry_notify_registration_complete,
            "profile": profile, "tokens": tokens()}


def err_text(f):
    try:
        f()
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    return None


def save_login(**extra):
    TS.save({"auth_token": "TOKEN", "refresh_token": "REFRESH", "mid": ME, "token_v3": dict(V3),
             "saved_at": NOW - 3600, "login_at": 1, **extra}, A.TOKENS_FILE)


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def run(fn):
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        out = fn()
        out["name"] = fn.__name__
        return out


def post_login_case(fail=None, preload=False):
    script = {name: [Resp(exc(name, code))] for name, code in (fail or {}).items() if isinstance(code, int)}
    if (fail or {}).get("bulkGetSetting") == "error-key":
        keys = AC.bulk_setting_chunks()[0]
        values = {k: SETTING_VALUE for k in keys}
        values[keys[0]] = [[12, 2, [[8, 1, 1]]]]
        script["bulkGetSetting"] = [Resp(reply("bulkGetSetting", [[12, 0, [[13, 1, [11, 12, values]]]]]))]
    if preload:
        from src.android.settings import AndroidAccountState
        AndroidAccountState(state_file(A.TOKENS_FILE), ME).apply_configurations(3, {"a": "b"})
    fake = Fake(script)
    c = client(fake)
    out = c.post_login_sync()
    return {"setup": {"fail": fail or {}, "preload": preload},
            "result": {**out, "steps": [list(s) for s in out["steps"]]},
            "exchanges": fake.calls, "state": state(), "profileRegionCode": c.profile_region_code}


@case
def post_login_success():
    return post_login_case()


@case
def post_login_profile_fails():
    return post_login_case({"getProfile": 5})


@case
def post_login_bulk_fails():
    return post_login_case({"bulkGetSetting": 1})


@case
def post_login_bulk_error_key():
    return post_login_case({"bulkGetSetting": "error-key"})


@case
def post_login_configurations_fail():
    return post_login_case({"getConfigurations": 1})


@case
def post_login_settings_fail():
    return post_login_case({"getSettings": 1})


@case
def post_login_notify_fails():
    return post_login_case({"notifyRegistrationComplete": 5})


@case
def post_login_configuration_loaded():
    return post_login_case(preload=True)


@case
def startup_retry():
    fake = Fake({"notifyRegistrationComplete": [Resp(exc("notifyRegistrationComplete", 5))]})
    c = client(fake)
    c.post_login_sync()
    same = c.startup()
    n = len(fake.calls)
    next_start = client(fake).startup()
    after = client(fake).startup()
    return {"results": [same, next_start, after], "startup_from": n, "exchanges": fake.calls, "state": state()}


@case
def configurations_revision():
    fake = Fake()
    c = client(fake)
    a = c.get_configurations(2)
    b = c.get_configurations(3)
    c2 = client(fake)
    c2.get_configurations(2)
    return {"results": [a, b], "exchanges": fake.calls, "state": state()}


@case
def bulk_chunks():
    return {"default": AC.bulk_setting_chunks(), "k33": AC.bulk_setting_chunks([f"k{i}" for i in range(33)])}


def refresh_case(script=None, calls=1, **kw):
    save_login(token_v3=dict(kw.get("v3", V3)))
    sleeps = []
    fake = Fake(script)
    c = refresh_client(fake, sleeps, **kw)
    errors = [err_text(lambda: c.get_profile()) for _ in range(calls)]
    return {"exchanges": fake.calls, "sleeps": sleeps, "errors": errors, "accessToken": c.access_token,
            "refreshToken": c.refresh_token, "retryAt": c._refresh_retry_at, "state": state()}


@case
def refresh_round():
    return refresh_case(calls=2)


@case
def refresh_not_due():
    return refresh_case(saved_at=NOW)


@case
def refresh_issue_time_ignored():
    return refresh_case(v3={**V3, "tokenIssueTimeEpochSec": 1}, saved_at=NOW)


@case
def refresh_http_retry():
    return refresh_case({"refresh": [Resp(b"", status=500), Resp(b"", status=502)]})


@case
def refresh_http_persistent():
    return refresh_case({"refresh": [Resp(b"", status=500)] * 50}, calls=2)


@case
def refresh_io_report():
    return refresh_case({"reportRefreshedAccessToken": [httpx.ConnectError("down")] * 4})


@case
def refresh_server_policy():
    return refresh_case({"refresh": [Resp(b"", status=500)]}, v3={**V3, "refreshApiRetryPolicy": {
        "initialDelayInMillis": 5000, "maxDelayInMillis": 8000, "multiplier": 2.0, "jitterRate": 0.0}})


@case
def refresh_response_policy():
    answer = reply("refresh", [[12, 0, [[11, 1, "TOKEN2"], [10, 2, 3600], [12, 3, [[10, 1, 2000], [10, 2, 9000],
                                                                                [4, 3, 3.0], [4, 4, 0.5]]],
                                         [10, 4, 1], [11, 5, "REFRESH2"]]]])
    return refresh_case({"refresh": [Resp(answer)]})


@case
def refresh_invalid_report():
    return refresh_case({"reportRefreshedAccessToken": [Resp(exc("reportRefreshedAccessToken", 1000))]})


@case
def refresh_invalid_refresh():
    out = refresh_case({"refresh": [Resp(exc("refresh", 1000))] * 2})
    fake = Fake()
    rec = TS.load(A.TOKENS_FILE)
    c = client(fake, refresh=rec.get("refresh_token"), v3=rec.get("token_v3"), saved_at=rec.get("saved_at"))
    out["restart"] = {"refreshToken": c.refresh_token, "due": c._refresh_due()}
    return out


@case
def refresh_required_header():
    first = Resp(reply("getProfile", [[12, 0, [[11, 1, ME]]]]), headers={"x-line-access-refresh-required": "1"})
    return refresh_case({"getProfile": [first]}, saved_at=NOW)


@case
def must_refresh_119():
    return refresh_case({"getProfile": [Resp(exc("getProfile", 119))]}, saved_at=NOW)


@case
def must_refresh_119_failing():
    return refresh_case({"getProfile": [Resp(exc("getProfile", 119))] * 2,
                         "refresh": [Resp(b"", status=500)] * 10}, saved_at=NOW, calls=2)


@case
def no_refresh_token():
    fake = Fake()
    c = client(fake)
    return {"error": err_text(c.renew_token), "exchanges": fake.calls}


def force_logout_case(code):
    save_login()
    fake = Fake({"getSettings": [Resp(exc("getSettings", code))]})
    c = client(fake, refresh="REFRESH", v3=V3, saved_at=NOW)
    return {"error": err_text(c.get_settings), "exchanges": fake.calls, "state": state()}


@case
def force_logout_code_1():
    return force_logout_case(1)


@case
def force_logout_code_5():
    return force_logout_case(5)


@case
def force_logout_other_path():
    save_login()
    fake = Fake({"bulkGetSetting": [Resp(exc("bulkGetSetting", 8))]})
    c = client(fake, refresh="REFRESH", v3=V3, saved_at=NOW)
    return {"error": err_text(c.bulk_get_settings), "exchanges": fake.calls, "state": state()}


write("session.json", {"now": NOW, "mid": ME, "android_id": ANDROID_ID, "cases": [run(f) for f in CASES]})
