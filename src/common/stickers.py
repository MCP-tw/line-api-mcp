"""
What received stickers look like, in words, so the model does not have to look at the same sticker
again: ~/.line-client/stickers.db (sticker → description, and the downloaded image's file).

LINE sends a sticker message as ids only (contentMetadata STKPKGID / STKID / STKVER / STKOPT). The
description is ours: the model writes it once (line_describe_sticker) after looking at the image.
Shared by every platform and account: a sticker is the same for everyone.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

MAX_DESCRIPTION = 200
_DDL = """CREATE TABLE IF NOT EXISTS sticker (
    package_id TEXT NOT NULL,
    sticker_id TEXT NOT NULL,
    description TEXT,
    described_at INTEGER,
    image_file TEXT,
    PRIMARY KEY (package_id, sticker_id))"""


def db_file() -> Path:
    return Path.home() / ".line-client" / "stickers.db"


def image_dir() -> Path:
    return Path.home() / ".line-client" / "stickers"


class StickerStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or db_file())
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], str] = {}
        self._stamp = None

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        c = sqlite3.connect(self.path, timeout=10)
        c.execute(_DDL)
        return c

    def descriptions(self) -> dict[tuple[str, str], str]:
        """All descriptions, re-read when another process changed the file."""
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        with self._lock:
            if stamp != self._stamp:
                c = self._connect()
                try:
                    rows = c.execute("SELECT package_id, sticker_id, description FROM sticker "
                                     "WHERE description IS NOT NULL").fetchall()
                finally:
                    c.close()
                self._cache, self._stamp = {(p, s): d for p, s, d in rows}, stamp
            return self._cache

    def describe(self, package_id: str, sticker_id: str, description: str) -> str:
        text = " ".join(description.split())
        if not text:
            raise ValueError("the description is empty")
        text = text[:MAX_DESCRIPTION]
        c = self._connect()
        try:
            with c:
                c.execute("INSERT INTO sticker (package_id, sticker_id, description, described_at) VALUES (?, ?, ?, ?) "
                          "ON CONFLICT (package_id, sticker_id) DO UPDATE SET description = excluded.description, "
                          "described_at = excluded.described_at",
                          (str(package_id), str(sticker_id), text, int(time.time())))
        finally:
            c.close()
        return text

    def image(self, package_id: str, sticker_id: str) -> Path | None:
        c = self._connect()
        try:
            row = c.execute("SELECT image_file FROM sticker WHERE package_id = ? AND sticker_id = ?",
                            (str(package_id), str(sticker_id))).fetchone()
        finally:
            c.close()
        p = Path(row[0]) if row and row[0] else None
        return p if p and p.exists() else None

    def save_image(self, package_id: str, sticker_id: str, data: bytes, ext: str) -> Path:
        d = image_dir() / str(package_id)
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sticker_id}{ext}"
        f.write_bytes(data)
        os.chmod(f, 0o600)
        c = self._connect()
        try:
            with c:
                c.execute("INSERT INTO sticker (package_id, sticker_id, image_file) VALUES (?, ?, ?) "
                          "ON CONFLICT (package_id, sticker_id) DO UPDATE SET image_file = excluded.image_file",
                          (str(package_id), str(sticker_id), str(f)))
        finally:
            c.close()
        return f


STORE = StickerStore()
