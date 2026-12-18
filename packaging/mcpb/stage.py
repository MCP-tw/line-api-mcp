#!/usr/bin/env python3
"""Assemble a clean per-platform staging directory for `mcpb validate` and `mcpb pack`.

Copies only the explicit allowlist (manifest.json and the target platform's
PyInstaller --onedir output, including bundled bin/ffmpeg + bin/ffprobe) so no
secrets, tokens, .env, or ~/.line-client files can ever enter the .mcpb archive.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
from pathlib import Path

HERE = Path(__file__).resolve().parent

TARGETS = {
    "macos-arm64": ("darwin", "darwin-arm64", "line-mcp"),
    "macos-x86_64": ("darwin", "darwin-x86_64", "line-mcp"),
    "windows-x64": ("win32", "win32-x64", "line-mcp.exe"),
}


def _chmod_x(path: Path) -> None:
    os.chmod(path, path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def main() -> None:
    p = argparse.ArgumentParser(description="Stage a clean per-platform .mcpb bundle directory")
    p.add_argument("--target", required=True, choices=sorted(TARGETS), help="Target platform")
    p.add_argument("--src", required=True, help="Path to PyInstaller dist/line-mcp directory")
    p.add_argument("--out", required=True, help="Output staging directory (will be recreated)")
    p.add_argument("--version", default="", help="Override manifest.json version (strips leading 'v')")
    args = p.parse_args()

    plat, subdir, exe_name = TARGETS[args.target]
    src_path = Path(args.src).resolve()
    if not (src_path / exe_name).is_file():
        raise SystemExit(f"expected executable at {src_path / exe_name}")

    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    server_dir = out / "server"
    server_dir.mkdir(parents=True)

    dst_path = server_dir / subdir
    shutil.copytree(src_path, dst_path, symlinks=True)

    if plat == "darwin":
        _chmod_x(dst_path / exe_name)
        for tool in ("ffmpeg", "ffprobe"):
            tp = dst_path / "bin" / tool
            if tp.is_file():
                _chmod_x(tp)

    entry = f"server/{subdir}/{exe_name}"
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    if args.version:
        manifest["version"] = args.version.lstrip("v")
    manifest["server"]["entry_point"] = entry
    manifest["server"]["mcp_config"]["command"] = f"${{__dirname}}/{entry}"
    manifest["server"]["mcp_config"]["args"] = []
    manifest["server"]["mcp_config"]["platform_overrides"] = {
        plat: {"command": f"${{__dirname}}/{entry}", "args": []}
    }
    manifest["compatibility"]["platforms"] = [plat]

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(HERE / ".mcpbignore", out / ".mcpbignore")
    shutil.copy2(HERE / "THIRD_PARTY_NOTICES.txt", out / "THIRD_PARTY_NOTICES.txt")

    print(f"Staged {args.target} .mcpb directory at {out} (version={manifest['version']}, entry={entry})")


if __name__ == "__main__":
    main()
