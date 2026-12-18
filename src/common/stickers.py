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
# the owned sticker packages per account (getOwnedProductSummaries; owner = the account's mid) and each
# package's sticker ids (productInfo.meta; the same for everyone, keyed by package only)
_DDL_PACKAGE = """CREATE TABLE IF NOT EXISTS package (
    owner TEXT NOT NULL,
    package_id TEXT NOT NULL,
    name TEXT,
    version INTEGER,
    hash TEXT,
    resource_type INTEGER,
    granted_by_default INTEGER,
    valid_until INTEGER,
    availability INTEGER,
    fetched_at INTEGER,
    PRIMARY KEY (owner, package_id))"""
_DDL_PACKAGE_STICKER = """CREATE TABLE IF NOT EXISTS package_sticker (
    package_id TEXT NOT NULL,
    sticker_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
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
        if c.execute("SELECT 1 FROM pragma_table_info('package')").fetchone() and not c.execute(
                "SELECT 1 FROM pragma_table_info('package') WHERE name = 'owner'").fetchone():
            c.execute("DROP TABLE package")                # the first layout had no owner: a cache, refetched
        c.execute(_DDL_PACKAGE)
        c.execute(_DDL_PACKAGE_STICKER)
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

    # ── owned packages ──

    _PKG_COLS = ("package_id", "name", "version", "hash", "resource_type", "granted_by_default",
                 "valid_until", "availability", "fetched_at")

    def save_owned(self, owner: str, packages: list[dict]) -> None:
        """Replace this owner's owned list (rows in the given order, rowid order); other owners' lists
        are untouched. Sticker ids of packages nobody owns any more are dropped."""
        now = int(time.time())
        c = self._connect()
        try:
            with c:
                c.execute("DELETE FROM package WHERE owner = ?", (str(owner),))
                for p in packages:
                    c.execute("INSERT OR REPLACE INTO package VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              (str(owner), str(p["package_id"]), p.get("name"), p.get("version"),
                               p.get("hash") or "", p.get("resource_type"),
                               int(bool(p.get("granted_by_default"))), p.get("valid_until"),
                               p.get("availability"), now))
                c.execute("DELETE FROM package_sticker WHERE package_id NOT IN (SELECT package_id FROM package)")
        finally:
            c.close()

    def owned(self, owner: str) -> list[dict]:
        c = self._connect()
        try:
            rows = c.execute("SELECT %s FROM package WHERE owner = ? ORDER BY rowid"
                             % ", ".join(self._PKG_COLS), (str(owner),)).fetchall()
        finally:
            c.close()
        return [dict(zip(self._PKG_COLS, r)) for r in rows]

    def package(self, owner: str, package_id: str) -> dict | None:
        c = self._connect()
        try:
            r = c.execute("SELECT %s FROM package WHERE owner = ? AND package_id = ?"
                          % ", ".join(self._PKG_COLS), (str(owner), str(package_id))).fetchone()
        finally:
            c.close()
        return dict(zip(self._PKG_COLS, r)) if r else None

    def save_package_stickers(self, package_id: str, sticker_ids: list[str], name: str | None = None) -> None:
        """Cache the package's sticker ids (by package only); name fills the package rows of every
        owner that has none."""
        c = self._connect()
        try:
            with c:
                c.execute("DELETE FROM package_sticker WHERE package_id = ?", (str(package_id),))
                c.executemany("INSERT OR IGNORE INTO package_sticker VALUES (?, ?, ?)",
                              [(str(package_id), str(s), i) for i, s in enumerate(sticker_ids)])
                if name:
                    c.execute("UPDATE package SET name = ? WHERE package_id = ? AND (name IS NULL OR name = '')",
                              (name, str(package_id)))
        finally:
            c.close()

    def package_stickers(self, package_id: str) -> list[str]:
        """The package's sticker ids in the meta's order; empty when its meta was never fetched."""
        c = self._connect()
        try:
            rows = c.execute("SELECT sticker_id FROM package_sticker WHERE package_id = ? ORDER BY ord",
                             (str(package_id),)).fetchall()
        finally:
            c.close()
        return [r[0] for r in rows]


STORE = StickerStore()
