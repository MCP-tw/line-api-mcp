"""Prints the events of line_subscribe, one JSON line each, for Claude Code's Monitor tool.

Used both by scripts/line_watch.py and by the bundled binary (`line-mcp --watch <pid>`).
Only reads local files written by the MCP server (src/mcp/watch.py); never talks to LINE.
"""
from __future__ import annotations

import os
import sys
import time

from ..common.filelock import lock_exclusive, unlock
from . import watch as W


def main(pid: int, tick: float = 0.5) -> int:
    if not W.load_state(pid):
        print("LINE watch: no subscriptions for this Claude Code session")
        return 1
    pos_file = W.state_dir() / f"{pid}.pos"
    pos = os.fdopen(os.open(pos_file, os.O_CREAT | os.O_RDWR, 0o600), "r+", encoding="utf-8")
    locked = False
    try:
        try:
            lock_exclusive(pos, blocking=False)
            locked = True
        except OSError:
            print("LINE watch: already running, this one is not needed")
            return 0
        at = int(pos.read() or 0)
        while True:
            state = W.load_state(pid)            # before reading: the last events are still printed
            try:
                with open(W.events_file(pid), "rb") as f:
                    f.seek(at)
                    data = f.read()
            except OSError:
                data = b""
            data = data[:data.rfind(b"\n") + 1]
            if data:
                # Print before recording offset (at-least-once): if killed in between
                # (e.g. 30-min Monitor expiry), the next run may repeat once instead of losing an event.
                sys.stdout.write(data.decode("utf-8", "replace"))
                sys.stdout.flush()
                at += len(data)
                pos.seek(0)
                pos.write(str(at))
                pos.truncate()
                pos.flush()
            if not state:
                print("LINE watch: ended, no subscriptions left")
                return 0
            if state.get("channel"):
                print("LINE watch: ended, events now arrive through the channel")
                return 0
            if sys.platform == "win32":
                if not W.process_start(pid):
                    return 0
            else:
                try:
                    os.kill(pid, 0)
                except OSError:
                    return 0
            time.sleep(tick)
    finally:
        if locked:
            unlock(pos)
        pos.close()
        if locked and not W.load_state(pid):
            try:
                pos_file.unlink(missing_ok=True)
            except OSError:
                pass
