"""Offline tests for the SSE operation stream (3.7.2 /api/operation/receive). No network."""
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
import requests  # noqa: E402
import src.chrome.client as CC  # noqa: E402
from src.common.token_store import cookies_to_list, load_cookies_into  # noqa: E402

CC.time.sleep = lambda x: None


class Stream:
    def __init__(self, lines, status=200, body=None, set_cookie=None):
        self.lines, self.status_code, self._body = lines, status, body
        self.cookies = requests.cookies.RequestsCookieJar()
        if set_cookie:
            self.cookies.set(*set_cookie, domain="line-chrome-gw.line-apps.com")
        self.closed = False

    def iter_lines(self, decode_unicode=True):
        for line in self.lines:
            if isinstance(line, Exception):
                raise line
            yield line

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(self.status_code)

    def json(self):
        return self._body

    def close(self):
        self.closed = True


def op(rev, type_, **kw):
    return "data: " + json.dumps({"revision": str(rev), "createdTime": "1", "type": type_, "reqSeq": "0", **kw})


def make(streams, cookie=None):
    c = CC.LineChromeClient.__new__(CC.LineChromeClient)
    c.auth_token, c.revision, c.mid, c.e2ee = "TOKEN", 100, "Ume", None
    c.token_v3, c.on_token_refresh, c._refresh_lock = {"refreshToken": "RT"}, None, threading.Lock()
    c._session = requests.Session()
    if cookie:
        load_cookies_into(c._session.cookies, [{"name": "lct", "value": cookie, "domain": "line-chrome-gw.line-apps.com", "path": "/"}])
    c.on_cookies_update, c._token_generation, c._sse_resp = None, 0, None
    c._partial_syncs, c._extra_rev, c._contact_cache, c._chat_cache = {}, {}, {"Ux": {}}, {"Cx": {}}
    c._headers_ = None
    calls = []

    def get(url, params=None, headers=None, stream=None, timeout=None):
        calls.append({"params": dict(params), "headers": dict(headers),
                      "cookie": c._session.cookies.get("lct")})
        s = streams.pop(0)
        if isinstance(s, Exception):
            raise s
        c._session.cookies.update(s.cookies)   # requests merges Set-Cookie into the session jar
        return s
    c._session.get = get
    return c, calls


def collect(c, n):
    out = []
    for item in c.listen():
        out.append(item)
        if len(out) >= n:
            c.stop()
            break
    return out


# 1) cookie auth (no X-Line-Access header), query, ping skipped, dedup, END_OF_OPERATION, decrypt hook
c, calls = make([Stream([
    "event: ping", "data: 1700000000", "",
    "event: connInfoRevision", "data: 42", "",
    op(101, 26, message={"id": "m1", "from": "Ua", "to": "Ume", "toType": 0, "text": "hi"}), "",
    op(101, 26, message={"id": "dup"}), "",                      # same revision → dropped
    op(102, 0, param1="555\x1fx", param2="777"), "",             # END_OF_OPERATION
    op(103, 55, param1="Cg", param2="Ub", param3="m1"), "",      # NOTIFIED_READ_MESSAGE
])], cookie="LCTVALUE")
c.decrypt_messages = lambda ms: [{**m, "_decrypted": True} for m in ms]
items = collect(c, 2)
assert [i["type"] for i in items] == [26, 55], items
assert items[0]["message"]["_decrypted"] and c.revision == 103
assert c._extra_rev == {"individualRev": "555", "globalRev": "777"}
h, p = calls[0]["headers"], calls[0]["params"]
assert "x-line-access" not in h and calls[0]["cookie"] == "LCTVALUE"
assert h["accept"] == "text/event-stream" and p["version"] == "3.7.2" and p["localRev"] == "100"
assert p["lastPartialFullSyncs"] == "{}"
print("cookie auth, query, ping, dedup, END_OF_OPERATION, decrypt OK")

# 2) no cookie → X-Line-Access fallback; server sets lct → persisted; reconnect event → new connection
saved = []
c, calls = make([Stream(["event: reconnect", "data:", ""], set_cookie=("lct", "NEW")),
                 Stream([op(201, 25, message={"id": "m2"}), ""])])
