#!/usr/bin/env python3
"""Entry point for the LINE MCP server (stdio); works from any working directory."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    main()
