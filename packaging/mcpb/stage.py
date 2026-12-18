#!/usr/bin/env python3
"""Assemble a clean staging directory for `mcpb validate` and `mcpb pack`.

Copies only the explicit allowlist (manifest.json, launcher script, and
PyInstaller --onedir outputs) so no secrets, tokens, .env, or ~/.line-client
files can ever enter the .mcpb archive.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    p = argparse.ArgumentParser(description="Stage a clean .mcpb bundle directory")
    p.add_argument("--out", required=True, help="Output staging directory (will be recreated)")
    p.add_argument("--version", default="", help="Override manifest.json version (strips leading 'v')")
    p.add_argument("--darwin-arm64", default="", help="Path to macOS arm64 PyInstaller dist/line-mcp dir")
    p.add_argument("--darwin-x86_64", default="", help="Path to macOS x86_64 PyInstaller dist/line-mcp dir")
    p.add_argument("--win32-x64", default="", help="Path to Windows x64 PyInstaller dist/line-mcp dir")
    args = p.parse_args()

    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    server_dir = out / "server"
    server_dir.mkdir(parents=True)

    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    if args.version:
        manifest["version"] = args.version.lstrip("v")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    shutil.copy2(HERE / ".mcpbignore", out / ".mcpbignore")

    launcher_dst = server_dir / "line-mcp-darwin"
    shutil.copy2(HERE / "line-mcp-darwin", launcher_dst)
    os.chmod(launcher_dst, launcher_dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    copied = 0
    for arch, src in (("arm64", args.darwin_arm64), ("x86_64", args.darwin_x86_64)):
        if not src:
            continue
        src_path = Path(src).resolve()
        if not (src_path / "line-mcp").is_file():
            raise SystemExit(f"expected executable at {src_path / 'line-mcp'}")
        dst_path = server_dir / f"darwin-{arch}"
        shutil.copytree(src_path, dst_path, symlinks=True)
        exe = dst_path / "line-mcp"
        os.chmod(exe, exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        copied += 1

    if args.win32_x64:
        src_path = Path(args.win32_x64).resolve()
        if not (src_path / "line-mcp.exe").is_file():
            raise SystemExit(f"expected executable at {src_path / 'line-mcp.exe'}")
        dst_path = server_dir / "win32-x64"
        shutil.copytree(src_path, dst_path, symlinks=True)
        copied += 1

    if copied == 0:
        raise SystemExit("at least one platform build dir (--darwin-arm64, --darwin-x86_64, --win32-x64) is required")

    print(f"Staged .mcpb directory at {out} (version={manifest['version']}, platforms={copied})")


if __name__ == "__main__":
    main()
