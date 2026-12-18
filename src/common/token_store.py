"""
~/.line-client/tokens.json — the extension's tokenV3IssueResult, persisted (0600).

Fields: auth_token, refresh_token, mid, saved_at, token_v3 (the full tokenV3IssueResult:
accessToken, refreshToken, durationUntilRefreshInSec, tokenIssueTimeEpochSec,
refreshApiRetryPolicy, loginSessionId), cookies (gateway cookies set by the server, e.g. the
`lct` session cookie the extension's browser sends on every gateway request and on SSE).
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

from .filelock import atomic_replace

TOKENS_FILE = Path.home() / ".line-client" / "tokens.json"


def load(path: Path = TOKENS_FILE) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def save(data: dict, path: Path = TOKENS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    atomic_replace(tmp, path)


def save_token_v3(token_v3: dict, mid: str | None = None, path: Path = TOKENS_FILE) -> dict:
    """Merge a (new or refreshed) tokenV3IssueResult into tokens.json and return the record."""
    data = load(path)
    merged = {**(data.get("token_v3") or {}), **(token_v3 or {})}
    data.update({
        "auth_token": merged.get("accessToken") or data.get("auth_token"),
        "refresh_token": merged.get("refreshToken") or data.get("refresh_token"),
        "token_v3": merged,
        "saved_at": int(time.time()),
    })
    if mid:
        data["mid"] = mid
    save(data, path)
    return data


def cookies_to_list(jar) -> list[dict]:
    """requests cookie jar → JSON-safe list (name, value, domain, path, expires, secure)."""
    out = []
    for c in jar:
        out.append({"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                    "expires": c.expires, "secure": bool(c.secure),
                    "httponly": bool(c.has_nonstandard_attr("HttpOnly") or c.has_nonstandard_attr("httponly"))})
    return out


def load_cookies_into(jar, cookies: list[dict] | None) -> None:
    import time as _t
    for c in cookies or []:
        if c.get("expires") and c["expires"] < _t.time():
            continue
        jar.set(c["name"], c["value"], domain=c.get("domain") or "", path=c.get("path") or "/",
                secure=bool(c.get("secure")), expires=c.get("expires"),
                rest={"HttpOnly": None} if c.get("httponly") else {})


def save_cookies(cookies: list[dict], path: Path = TOKENS_FILE) -> None:
    data = load(path)
    data["cookies"] = cookies
    save(data, path)


def is_legacy(rec: dict) -> bool:
    """A tokens.json written before cookies were stored (older versions): no `cookies` key.
    New logins always write it (an empty list if the server set none)."""
    return bool(rec) and "cookies" not in rec
