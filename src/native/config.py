"""
Identity and endpoints of the native LINE for Mac app (LINE.app 26.5.0, Qt C++).

From the app binary:
  hosts        legy.line-apps.com (legy-backup.line-apps.com as fallback)
  protocol     Thrift Compact, content-type application/x-thrift (no X-Hmac, no chrome gateway)
  device type  DESKTOPMAC
  QR login     SecondaryQrCodeLoginService on /acct/lgn/sq/v1,
               long-poll (SecondaryQrCodeLoginPermitNoticeService) on /acct/lp/lgn/sq/v1
  QR URL       callbackUrl + "?secret=" <curve25519 public key> + "&e2eeVersion=" 1

Header formats, read from the arm64 slice of LINE.app 26.5.0 (build 3975):
  X-Line-Application  applicationType + "\t" + fullVersion + "\t" + "MAC" + "\t" + osVersion
                      e.g. DESKTOPMAC\t26.5.0.3975\tMAC\t15.7.3-UNKNOWN            (0x1004df4fc)
  User-Agent          "DESKTOP" ":" "MAC" ":" osVersion "(" fullVersion ")"
                      e.g. DESKTOP:MAC:15.7.3-UNKNOWN(26.5.0.3975)
                      (global header set at 0x1004d85e4, value built at 0x1004df7ac; separators
                       0x1058f9876 ':', 0x1058f6e8f '(', 0x1058f34e9 ')')
  x-lal               app language normalised to ja-JP / ko-KR / zh-CN / zh-TW / es-ES, anything
                      else en-US (0x1000d48ac), "-" → "_" (0x1000e38f0), then zh_CN → zh-Hans_CN,
                      zh_TW → zh-Hant_TW, es_ES → es-es_ES (0x1000e3a10 / 0x1000e3a28 / 0x1000e39f8)
                      (header set at 0x1004d8604, value from 0x1000e384c); see lal()
  fullVersion = CFBundleShortVersionString + "." + CFBundleVersion
  osVersion   = "<major>.<minor>.<patch>-" + codename; the table only knows
                BIG_SUR / MONTEREY / VENTURA / SONOMA (11-14), so macOS 15 and 26 give "UNKNOWN".
Legy requests carry no Accept / Accept-Language (those names only appear in rapidjson and in a
separate JSON command base, 0x1013d4068). X-Line-Application / User-Agent can still be overridden
with LINE_NATIVE_APP / LINE_NATIVE_UA.

qrCodeLoginV2ForSecure:
  modelName   sysctl hw.model, "macOS" when unreadable          (0x10122043c → 0x10172f3a0)
  systemName  QHostInfo::localHostName() up to its last "."       (0x1005ef4c4)

Settings (environment):
  LINE_NATIVE_VERSION   26.5.0          app version (CFBundleShortVersionString)
  LINE_NATIVE_BUILD     3975            CFBundleVersion
  LINE_NATIVE_OS        <macOS version> e.g. 15.6.1 (default: this machine's)
  LINE_NATIVE_HOST      https://legy.line-apps.com
  LINE_NATIVE_APP       full X-Line-Application override
  LINE_NATIVE_UA        full User-Agent override
  LINE_LOCALE           zh_TW           x-lal (shared with the Chrome client setting)
"""

from __future__ import annotations

import os
import platform
import socket
import subprocess
from pathlib import Path

HOST = os.environ.get("LINE_NATIVE_HOST", "https://legy.line-apps.com")
BACKUP_HOST = "https://legy-backup.line-apps.com"

SQR_PATH = "/acct/lgn/sq/v1"          # SecondaryQrCodeLoginService
SQR_LP_PATH = "/acct/lp/lgn/sq/v1"    # SecondaryQrCodeLoginPermitNoticeService (long poll)
TALK_PATH = "/S4"
PROFILE_PATH = "/PFS4"                # ProfileService (GetProfileCommand, service 140000)
SYNC_PATH = "/SYNC4"
TOKEN_REFRESH_PATH = "/EXT/auth/tokenrefresh/v1"

DEVICE_TYPE = "DESKTOPMAC"
APP_VERSION = os.environ.get("LINE_NATIVE_VERSION", "26.5.0")
APP_BUILD = os.environ.get("LINE_NATIVE_BUILD", "3975")
LOCALE = os.environ.get("LINE_LOCALE", "zh_TW")

STATE_DIR = Path.home() / ".line-client"
TOKENS_FILE = STATE_DIR / "native_tokens.json"
CERT_FILE = STATE_DIR / "native_sqr_cert"
E2EE_KEYS_FILE = STATE_DIR / "native_e2ee_keys.json"
DB_KEYS_FILE = STATE_DIR / "native_db_keys.json"


def os_version() -> str:
    v = os.environ.get("LINE_NATIVE_OS") or platform.mac_ver()[0]
    return v or "15.0"


