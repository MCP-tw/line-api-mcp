#!/usr/bin/env python3
"""Prints the events of line_subscribe, one JSON line each, for Claude Code's Monitor tool.

    line_watch.py <claude pid>      (the command is in line_subscribe's answer)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.mcp.watch_cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1])))
