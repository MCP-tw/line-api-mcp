"""
End of service of LINE for Chrome: Tuesday 2027-01-26 (announced by LINE on 2026-11-24).

From then on nothing is sent: no login, no calls, no retries against a gateway that is being shut
down. The announcement as reported names the day, not an hour; the start of that day in Taiwan is used.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import requests

END = datetime(2027, 1, 26, tzinfo=timezone(timedelta(hours=8)))
ALTERNATIVES = "use LINE_PLATFORM=android (tablet slot) or LINE_PLATFORM=mac (desktop slot)"


class ServiceEnded(RuntimeError):
    def __init__(self):
        super().__init__("LINE for Chrome ended its service on 2027-01-26, so this login is refused and nothing "
                         f"was sent to LINE: {ALTERNATIVES}, restart the MCP server and log in again")


def now() -> datetime:
    return datetime.now(timezone.utc)


def check() -> None:
    if now() >= END:
        raise ServiceEnded()


def notice() -> str | None:
    """Shown at login while the service still runs."""
    if now() >= END:
        return None
    return f"LINE for Chrome ends on 2027-01-26; after that this login is refused. Before then, {ALTERNATIVES}."


class Session(requests.Session):
    """Every HTTP request of the Chrome client goes through here (redirects too)."""

    def send(self, request, **kwargs):
        check()
        return super().send(request, **kwargs)