c.on_cookies_update = lambda ck: saved.append(ck)
c.decrypt_messages = lambda ms: ms
items = collect(c, 1)
assert calls[0]["headers"].get("x-line-access") == "TOKEN"
assert saved and saved[0][0]["name"] == "lct", saved
assert len(calls) == 2 and items[0]["type"] == 25
print("header fallback, Set-Cookie persisted, reconnect event OK")

# 3) partialFullSync → categories echoed on the next connect, caches cleared; then reset
c, calls = make([Stream(["event: partialFullSync", 'data: {"targetCategories": {"4": "1700"}}', ""]),
                 Stream([op(301, 26, message={"id": "m3"}), ""]),
                 Stream([op(302, 26, message={"id": "m4"}), ""])], cookie="C")
c.decrypt_messages = lambda ms: ms
items = collect(c, 3)
assert items[0] == {"type": "PARTIAL_FULL_SYNC", "categories": {"4": "1700"}}
assert c._contact_cache == {} and c._chat_cache == {"Cx": {}}
assert calls[1]["params"]["lastPartialFullSyncs"] == '{"4":"1700"}'
assert calls[2]["params"]["lastPartialFullSyncs"] == "{}"
print("partialFullSync echo + cache invalidation + reset OK")

# 4) fullSync → revision jumps to nextRevision, everything cleared
c, calls = make([Stream(["event: fullSync", 'data: {"reasons": [1], "nextRevision": "999"}', ""]),
                 Stream([op(1000, 26, message={"id": "m5"}), ""])], cookie="C")
c.decrypt_messages = lambda ms: ms
items = collect(c, 2)
assert items[0]["type"] == "FULL_SYNC" and calls[1]["params"]["localRev"] == "999"
assert c._contact_cache == {} and c._chat_cache == {}
print("fullSync → localRev = nextRevision, caches cleared OK")

# 5) talkException 119 → renew token → reconnect; read timeout (no ping) → reconnect
renewed = []
c, calls = make([Stream(["event: talkException", 'data: {"code": 119, "reason": "refresh"}', ""]),
                 Stream([requests.exceptions.ConnectionError("Read timed out")]),
                 Stream([op(401, 26, message={"id": "m6"}), ""])], cookie="C")
c.decrypt_messages = lambda ms: ms
c.renew_token = lambda: renewed.append(1)
items = collect(c, 1)
assert renewed == [1] and len(calls) == 3 and items[0]["type"] == 26
print("talkException 119 → renew + reconnect; silent stream → reconnect OK")

# 6) 401 → refresh once → retry; still 401 → APIError(10004)
c, calls = make([Stream([], status=401), Stream([op(501, 26, message={"id": "m7"}), ""])], cookie="C")
c.decrypt_messages = lambda ms: ms
c.renew_token = lambda: None
assert collect(c, 1)[0]["type"] == 26
c, calls = make([Stream([], status=401), Stream([], status=401)], cookie="C")
c.renew_token = lambda: None
try:
    collect(c, 1)
    raise AssertionError("expected APIError")
except CC.APIError as e:
    assert e.code == 10004
print("401 → refresh + retry; persistent 401 → REQUEST_NEED_LOGIN OK")

# 6b) stop() closes the stream while it is being read → listen() ends quietly
c, calls = make([Stream([op(601, 26, message={"id": "m8"}), "", AttributeError("'NoneType' object has no attribute 'read'")])], cookie="C")
c.decrypt_messages = lambda ms: ms
got = []
for item in c.listen():
    got.append(item)
    c._running = False          # what stop() does before closing the response
assert len(got) == 1
print("stop() while reading → clean shutdown OK")

# 7) cookie (de)serialisation round trip
jar = requests.cookies.RequestsCookieJar()
jar.set("lct", "v", domain="line-chrome-gw.line-apps.com", path="/", secure=True, rest={"HttpOnly": None})
lst = cookies_to_list(jar)
jar2 = requests.cookies.RequestsCookieJar()
load_cookies_into(jar2, lst)
assert jar2.get("lct") == "v" and lst[0]["secure"] and lst[0]["httponly"]
print("cookie persistence round trip OK")
print("ALL SSE TESTS PASSED")
