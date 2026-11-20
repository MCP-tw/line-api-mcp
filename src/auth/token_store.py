"""
~/.line-client/tokens.json — the extension's tokenV3IssueResult, persisted (0600).

Fields: auth_token, refresh_token, mid, saved_at, token_v3 (the full tokenV3IssueResult:
accessToken, refreshToken, durationUntilRefreshInSec, tokenIssueTimeEpochSec,
refreshApiRetryPolicy, loginSessionId).
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

TOKENS_FILE = Path.home() / ".line-client" / "tokens.json"


def load(path: Path = TOKENS_FILE) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {}


def save(data: dict, path: Path = TOKENS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    tmp.replace(path)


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
