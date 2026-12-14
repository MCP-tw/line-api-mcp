"""Gateway / SSE headers must match a real Chrome 157 capture of the LINE extension 3.7.2.

Reference: a getContactsV2 request copied from Chrome DevTools (token / HMAC values removed).
DevTools' "Copy as cURL" sorts headers and omits accept-encoding, so order is not compared
and accept-encoding is checked against Chrome's real value separately. No network.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
import requests  # noqa: E402
import src.chrome.client as CC  # noqa: E402

CHROME = {
    "accept": "application/json, text/plain, */*", "accept-language": "zh-TW", "cache-control": "no-cache",
    "content-type": "application/json", "cookie": "lct=<TOKEN>",
    "origin": "chrome-extension://ophjlpahpchlmihnnnihgmmeilfjmjjc", "pragma": "no-cache", "priority": "u=1, i",
    "sec-ch-ua": '"Not-A.Brand";v="99", "Google Chrome";v="157", "Chromium";v="157"', "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"', "sec-fetch-dest": "empty", "sec-fetch-mode": "cors", "sec-fetch-site": "none",
    "sec-fetch-storage-access": "active",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/157.0.0.0 Safari/537.36",
    "x-hmac": "<HMAC>", "x-lal": "zh_TW", "x-line-access": "<TOKEN>", "x-line-chrome-version": "3.7.2",
}


def captured(make_request):
    out = {}

    def send(req, **kw):
        out.update({k.lower(): v for k, v in req.headers.items()})
        raise SystemExit
    s = requests.Session()
    CC.browser.prepare_session(s)
    CC.browser.set_access_cookie(s.cookies, "TOKEN123")
    s.send = send
    try:
        make_request(s)
    except SystemExit:
        pass
    return {k: v.replace("TOKEN123", "<TOKEN>").replace("HMAC==", "<HMAC>") for k, v in out.items()}


c = CC.LineChromeClient.__new__(CC.LineChromeClient)
c.auth_token = "TOKEN123"
ours = captured(lambda s: s.post(CC.BASE_URL + "/api/talk/thrift/Talk/TalkService/getContactsV2",
                                 data="[]", headers=c._gateway_request_headers("HMAC==")))
missing = [k for k in CHROME if k not in ours]
diffs = {k: (CHROME[k], ours[k]) for k in CHROME if k in ours and CHROME[k] != ours[k]}
extra = {k: ours[k] for k in ours if k not in CHROME and k not in ("content-length", "accept-encoding")}
assert not missing and not diffs and not extra, (missing, diffs, extra)
assert ours["accept-encoding"] == "gzip, deflate, br, zstd", ours["accept-encoding"]  # Chrome's real value
order = [k for k in c._gateway_request_headers("H")]
assert order.index("x-hmac") == order.index("user-agent") + 1 and order[-3:] == ["x-lal", "x-line-access",
                                                                                  "x-line-chrome-version"]
print("gateway headers identical to the Chrome capture (incl. lct cookie, accept-encoding) OK")

sse = captured(lambda s: s.get(CC.BASE_URL + "/api/operation/receive", headers=CC.browser.event_source_headers()))
assert "x-line-access" not in sse and "x-hmac" not in sse and sse["cookie"] == "lct=<TOKEN>"
assert sse["accept"] == "text/event-stream" and sse["user-agent"] == CHROME["user-agent"]
print("SSE: EventSource-style headers, auth by lct cookie only OK")
print("ALL HEADER TESTS PASSED")
