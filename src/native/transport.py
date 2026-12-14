"""
Thrift Compact over HTTPS to legy, as the native apps (LINE for Mac, LINE for Android) talk to LINE.

Every call is a POST of a TCompact message (application/x-thrift) to a service path; the
reply is a TCompact result struct: field 0 = success value, field 1.. = declared exception.
Reuses the Compact codec in src/common/thrift/protocol.py (not part of the Chrome client).
HTTP/2 like the app (its bundled server config lists legy with "protocol": "http2").

Only the device's own headers are sent: httpx's default Accept ("*/*") and Connection are removed
(neither app sends Accept on legy; Connection is forbidden on HTTP/2).

Responses:
  X-Line-Next-Access  (devices with honor_next_access: Mac) the server rotated the access token:
                      the new one is used from then on and handed to `on_next_access` (LINE for
                      Mac 0x10146d6dc, 0x1014ba130). LINE for Android never reads this header (no
                      dex has the string), so on Android it is ignored.
  x-line-access-refresh-required
                      (Android only) any value: `on_refresh_required(sent token)` is called so the
                      owner can schedule a token refresh (bb0.h$b.intercept → e0.l(token)).
  503 + retry-after   (Android) the path is refused locally for that many seconds, no request
                      is sent and nothing is retried (bb0.h$b.intercept / bb0.d).
  retry-after         (Mac, devices with retry_after_stops_all) any response with a retry-after
                      header stops every later request of this transport, all paths, with no
                      automatic resume (see device.py); later calls raise locally, unsent.
  x-lc                (Android only) on a 200, its value replaces the status code (bb0.h$b).
"""

from __future__ import annotations

import time
from typing import Callable

import httpx

from ..common.thrift.protocol import TCompactProtocol, ThriftException
from .device import MAC, Device


class NativeError(Exception):
    """A declared Thrift exception (e.g. SecondaryQrCodeException) or a transport failure.

    `declared` is True only for a service's own declared exception (result field >= 1), which LINE
    for Mac's result readers record as `_exType` 5 with `_exCode` = the exception's code
    (catch blocks e.g. 0x102aae5a8); TApplicationException is `_exType` 1, HTTP errors carry
    `status`."""

    def __init__(self, method: str, code=None, message: str = "", status: int | None = None,
                 declared: bool = False):
        self.method, self.code, self.message, self.status = method, code, message, status
        self.declared = declared
        super().__init__(f"{method}: code={code} {message}".strip() + (f" (HTTP {status})" if status else ""))


def _s(v):
    return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else v


