"""
NativeTransport with LINE for Android's HTTP timeouts (jp.naver.line.android 26.19.0).

The app sets no per-call timeout on legy: db0.d.F() returns -1 (no bb0.h.d tag, db0/d.java:296,
312) and the legacy TalkService flush (vk8.c) adds none either, so every request uses the shared
OkHttp client of bb0.h (bb0/h.java:221-228): read timeout 20 s (`aVar.b(20000, MILLISECONDS)` sets
readTimeout, mr8/c0.java:145-147), connect / write the OkHttp defaults 10 s (mr8/c0.java:133-135),
no call timeout. (ua0.a's per-path values, e.g. NORMAL /S4 120000, are only read for USER_INPUT,
df8/c.java:78; they do not apply to these calls.) A satellite connection would get 60 s
(bb0/h.java:78-84); not modelled.

The QR / PIN long polls (fg5.o) set F() = 0, i.e. no read timeout, and are bounded by the
coroutine timeout instead (fg5/o.java:19-75): the caller's timeout is used as the read timeout
for /acct/lp/lgn/sq/v1.
"""

from __future__ import annotations

import httpx

from ..native.transport import NativeTransport

CONNECT_S = 10.0          # OkHttp default connectTimeout (mr8.c0.a.z = 10000)
READ_S = 20.0             # bb0.h.a(): readTimeout 20000 ms
WRITE_S = 10.0            # OkHttp default writeTimeout (mr8.c0.a.B = 10000)

LEGY_TIMEOUT = httpx.Timeout(CONNECT_S, read=READ_S, write=WRITE_S, pool=CONNECT_S)


class AndroidTransport(NativeTransport):
    """legy calls over one shared HTTP/2 connection per host written like OkHttp 5.5.1 (h2pool.py),
    the same connection the push stream uses, as the app's single OkHttpClient (bb0.h.c) does."""

    def __init__(self, host=None, client=None, device=None):
        if client is None:
            from .h2pool import OkHttpH2Client
            from . import config
            d = device or config.ANDROID_TABLET
            client = OkHttpH2Client(headers={k: v for k, v in d.headers().items()
                                             if k.lower() not in ("accept", "connection")})
        super().__init__(host, client, device)

    def _post(self, path, method, body, headers, timeout):
        if path == self.device.sqr_lp_path and timeout is not None and not isinstance(timeout, httpx.Timeout):
            t = httpx.Timeout(CONNECT_S, read=float(timeout), write=WRITE_S, pool=CONNECT_S)
        else:
            t = LEGY_TIMEOUT
        return super()._post(path, method, body, headers, t)
