#!/usr/bin/env python3
"""Entry point for the LINE MCP server (stdio); works from any working directory."""
import os
import sys
from pathlib import Path

for _k, _v in list(os.environ.items()):
    if _k.startswith("LINE_") and "${user_config." in _v:
        os.environ.pop(_k, None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
