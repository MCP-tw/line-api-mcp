#!/usr/bin/env python3
"""
Log in as the native LINE for Mac app (DESKTOPMAC) with a QR code printed in the terminal.

    .venv/bin/python scripts/native_qr_login.py [--light]

Saves ~/.line-client/native_tokens.json, native_sqr_cert, native_e2ee_keys.json.
Note: this takes the account's desktop (PC) login slot, so a LINE for Mac / Windows app
logged in on another computer will most likely be signed out.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.auth.login_web import render_qr_text  # noqa: E402
from src.native import NativeQRLogin  # noqa: E402
from src.native import config  # noqa: E402


def main() -> int:
    theme = "light" if "--light" in sys.argv else "dark"
    print(f"X-Line-Application: {config.app_name()!r}")
    print(f"User-Agent:         {config.user_agent()}")

    def on_qr(url: str) -> None:
        print(render_qr_text(url, theme), flush=True)

    def on_pin(pin: str) -> None:
        print(f"\n  PIN: {pin}   ← enter this on your phone\n", flush=True)

    res = NativeQRLogin(status=lambda m: print(f"· {m}", flush=True), on_qr=on_qr, on_pin=on_pin).login()
    print(f"\nmid {res.mid}  e2ee keys {res.e2ee_key_ids or res.e2ee_error}")
    print(f"tokens → {config.TOKENS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
