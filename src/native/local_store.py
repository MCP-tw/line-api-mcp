"""
Per-account local state kept next to a platform's tokens file (<platform>_local.json, 0600, one
entry per mid): what the official apps keep in their local databases and read instead of asking
the server again. Sections are plain dicts; bytes are stored as {"$b": base64}.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path

from .client import SeqStore


def local_file(tokens_file: Path) -> Path:
    """android_local.json next to the platform's tokens file."""
    tokens = Path(tokens_file)
    return tokens.with_name(tokens.name.replace("tokens", "local"))


def _enc(v):
    """bytes → {"$b": base64} (recursively), so key material survives JSON."""
    if isinstance(v, (bytes, bytearray)):
        return {"$b": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, dict):
        return {str(k): _enc(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_enc(x) for x in v]
    return v


def _dec(v):
    if isinstance(v, dict):
        if set(v) == {"$b"}:
            return base64.b64decode(v["$b"])
        return {k: _dec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_dec(x) for x in v]
    return v


class LocalStore:
    def __init__(self, path: Path, mid: str):
        self.store = SeqStore(path)
        self.mid = mid

    def _read(self) -> dict:
        return self.store.update(lambda data: dict(data.get(self.mid) or {}))

    def section(self, name: str) -> dict:
        return _dec(self._read().get(name) or {})

    def put(self, name: str, key: str, value) -> None:
        """Set one entry of a section (value None deletes it)."""
        def step(data: dict):
            rec = dict(data.get(self.mid) or {})
            sec = dict(rec.get(name) or {})
            if value is None:
                if sec.pop(key, None) is None:
                    return
            else:
                sec[key] = _enc(value)
            rec[name] = sec
            data[self.mid] = rec
        self.store.update(step)

    def put_many(self, name: str, items: dict) -> None:
        if not items:
            return

        def step(data: dict):
            rec = dict(data.get(self.mid) or {})
            sec = dict(rec.get(name) or {})
            sec.update({str(k): _enc(v) for k, v in items.items()})
            rec[name] = sec
            data[self.mid] = rec
        self.store.update(step)