_CODENAMES = {11: "BIG_SUR", 12: "MONTEREY", 13: "VENTURA", 14: "SONOMA"}


def full_version() -> str:
    return f"{APP_VERSION}.{APP_BUILD}"


def os_version_tag() -> str:
    """The app's osVersion string: always three numbers, then "-" and a codename."""
    parts = [int(x) if x.isdigit() else 0 for x in os_version().split(".")[:3]]
    parts += [0] * (3 - len(parts))
    return "%d.%d.%d-%s" % (*parts, _CODENAMES.get(parts[0], "UNKNOWN"))


def normalize_language(locale: str) -> str:
    """0x1000d48ac: lower-cased substring tests, in this order:
         "ja" → ja-JP, "ko" → ko-KR, "hans" → zh-CN, "hant" / "zh-tw" → zh-TW, "-es" → es-ES,
         anything else → en-US (0x1000d4e80).
    The app compares a few more strings before en-US (0x1058f4350 / 0x1058f4353 / 0x1058f4356 /
    0x103aeaffa, contents not decoded); they are not guessed, except that "zh-cn" is taken as
    zh-CN because LINE_LOCALE is written xx_YY here (zh_CN has no "hans"). "_" is read as "-"
    first for the same reason (our setting's format, not the app's)."""
    s = (locale or "").lower().replace("_", "-")
    if "ja" in s:
        return "ja-JP"
    if "ko" in s:
        return "ko-KR"
    if "hans" in s or "zh-cn" in s:
        return "zh-CN"
    if "hant" in s or "zh-tw" in s:
        return "zh-TW"
    if "-es" in s:
        return "es-ES"
    return "en-US"


def lal(locale: str | None = None) -> str:
    """x-lal as 0x1000e384c: normalize_language(), "-" → "_", then zh_CN → zh-Hans_CN,
    zh_TW → zh-Hant_TW, es_ES → es-es_ES. Results: ja_JP, ko_KR, zh-Hans_CN, zh-Hant_TW, es-es_ES,
    en_US. The app's input is its "global"/"language" setting (0x1004d88c8), written at start from
    a language whose source (system locale or the in-app choice, vtable+0x88) is NOT confirmed;
    here the input is LINE_LOCALE (default zh_TW). 來源未確認"""
    lo = normalize_language(locale or LOCALE).replace("-", "_")
    return {"zh_CN": "zh-Hans_CN", "zh_TW": "zh-Hant_TW", "es_ES": "es-es_ES"}.get(lo, lo)


# QLocale(QLocale::Language) picks the language's default territory (Qt's likely subtags), so
# QLocale(QLocale::system().language()).name().right(2) is that territory, not the user's region.
_QT_DEFAULT_TERRITORY = {"zh": "CN", "en": "US", "ja": "JP", "ko": "KR", "th": "TH", "id": "ID",
                         "vi": "VN", "es": "ES", "fr": "FR", "de": "DE", "pt": "BR", "ru": "RU",
                         "it": "IT", "ms": "MY", "tr": "TR", "nl": "NL", "hi": "IN"}


def region_of_locale(locale: str | None = None) -> str:
    """getConfigurations regionOfLocale as AuthenticationManager::onLogin (0x10041dbac–0x10041dc04)
    sets it: QLocale(QLocale::system().language()).name().right(2), i.e. the default country of
    the system language (Chinese → "CN" whatever the region). The system language here is the
    language of LINE_LOCALE; LINE_MAC_REGION_OF_LOCALE overrides; unknown languages → "".
    (AUDIT_MAC_E2EE §12 G2-2; corrects the "" AUDIT_MAC_FULLSYNC assumed.)"""
    env = os.environ.get("LINE_MAC_REGION_OF_LOCALE")
    if env is not None:
        return env
    lang = (locale or LOCALE).replace("-", "_").split("_")[0].lower()
    return _QT_DEFAULT_TERRITORY.get(lang, "")


def model_name() -> str:
    """qrCodeLoginV2ForSecure.modelName: `sysctl hw.model` (e.g. MacBookPro17,1), else "macOS"."""
    try:
        out = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        if out:
            return out
    except Exception:
        pass
    return "macOS"


def system_name() -> str:
    """qrCodeLoginV2ForSecure.systemName: QHostInfo::localHostName() (gethostname) cut at its last
    "." (e.g. "my-mac.local" → "my-mac"); the whole name when it has no "."."""
    host = socket.gethostname()
    return host.rpartition(".")[0] if "." in host else host


def app_name() -> str:
    return os.environ.get("LINE_NATIVE_APP") or f"{DEVICE_TYPE}\t{full_version()}\tMAC\t{os_version_tag()}"


def user_agent() -> str:
    return os.environ.get("LINE_NATIVE_UA") or f"DESKTOP:MAC:{os_version_tag()}({full_version()})"
