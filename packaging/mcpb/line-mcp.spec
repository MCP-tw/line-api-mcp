# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the LINE MCP server (--onedir).

Built from the repository root:
    pyinstaller --clean --noconfirm packaging/mcpb/line-mcp.spec
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent.parent

datas = [
    (str(ROOT / "src" / "chrome" / "hmac" / "signer.js"), "src/chrome/hmac"),
]
for asset in ("lstm.wasm", "lstmSandbox.js"):
    p = ROOT / asset
    if p.is_file():
        datas.append((str(p), "."))

datas += collect_data_files("certifi")

hiddenimports = (
    collect_submodules("src")
    + collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"))
    + collect_submodules("uvicorn")
    + collect_submodules("anyio")
    + collect_submodules("h2")
    + collect_submodules("hpack")
    + collect_submodules("hyperframe")
    + collect_submodules("httpx")
    + collect_submodules("httpcore")
    + collect_submodules("pydantic")
    + collect_submodules("PIL")
    + collect_submodules("qrcode")
    + collect_submodules("nacl")
    + collect_submodules("cryptography")
    + collect_submodules("Crypto", filter=lambda name: not name.startswith("Crypto.SelfTest"))
    + [
        "brotli",
        "backports.zstd",
        "rsa",
        "requests",
        "charset_normalizer",
        "idna",
        "urllib3",
        "starlette",
        "sse_starlette",
        "jsonschema",
    ]
)

a = Analysis(
    [str(ROOT / "scripts" / "mcp_server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "IPython", "matplotlib"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="line-mcp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="line-mcp",
)
