#!/usr/bin/env python3
"""
Log in as a native LINE app with a QR code printed in the terminal.

    .venv/bin/python scripts/native_qr_login.py [--light]            LINE for Mac (DESKTOPMAC)
    .venv/bin/python scripts/native_qr_login.py --android [--light]  LINE for Android, tablet mode
    .venv/bin/python scripts/native_qr_login.py --db-key [--refresh] Mac: save the local DB key

Mac saves ~/.line-client/native_tokens.json, native_sqr_cert, native_e2ee_keys.json and takes the
account's desktop (PC) login slot, so a LINE for Mac / Windows app logged in elsewhere will most
likely be signed out.
Android tablet saves ~/.line-client/android_tokens.json, android_sqr_cert, android_e2ee_keys.json
and takes the tablet slot (shared with LINE for iPad / another Android tablet).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.common.qr_text import render_qr_text  # noqa: E402
from src.native import NativeQRLogin, NativeTransport  # noqa: E402
from src.native.device import MAC  # noqa: E402


def main() -> int:
    if "--db-key" in sys.argv:
        from src.native.backend import NativePlatform
        backend = NativePlatform().open()
        key = backend.get_db_key(refresh="--refresh" in sys.argv)
        print(f"mid {backend.mid}  db key saved ({len(key)} chars) → {MAC.db_keys_file}")
        return 0

    if "--android" in sys.argv:
        from src.android.config import ANDROID_TABLET as device
        from src.android.transport import AndroidTransport as transport_cls   # the app's OkHttp timeouts
    else:
        device = MAC
        transport_cls = NativeTransport

    theme = "light" if "--light" in sys.argv else "dark"
    print(f"{device.label}")
    print(f"X-Line-Application: {device.app_name()!r}")
    print(f"User-Agent:         {device.user_agent()}")

    def on_qr(url: str) -> None:
        print(render_qr_text(url, theme), flush=True)

    def on_pin(pin: str) -> None:
        print(f"\n  PIN: {pin}   ← enter this on your phone\n", flush=True)

    res = NativeQRLogin(transport=transport_cls(device=device), status=lambda m: print(f"· {m}", flush=True),
                        on_qr=on_qr, on_pin=on_pin).login()
    print(f"\nmid {res.mid}  e2ee keys {res.e2ee_key_ids or res.e2ee_error}")
    if device.fetch_db_key:
        print(f"db key → {device.db_keys_file} ({len(res.encrypted_identity)} chars)" if res.encrypted_identity
              else f"db key error: {res.db_key_error}")
    print(f"tokens → {device.tokens_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
