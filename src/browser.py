"""
Browser-identical request headers for the LINE Chrome extension 3.7.2.

Captured from a real Chrome request (Chrome 157 on macOS) made by the extension to
line-chrome-gw.line-apps.com; names, values and order follow that capture:

    accept, accept-language, cache-control, content-type, cookie (lct), origin, pragma,
    priority, sec-ch-ua, sec-ch-ua-mobile, sec-ch-ua-platform, sec-fetch-dest,
    sec-fetch-mode, sec-fetch-site, sec-fetch-storage-access, user-agent, x-hmac, x-lal,
    x-line-access, x-line-chrome-version

The `lct` cookie carries the same access token as X-Line-Access (it is how the
extension's EventSource authenticates). Settings:

    LINE_LOCALE           zh_TW   → x-lal "zh_TW", accept-language "zh-TW"
    LINE_BROWSER_VERSION  157     → Chrome major version in user-agent / sec-ch-ua
    LINE_BROWSER_PLATFORM macOS   → sec-ch-ua-platform (macOS / Windows)
"""

from __future__ import annotations

import os

EXTENSION_ORIGIN = "chrome-extension://ophjlpahpchlmihnnnihgmmeilfjmjjc"
GATEWAY_DOMAIN = "line-chrome-gw.line-apps.com"

LOCALE = os.environ.get("LINE_LOCALE", "zh_TW")
BROWSER_VERSION = os.environ.get("LINE_BROWSER_VERSION", "157")
PLATFORM = os.environ.get("LINE_BROWSER_PLATFORM", "macOS")

_UA_OS = {
    "macOS": "Macintosh; Intel Mac OS X 10_15_7",
    "Windows": "Windows NT 10.0; Win64; x64",
}


def accept_language() -> str:
    return LOCALE.replace("_", "-")          # zh_TW → zh-TW (what the extension sends)


def user_agent() -> str:
    os_part = _UA_OS.get(PLATFORM, _UA_OS["macOS"])
    return (f"Mozilla/5.0 ({os_part}) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{BROWSER_VERSION}.0.0.0 Safari/537.36")


def sec_ch_ua() -> str:
    return (f'"Not-A.Brand";v="99", "Google Chrome";v="{BROWSER_VERSION}", '
            f'"Chromium";v="{BROWSER_VERSION}"')


def _client_hints() -> list[tuple[str, str]]:
    return [
        ("sec-ch-ua", sec_ch_ua()),
        ("sec-ch-ua-mobile", "?0"),
        ("sec-ch-ua-platform", f'"{PLATFORM}"'),
    ]


def _fetch_metadata() -> list[tuple[str, str]]:
    return [
        ("sec-fetch-dest", "empty"),
        ("sec-fetch-mode", "cors"),
        ("sec-fetch-site", "none"),
        ("sec-fetch-storage-access", "active"),
    ]


def xhr_headers(json_body: bool = True) -> dict:
    """Headers of the extension's axios calls (gateway + OBS), in Chrome's order.
    Callers add x-hmac / x-line-access / x-line-chrome-version (gateway) as needed."""
    h: list[tuple[str, str]] = [
        ("accept", "application/json, text/plain, */*"),
        ("accept-language", accept_language()),
        ("cache-control", "no-cache"),
    ]
    if json_body:
        h.append(("content-type", "application/json"))
    h += [("origin", EXTENSION_ORIGIN), ("pragma", "no-cache"), ("priority", "u=1, i")]
    h += _client_hints() + _fetch_metadata()
    h.append(("user-agent", user_agent()))
    return dict(h)


def gateway_headers(access_token: str | None, chrome_version: str) -> dict:
    """xhr_headers + the extension's own headers (x-hmac is inserted by the caller)."""
    h = xhr_headers()
    h["x-lal"] = LOCALE
    if access_token:
        h["x-line-access"] = access_token
    h["x-line-chrome-version"] = chrome_version
    return h


def event_source_headers() -> dict:
    """What Chrome's EventSource sends for /api/operation/receive (auth = lct cookie only)."""
    h = [
        ("accept", "text/event-stream"),
        ("accept-language", accept_language()),
        ("cache-control", "no-cache"),
        ("origin", EXTENSION_ORIGIN),
        ("pragma", "no-cache"),
    ]
    h += _client_hints() + _fetch_metadata()
    h.append(("user-agent", user_agent()))
    return dict(h)


def accept_encoding() -> str:
    """Chrome sends "gzip, deflate, br, zstd"; only advertise what this Python can decode."""
    try:
        from urllib3.util.request import ACCEPT_ENCODING
        supported = [e.strip() for e in ACCEPT_ENCODING.split(",")]
    except Exception:
        supported = ["gzip", "deflate"]
    return ", ".join(e for e in ("gzip", "deflate", "br", "zstd") if e in supported)


def prepare_session(session) -> None:
    """Replace requests' default headers (python-requests UA etc.) with browser-like ones."""
    session.headers.clear()
    session.headers["accept-encoding"] = accept_encoding()


def set_access_cookie(jar, access_token: str | None) -> None:
    """The extension's browser holds the access token as cookie `lct` on the gateway."""
    if access_token:
        jar.set("lct", access_token, domain=GATEWAY_DOMAIN, path="/", secure=True,
                rest={"HttpOnly": None})