class NativeTransport:
    def __init__(self, host: str | None = None, client: httpx.Client | None = None,
                 device: Device | None = None):
        self.device = device or MAC
        self.host = (host or self.device.host).rstrip("/")
        if client is None:
            client = httpx.Client(http2=True, headers=self.base_headers(self.device))
            for name in ("accept", "connection"):      # httpx defaults the apps do not send
                if name not in self.base_headers(self.device):
                    client.headers.pop(name, None)
        self.client = client
        # X-Line-Next-Access: the newest token, old → new for every token the server rotated (a
        # caller still passing an old one gets the new one in x-line-access; other values such as
        # the QR auth session id are left alone), and the callback that lets the owner store it.
        self.access_token: str | None = None
        self._rotated: dict[str, str] = {}
        self.on_next_access: Callable[[str], None] | None = None
        # x-line-access-refresh-required (devices with honor_refresh_required): called with the
        # x-line-access the request carried.
        self.on_refresh_required: Callable[[str | None], None] | None = None
        self._blocked_until: dict[str, float] = {}     # path → monotonic time (503 retry-after)
        # retry_after_stops_all: (method, status, retry-after value) of the response that stopped
        # this transport; None while requests may be sent.
        self.stopped_by_retry_after: tuple | None = None

    @staticmethod
    def base_headers(device: Device | None = None) -> dict:
        """Identity headers of `device` (default: LINE for Mac), see device.py."""
        return (device or MAC).headers()

    def call(self, path: str, method: str, params: list | None = None, *, headers: dict | None = None,
             timeout: float = 30) -> object:
        """Invoke `method`; returns the success value (field 0) or raises NativeError."""
        body = TCompactProtocol.write_request(method, params or [], self.device.thrift_seqid)
        content = self._post(path, method, body, headers, timeout)
        if not content:
            return None
        try:
            result = TCompactProtocol.read_response(content)
        except ThriftException as e:                 # TApplicationException
            raise NativeError(method, e.code, e.message) from None
        return unwrap_result(method, result)

    def call_raw(self, path: str, body: bytes, *, method: str = "raw", headers: dict | None = None,
                 timeout: float = 30) -> bytes:
        """POST an already encoded body (no TMessage around it, e.g. LINE for Android's compact
        message protocol on /CA5, /ECA5) with the same headers and response handling as call();
        returns the raw response body."""
        return self._post(path, method, body, headers, timeout) or b""

    def _post(self, path: str, method: str, body: bytes, headers: dict | None, timeout: float) -> bytes:
        stop_all = getattr(self.device, "retry_after_stops_all", False)
        if stop_all and self.stopped_by_retry_after is not None:
            m0, st0, ra0 = self.stopped_by_retry_after
            err = NativeError(method, message=(
                f"not sent: an earlier response ({m0}, HTTP {st0}) carried retry-after: {ra0}; every "
                "LINE request of this client is stopped until the client / process is restarted "
                "(the app's wait time is not confirmed, so there is no automatic resume)"), status=503)
            err.local = True
            raise err
        if self.device.honor_retry_after:
            until = self._blocked_until.get(path)
            if until is not None:
                if time.monotonic() < until:
                    err = NativeError(method, message=f"{path} refused until retry-after ends", status=503)
                    err.local = True                     # not sent (Android: bb0.e, an IOException)
                    raise err
                self._blocked_until.pop(path, None)
        headers = dict(headers or {})
        sent_token = None
        for k in list(headers):
            if k.lower() == "x-line-access":
                sent_token = headers.pop(k)
                seen = set()
                while sent_token in self._rotated and sent_token not in seen:
                    seen.add(sent_token)
                    sent_token = self._rotated[sent_token]
                headers["x-line-access"] = sent_token
        r = self.client.post(self.host + path, content=body, headers=headers, timeout=timeout)
        rh = getattr(r, "headers", None) or {}
        status = r.status_code
        if stop_all:
            ra = _header(rh, "retry-after")
            if ra is not None and str(ra).strip():
                self.stopped_by_retry_after = (method, status, str(ra).strip())
                if status != 200:
                    raise NativeError(method, message=f"retry-after: {str(ra).strip()}; every later LINE "
                                      "request of this client is stopped", status=status)
        if status == 503 and self.device.honor_retry_after:
            secs = _int(_header(rh, "retry-after"))
            if secs and secs > 0:                    # bb0.h$b throws right here (nothing else read)
                self._blocked_until[path] = time.monotonic() + secs
                raise NativeError(method, message=f"{path} refused for {secs} s (retry-after)", status=503)
        # x-lcr (bb0.h$b): conn-info revision, for a device that sets on_lcr (none does now)
        on_lcr = getattr(self, "on_lcr", None)
        if on_lcr is not None:
            lcr = _int(_header(rh, "x-lcr"))
            if lcr is not None:
                on_lcr(lcr)
        if (getattr(self.device, "honor_refresh_required", False) and self.on_refresh_required
                and _header(rh, "x-line-access-refresh-required") is not None):
            self.on_refresh_required(sent_token)
        if status == 200 and self.device.honor_x_lc:
            lc = _int(_header(rh, "x-lc"))
            if lc is not None:
                status = lc
        nxt = _header(rh, "x-line-next-access") if getattr(self.device, "honor_next_access", True) else None
        if nxt:
            if sent_token and sent_token != nxt:
                self._rotated[sent_token] = nxt
            self.access_token = nxt
            if self.on_next_access:
                self.on_next_access(nxt)
        if status != 200:
            raise NativeError(method, message=r.text[:200] if r.content else "", status=status)
        return r.content

    def close(self) -> None:
        self.client.close()


def _header(headers, name: str) -> str | None:
    """Case-insensitive header lookup (httpx.Headers or a plain dict)."""
    for k, v in headers.items():
        if k.lower() == name:
            return v
    return None


def _int(v) -> int | None:
    try:
        return int(str(v).strip(), 10) if v is not None else None
    except ValueError:
        return None


def unwrap_result(method: str, result: dict):
    if 0 in result:
        return result[0]
    for fid, exc in result.items():                  # declared exception (field >= 1)
        if isinstance(exc, dict):
            err = NativeError(method, exc.get(1), _s(exc.get(2)) or "", declared=True)
            err.result_field, err.raw = fid, exc     # which declared exception, all its fields
            raise err
        raise NativeError(method, fid, str(exc), declared=True)
    return None                                      # void method
