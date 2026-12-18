"""Offline tests for access-token refresh (3.7.2 renewToken + MUST_REFRESH_V3_TOKEN interceptor)."""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
import src.chrome.client as CC  # noqa: E402
from src.common import token_store as TS  # noqa: E402

sleeps = []
CC.time.sleep = lambda x: sleeps.append(round(x, 2))


class R:
    def __init__(s, st, b): s.status_code, s.b = st, b
    def json(s): return s.b
    def raise_for_status(s): pass


def make(seq, token_v3=None, on=None):
    c = CC.LineChromeClient.__new__(CC.LineChromeClient)
    c.auth_token = "OLD"
    c._hmac = type("S", (), {"sign": lambda *a: "h"})()
    c.token_v3 = token_v3 or {"accessToken": "OLD", "refreshToken": "RT1"}
    c.on_token_refresh, c._refresh_lock, log = on, threading.Lock(), []

    class Sess:
        cookies = __import__("requests").cookies.RequestsCookieJar()

        def post(self, url, data=None, headers=None, timeout=None):
            log.append((url.split("/api/")[1], headers["x-line-access"], json.loads(data)))
            return seq.pop(0)
    c._session = Sess()
    return c, log


def ok(d): return R(200, {"code": 0, "message": "OK", "data": d})


need = R(400, {"code": 10051, "message": "RESPONSE_ERROR", "data": {"name": "TalkException", "code": 119}})
fresh = {"accessToken": "NEW", "refreshToken": "RT2", "durationUntilRefreshInSec": "604800",
         "tokenIssueTimeEpochSec": str(int(time.time()))}

tmp = Path(tempfile.mkdtemp()) / "tokens.json"
TS.save({"auth_token": "OLD", "refresh_token": "RT1", "mid": "Ume"}, tmp)
c, log = make([need, ok(fresh), ok({"mid": "Ume"})], on=lambda v3: TS.save_token_v3(v3, path=tmp))
assert c._call("getProfile", [1]) == {"mid": "Ume"}
assert [(p, t) for p, t, _ in log] == [("talk/thrift/Talk/TalkService/getProfile", "OLD"), ("auth/tokenRefresh", "OLD"),
                                       ("talk/thrift/Talk/TalkService/getProfile", "NEW")]
assert log[1][2] == {"refreshToken": "RT1"}
saved = json.loads(tmp.read_text(encoding="utf-8"))
assert (saved["auth_token"], saved["refresh_token"], saved["mid"]) == ("NEW", "RT2", "Ume")
if sys.platform != "win32":
    assert tmp.stat().st_mode & 0o777 == 0o600
assert c._session.cookies.get("lct") == "NEW"   # browser cookie follows the refreshed token
print("119 → tokenRefresh → resend with new token; lct cookie + tokens.json updated (0600) OK")

sleeps.clear()
policy = {"initialDelayInMillis": "1000", "maxDelayInMillis": "10000", "multiplier": 2, "jitterRate": 0.1}
retry = R(400, {"code": 10202, "message": "AUTH_RETRY_REQUIRED"})
c, _ = make([retry, retry, ok(fresh)], {"accessToken": "OLD", "refreshToken": "RT1", "refreshApiRetryPolicy": policy})
c.renew_token()
assert len(sleeps) == 2 and 0.9 <= sleeps[0] <= 1.1 and 1.8 <= sleeps[1] <= 2.2 and c.auth_token == "NEW"
print("AUTH_RETRY_REQUIRED backoff per refreshApiRetryPolicy OK", sleeps)

c, _ = make([R(400, {"code": 10201, "message": "AUTH_INVALID_REQUEST"})])
try:
    c.renew_token()
    raise AssertionError("expected APIError")
except CC.APIError as e:
    assert e.code == 10201
print("AUTH_INVALID_REQUEST raised (login required) OK")

c, log = make([ok(fresh), ok({"x": 1})], {"accessToken": "OLD", "refreshToken": "RT1",
                                          "tokenIssueTimeEpochSec": str(int(time.time()) - 100),
                                          "durationUntilRefreshInSec": "50"})
c._call("getServerTime", [])
assert [p for p, _, _ in log] == ["auth/tokenRefresh", "talk/thrift/Talk/TalkService/getServerTime"]
assert [t for _, t, _ in log] == ["OLD", "NEW"]
print("proactive refresh at tokenIssueTime + durationUntilRefresh OK")
print("ALL TOKEN TESTS PASSED")
