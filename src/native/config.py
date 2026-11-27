"""
Identity and endpoints of the native LINE for Mac app (LINE.app 26.5.0, Qt C++).

From the app binary:
  hosts        legy.line-apps.com (legy-backup.line-apps.com as fallback)
  protocol     Thrift Compact, content-type application/x-thrift (no X-Hmac, no chrome gateway)
  device type  DESKTOPMAC
  QR login     SecondaryQrCodeLoginService on /acct/lgn/sq/v1,
               long-poll (SecondaryQrCodeLoginPermitNoticeService) on /acct/lp/lgn/sq/v1
  QR URL       callbackUrl + "?secret=" <curve25519 public key> + "&e2eeVersion=" 1

The X-Line-Application / User-Agent strings are assembled at runtime in the app (no literal
in the binary); the defaults below follow the long-standing desktop format and can be
overridden with LINE_NATIVE_APP / LINE_NATIVE_UA without touching code.

Settings (environment):
  LINE_NATIVE_VERSION   26.5.0          app version
  LINE_NATIVE_OS        <macOS version> e.g. 15.6.1 (default: this machine's)
  LINE_NATIVE_HOST      https://legy.line-apps.com
  LINE_NATIVE_APP       full X-Line-Application override
  LINE_NATIVE_UA        full User-Agent override
  LINE_LOCALE           zh_TW           x-lal (shared with the Chrome client setting)
"""

from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path

HOST = os.environ.get("LINE_NATIVE_HOST", "https://legy.line-apps.com")
BACKUP_HOST = "https://legy-backup.line-apps.com"

SQR_PATH = "/acct/lgn/sq/v1"          # SecondaryQrCodeLoginService
SQR_LP_PATH = "/acct/lp/lgn/sq/v1"    # SecondaryQrCodeLoginPermitNoticeService (long poll)
TALK_PATH = "/S4"
SYNC_PATH = "/SYNC4"
TOKEN_REFRESH_PATH = "/EXT/auth/tokenrefresh/v1"

DEVICE_TYPE = "DESKTOPMAC"
MODEL_NAME = os.environ.get("LINE_NATIVE_MODEL", "MAC")   # qrCodeLoginV2ForSecure.modelName
APP_VERSION = os.environ.get("LINE_NATIVE_VERSION", "26.5.0")
LOCALE = os.environ.get("LINE_LOCALE", "zh_TW")

LONG_POLL_MS = 150_000                # X-LST: how long the server may hold a long poll

STATE_DIR = Path.home() / ".line-client"
TOKENS_FILE = STATE_DIR / "native_tokens.json"
CERT_FILE = STATE_DIR / "native_sqr_cert"
E2EE_KEYS_FILE = STATE_DIR / "native_e2ee_keys.json"


def os_version() -> str:
    v = os.environ.get("LINE_NATIVE_OS") or platform.mac_ver()[0]
    return v or "15.0"


def computer_name() -> str:
    """Shown on the phone's "logged-in devices" list (the app uses the Mac's name)."""
    name = os.environ.get("LINE_NATIVE_DEVICE_NAME")
    if name:
        return name
    try:
        out = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        if out:
            return out
    except Exception:
        pass
    return platform.node() or "Mac"


def app_name() -> str:
    return os.environ.get("LINE_NATIVE_APP") or f"{DEVICE_TYPE}\t{APP_VERSION}\tMAC\t{os_version()}"


def user_agent() -> str:
    return os.environ.get("LINE_NATIVE_UA") or f"DESKTOP:MAC:{os_version()}({APP_VERSION})"
