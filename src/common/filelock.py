"""Cross-platform advisory file locking (fcntl on POSIX, msvcrt on Windows) and atomic replace."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# msvcrt locks are mandatory: a lock on byte 0 makes the file's content unreadable to every other
# process (e.g. the Monitor's .pos offset). Lock one byte far past any content instead.
_WIN_LOCK_OFFSET = 0x7FFFFFFE


def _win_locking(fileobj, mode) -> None:
    import msvcrt
    fd = fileobj.fileno()
    fileobj.flush()
    here = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, here, os.SEEK_SET)        # the buffered object's cached position stays right


def lock_exclusive(fileobj, blocking: bool = True) -> None:
    """Acquire an exclusive lock on an open file object; raises OSError if non-blocking and busy."""
    if sys.platform == "win32":
        import msvcrt
        while True:
            try:
                _win_locking(fileobj, msvcrt.LK_NBLCK)
                return
            except OSError:
                if not blocking:
                    raise
                time.sleep(0.05)
    else:
        import fcntl
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(fileobj.fileno(), flags)


def unlock(fileobj) -> None:
    """Release an advisory lock held on an open file object (best-effort)."""
    if sys.platform == "win32":
        import msvcrt
        try:
            _win_locking(fileobj, msvcrt.LK_UNLCK)
        except OSError:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fileobj.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


def atomic_replace(src: str | os.PathLike, dst: str | os.PathLike, retries: int = 5, delay: float = 0.05) -> None:
    """os.replace(src, dst) with brief retries on Windows when another process has dst open."""
    src_p, dst_p = Path(src), Path(dst)
    for attempt in range(retries):
        try:
            os.replace(src_p, dst_p)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == retries - 1:
                raise
            time.sleep(delay)


def unlink_retry(path: str | os.PathLike, retries: int = 10, delay: float = 0.05) -> bool:
    """Path.unlink(missing_ok=True); on Windows, where a file another process has open cannot be
    deleted, retry briefly and return False instead of raising when it stays open."""
    p = Path(path)
    for attempt in range(retries):
        try:
            p.unlink(missing_ok=True)
            return True
        except PermissionError:
            if sys.platform != "win32":
                raise
            if attempt < retries - 1:
                time.sleep(delay)
    return False
