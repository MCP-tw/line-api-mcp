#!/usr/bin/env python3
"""Prints the events of line_subscribe, one JSON line each, for Claude Code's Monitor tool.

    line_watch.py <claude pid>      (the command is in line_subscribe's answer)

Only reads local files written by the MCP server (src/mcp/watch.py); it never talks to LINE. The
position is saved, so events that came while it was not running are printed at the next start.
Ends when there are no subscriptions left, Claude Code has ended, or the channel took over.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.common.filelock import lock_exclusive  # noqa: E402
from src.mcp import watch as W  # noqa: E402


def main(pid: int, tick: float = 0.5) -> int:
    if not W.load_state(pid):
        print("LINE watch: no subscriptions for this Claude Code session")
        return 1
    pos_file = W.state_dir() / f"{pid}.pos"
    pos = os.fdopen(os.open(pos_file, os.O_CREAT | os.O_RDWR, 0o600), "r+")
    try:
        lock_exclusive(pos, blocking=False)
    except OSError:
        print("LINE watch: already running, this one is not needed")
        return 0
    at = int(pos.read() or 0)
    while True:
        state = W.load_state(pid)                # before reading: the last events are still printed
        try:
            with open(W.events_file(pid), "rb") as f:
                f.seek(at)
                data = f.read()
        except OSError:
            data = b""
        data = data[:data.rfind(b"\n") + 1]
        if data:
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


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1])))
