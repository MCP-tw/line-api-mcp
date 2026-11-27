"""
Thrift Compact over HTTPS to legy, as the native Mac app talks to LINE.

Every call is a POST of a TCompact message (application/x-thrift) to a service path; the
reply is a TCompact result struct: field 0 = success value, field 1.. = declared exception.
Reuses the Compact codec in src/thrift/protocol.py (not part of the Chrome client).
HTTP/2 like the app (its bundled server config lists legy with "protocol": "http2").
"""

from __future__ import annotations

import httpx

from ..thrift.protocol import TCompactProtocol, ThriftException
from . import config


class NativeError(Exception):
    """A declared Thrift exception (e.g. SecondaryQrCodeException) or a transport failure."""

    def __init__(self, method: str, code=None, message: str = "", status: int | None = None):
        self.method, self.code, self.message, self.status = method, code, message, status
        super().__init__(f"{method}: code={code} {message}".strip() + (f" (HTTP {status})" if status else ""))


def _s(v):
    return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else v


class NativeTransport:
    def __init__(self, host: str | None = None, client: httpx.Client | None = None):
        self.host = (host or config.HOST).rstrip("/")
        self.client = client or httpx.Client(http2=True, headers=self.base_headers())

    @staticmethod
    def base_headers() -> dict:
        # Header names that exist in the app binary: X-Line-Application, User-Agent, X-Line-Access,
        # Accept-Language, X-Line-Mid, X-Line-HTTP. x-lal / x-lpv (Chrome / CHRLINE) do not.
        return {
            "accept": "application/x-thrift",
            "accept-encoding": "gzip, deflate",
            "content-type": "application/x-thrift",
            "user-agent": config.user_agent(),
            "x-line-application": config.app_name(),
            "accept-language": config.LOCALE.replace("_", "-"),
        }

    def call(self, path: str, method: str, params: list | None = None, *, headers: dict | None = None,
             timeout: float = 30) -> object:
        """Invoke `method`; returns the success value (field 0) or raises NativeError."""
        body = TCompactProtocol.write_request(method, params or [])
        r = self.client.post(self.host + path, content=body, headers=headers or {}, timeout=timeout)
        if r.status_code != 200:
            raise NativeError(method, message=r.text[:200] if r.content else "", status=r.status_code)
        if not r.content:
            return None
        try:
            result = TCompactProtocol.read_response(r.content)
        except ThriftException as e:                 # TApplicationException
            raise NativeError(method, e.code, e.message) from None
        return unwrap_result(method, result)

    def close(self) -> None:
        self.client.close()


def unwrap_result(method: str, result: dict):
    if 0 in result:
        return result[0]
    for fid, exc in result.items():                  # declared exception (field >= 1)
        if isinstance(exc, dict):
            raise NativeError(method, exc.get(1), _s(exc.get(2)) or "")
        raise NativeError(method, fid, str(exc))
    return None                                      # void method
