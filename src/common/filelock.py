"""Cross-platform advisory file locking (fcntl on POSIX, msvcrt on Windows)."""
from __future__ import annotations

import sys


def lock_exclusive(fileobj, blocking: bool = True) -> None:
    """Acquire an exclusive lock on an open file object; raises OSError if non-blocking and busy."""
    if sys.platform == "win32":
        import msvcrt
        fileobj.seek(0)
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        msvcrt.locking(fileobj.fileno(), mode, 1)
    else:
        import fcntl
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(fileobj.fileno(), flags)


def unlock(fileobj) -> None:
    """Release an advisory lock held on an open file object (best-effort)."""
    if sys.platform == "win32":
        import msvcrt
        try:
            fileobj.seek(0)
            msvcrt.locking(fileobj.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fileobj.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
