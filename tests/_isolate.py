"""Imported first by every tests/test_*offline.py: points HOME at a fresh temp dir before any src
module computes its state paths (Path.home() / ".line-client"), and fails the run (exit 1) when
the real ~/.line-client was created or changed while the file ran."""
import atexit
import os
import sys
import tempfile
from pathlib import Path

if sys.platform == "win32":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

REAL_STATE = Path(os.path.expanduser("~")) / ".line-client"


def snapshot(d: Path = REAL_STATE) -> dict:
    if not d.exists():
        return {}
    return {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in d.iterdir()}


BEFORE = snapshot()
TMP_HOME = tempfile.mkdtemp(prefix="line-test-home-")
os.environ["HOME"] = TMP_HOME
os.environ["USERPROFILE"] = TMP_HOME
_drive, _path = os.path.splitdrive(TMP_HOME)
if _drive:
    os.environ["HOMEDRIVE"] = _drive
    os.environ["HOMEPATH"] = _path
assert Path.home() == Path(TMP_HOME)


# no network from the offline tests: any socket connect to a non-local address fails
import socket as _socket

_real_connect = _socket.socket.connect
_real_create = _socket.create_connection


def _local(addr) -> bool:
    if not isinstance(addr, tuple):
        return True                                  # AF_UNIX / socketpair
    return str(addr[0]) in ("127.0.0.1", "::1", "localhost")


def _guard_connect(self, addr):
    if not _local(addr):
        raise OSError(f"offline tests: network connection to {addr!r} blocked")
    return _real_connect(self, addr)


def _guard_create(addr, *a, **kw):
    if not _local(addr):
        raise OSError(f"offline tests: network connection to {addr!r} blocked")
    return _real_create(addr, *a, **kw)


_socket.socket.connect = _guard_connect
_socket.create_connection = _guard_create


def changes() -> list[str]:
    after = snapshot()
    return sorted(n for n in set(BEFORE) | set(after) if BEFORE.get(n) != after.get(n))


@atexit.register
def _guard():
    bad = changes()
    if bad:
        print(f"STATE GUARD FAILED: {REAL_STATE} changed during {sys.argv[0]}: {bad}", flush=True)
        os._exit(1)
