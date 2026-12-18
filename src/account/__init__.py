"""
One entry point for every platform.

    from src.account import open_account, start_login, logout, PLATFORMS

    acct = open_account("chrome")            # or "mac" / "android"; LINE_PLATFORM sets the default
    acct.list_unread()
    acct.send_message(chat_id, "hi")

    session = start_login("mac")             # QR login page (+ terminal QR via session.qr_text())
    session.status()                         # waiting_scan → waiting_pin (pin) → done

Platforms:
    chrome   LINE Chrome extension 3.7.2 (src/chrome)   own login slot
    mac      LINE for Mac 26.5.0 (src/native)            desktop slot, shared with LINE for Mac / Windows
    android  LINE for Android 26.19.0, tablet mode (src/android)  tablet slot (shared with LINE for iPad)
    ipad     planned
"""

from __future__ import annotations

import os

from .account import Account
from .backend import Backend, LineError, NotLoggedIn, Platform

DEFAULT_PLATFORM = os.environ.get("LINE_PLATFORM", "").strip() or "chrome"


class _Planned(Platform):
    def __init__(self, name: str, label: str):
        self.name, self.label = name, label

    def _no(self, *a, **k):
        raise NotImplementedError(f"platform {self.name!r} ({self.label}) is not implemented yet")

    has_saved_login = lambda self: False  # noqa: E731
    open = login_flow = logout = _no


def _chrome() -> Platform:
    from ..chrome.backend import ChromePlatform
    return ChromePlatform()


def _mac() -> Platform:
    from ..native.backend import NativePlatform
    return NativePlatform()


def _android() -> Platform:
    from ..android.backend import AndroidPlatform
    return AndroidPlatform()


PLATFORMS = {
    "chrome": _chrome,
    "mac": _mac,
    "android": _android,
    "ipad": lambda: _Planned("ipad", "LINE for iPad"),
}


def get_platform(name: str | None = None) -> Platform:
    name = (name or os.environ.get("LINE_PLATFORM", "").strip() or DEFAULT_PLATFORM).lower()
    if name not in PLATFORMS:
        raise ValueError(f"unknown platform {name!r}; one of {', '.join(PLATFORMS)}")
    return PLATFORMS[name]()


def open_account(platform: str | None = None, pacer=None) -> Account:
    """The saved session of `platform` as an Account; raises NotLoggedIn."""
    p = get_platform(platform)
    return Account(p.open(), pacer)


def start_login(platform: str | None = None, on_success=None, open_browser: bool = True):
    """Start a QR login for `platform`: a LoginSession serving a local page (its URL is
    session.url); session.qr_text() gives the QR for a terminal."""
    from ..common.login_web import LoginSession
    session = LoginSession(get_platform(platform).login_flow(), on_success=on_success)
    session.start(open_browser=open_browser)
    return session


def logout(platform: str | None = None, account: Account | None = None, forget_certificate: bool = False) -> dict:
    """Log the saved session of `platform` out (server, errors ignored) and delete local tokens / keys."""
    return get_platform(platform).logout(account.b if account else None, forget_certificate)


__all__ = ["Account", "Backend", "LineError", "NotLoggedIn", "Platform", "PLATFORMS", "DEFAULT_PLATFORM",
           "get_platform", "open_account", "start_login", "logout"]
