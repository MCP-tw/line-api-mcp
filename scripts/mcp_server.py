#!/usr/bin/env python3
"""Entry point for the LINE MCP server (stdio); works from any working directory.

Also supports `--watch <pid>` so a PyInstaller-bundled binary can run the
Claude Code Monitor helper without needing a separate scripts/line_watch.py.
"""
import os
import sys
from pathlib import Path

for _k, _v in list(os.environ.items()):
    if _k.startswith("LINE_") and "${user_config." in _v:
        os.environ.pop(_k, None)

# Treat empty LINE_PLATFORM as unset (default to android in bundled mode).
if not os.environ.get("LINE_PLATFORM", "").strip():
    if getattr(sys, "frozen", False):
        os.environ["LINE_PLATFORM"] = "android"
    else:
        os.environ.pop("LINE_PLATFORM", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    # mcp.server.stdio wraps stdout in _UnownedTextWrapper without newline="\n",
    # which would emit CRLF on Windows. Force LF to keep JSON-RPC framing clean.
    try:
        import mcp.server.stdio as _mcp_stdio
        _orig_init = _mcp_stdio._UnownedTextWrapper.__init__

        def _lf_init(self, *args, **kwargs):
            kwargs.setdefault("newline", "\n")
            _orig_init(self, *args, **kwargs)

        _mcp_stdio._UnownedTextWrapper.__init__ = _lf_init
    except Exception:
        pass


def _run() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "--watch":
        from src.mcp.watch_cli import main as watch_main
        sys.exit(watch_main(int(sys.argv[2])))
    from src.mcp.server import main
    main()


if __name__ == "__main__":
    _run()
