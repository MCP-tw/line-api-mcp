"""
Identity of LINE for Android 26.19.0 in tablet mode (secondary device, ANDROIDSECONDARY).

Everything below was read from the app (jp.naver.line.android 26.19.0, versionCode 261900178):

  host          legy.line-apps.com, legy-backup.line-apps.com, protocol "http2"
                (assets/default-connection-info/default.json)
  protocol      Thrift Compact (vs8.c = TCompactProtocol) over OkHttp, AbstractLegyThriftClient (db0.d)
  headers       interceptor bb0.h$b:
                  user-agent          "Line/" + versionName                         (mj8.d.l)
                  x-line-access       access token (calls marked OPTIONAL / MANDATORY)
                  x-line-application  deviceType \\t version \\t "Android OS" \\t Build.VERSION.RELEASE
                                      (mj8.d.i; deviceType = ANDROID or ANDROIDSECONDARY, m63.a.j())
                  x-lal               language "_" country, zh → zh-Hant / zh-Hans  (mj8.d.b)
                  x-lpv               "1"
  paths         TalkService /S4 (ua0.a.NORMAL), AuthService /RS4 (wk8.d0), RelationService /RE4
                (pm3.q2), token refresh /EXT/auth/tokenrefresh/v1 (qa0.e), QR login /acct/lgn/sq/v1
                + long poll /acct/lp/lgn/sq/v1 (eg5.q0)
  QR login      createQrCodeForSecure / qrCodeLoginV2ForSecure only (x85.*), systemName = modelName
                = Build.MODEL, autoLoginIsRequired = true (gg5.f); verifyCertificate always with ""
                (eg5.q0.w7), so no certificate is kept
  Thrift        TMessage seqid 1: a new client per request, ++seqid from 0 (org.apache.thrift.m.c)
  responses     503 + retry-after N: the path is refused for N s without sending (bb0.d), the
                call fails, nothing is retried; x-lc on a 200 replaces the status code (bb0.h$b)
  getProfile    TalkService /S4 (TalkServiceClientImpl w2). The app also has a ProfileService on
                /PFS4 (au3.t), but its getProfile takes another request struct (f97.v{1: f97.g})
                and which one the app uses for its own profile was not traced, so it is not used.

Settings (environment):
  LINE_ANDROID_VERSION      26.19.0
  LINE_ANDROID_OS           14             Android release in X-Line-Application
  LINE_ANDROID_MODEL        SM-X710        Build.MODEL: systemName / modelName at login, shown on the phone
  LINE_ANDROID_HOST         https://legy.line-apps.com
  LINE_ANDROID_APP          full X-Line-Application override
  LINE_ANDROID_UA           full User-Agent override
  LINE_LOCALE               zh_TW          → x-lal zh-Hant_TW
"""

from __future__ import annotations

import os
from pathlib import Path

from ..native.device import Device

HOST = os.environ.get("LINE_ANDROID_HOST", "https://legy.line-apps.com")
APP_VERSION = os.environ.get("LINE_ANDROID_VERSION", "26.19.0")
OS_VERSION = os.environ.get("LINE_ANDROID_OS", "14")
MODEL = os.environ.get("LINE_ANDROID_MODEL", "SM-X710")      # Galaxy Tab S9
BUILD_ID = os.environ.get("LINE_ANDROID_BUILD_ID", "UP1A.231005.007")
LOCALE = os.environ.get("LINE_LOCALE", "zh_TW")
DEVICE_TYPE = "ANDROIDSECONDARY"

TALK_PATH = "/S4"
RELATION_PATH = "/RE4"
CHANNEL_PATH = "/CH4"               # ChannelService (ua0.a.CHANNEL, jd14 jm8/f5.java:87-101)
SQUARE_PATH = "/SQ1"                 # SquareService (ua0.a.SQUARE)
SHOP_PATH = "/TSHOP4"               # ShopService (jd13 ua0/a.java:18; TCompact, vk8/i0.java:181-183)
USER_SETTING_PATH = "/US4"          # UserSettingService (xl2.a0: db0.d, TCompact), bulkGetSetting
AUTH_PATH = "/RS4"
NOTE_CHANNEL_ID = "1655599932"      # NOTE channel (jd13 od8/n.java:41-43, ue8/a.java:39)
NOTE_PREFIX = "/ext/note/nt"        # jm6.g.NOTE (jd11 jm6/g.java:12)
TOKEN_REFRESH_PATH = "/EXT/auth/tokenrefresh/v1"
SQR_PATH = "/acct/lgn/sq/v1"
SQR_LP_PATH = "/acct/lp/lgn/sq/v1"
# The app receives operations through its HTTP/2 push stream (sync inside /PUSH/1/subs) and has
# no plain long-poll path; we use the sync long-poll path the Mac app uses.
SYNC_PATH = "/SYNC4"

STATE_DIR = Path.home() / ".line-client"
TOKENS_FILE = STATE_DIR / "android_tokens.json"
CERT_FILE = STATE_DIR / "android_sqr_cert"
E2EE_KEYS_FILE = STATE_DIR / "android_e2ee_keys.json"
DB_KEYS_FILE = STATE_DIR / "android_db_keys.json"        # unused: no DB key on Android
# android_configurations.json (getConfigurations, E2EE_ENABLE, media flow cache) lives next to
# TOKENS_FILE: settings.state_file()


def locale_country(locale: str | None = None) -> str:
    """Locale.getCountry().toUpperCase() of the system locale (settings.d.getRegions():
    regionOfLocale). The tablet's locale is LINE_LOCALE here, e.g. zh_TW → "TW"; "" without one."""
    _, _, country = (locale or LOCALE).replace("-", "_").partition("_")
    return country.split("_")[-1].upper() if country else ""


def note_user_agent(locale: str | None = None) -> str:
    """lm6.a.b(ctx) (jd8 lm6/a.java:48):
    "androidapp.line/<versionName> (Linux; U; Android <RELEASE>; <lang>-<country>; <MODEL> Build/<Build.ID>)"."""
    lang, _, country = (locale or LOCALE).replace("-", "_").partition("_")
    lang = (lang or "en").lower()
    country = country.split("_")[-1].upper() if country else ""
    return f"androidapp.line/{APP_VERSION} (Linux; U; Android {OS_VERSION}; {lang}-{country}; {MODEL} Build/{BUILD_ID})"


def shop_language(locale: str | None = None) -> str:
    """The `language` of the shop locale = jp.naver.line.android.util.r0.a(null) (jd13
    jp/naver/line/android/util/r0.java): country TW → zh_TW, CN → zh_CN, zh with HK → zh_HK,
    pt → Locale.toString() (pt_BR), es_ES → es_ES, else the bare language (ja_JP → ja)."""
    lang, _, country = (locale or LOCALE).replace("-", "_").partition("_")
    lang, country = lang.lower(), country.upper()
    if country == "TW":
        return "zh_TW"
    if country == "CN":
        return "zh_CN"
    if country == "HK" and lang == "zh":
        return "zh_HK"
    if lang == "pt" or (lang == "es" and country == "ES"):
        return f"{lang}_{country}" if country else lang
    return lang


def lal(locale: str | None = None) -> str:
    """x-lal as mj8.d.b(Locale): language_COUNTRY, Chinese as zh-Hant / zh-Hans, in → id."""
    lang, _, country = (locale or LOCALE).replace("-", "_").partition("_")
    lang, country = lang.lower(), country.upper()
    if lang == "zh":
        lang = {"CN": "zh-Hans", "TW": "zh-Hant"}.get(country, "zh")
    elif lang == "in":
        lang = "id"
    return f"{lang}_{country}" if country else lang


def app_name() -> str:
    return os.environ.get("LINE_ANDROID_APP") or \
        f"{DEVICE_TYPE}\t{APP_VERSION}\tAndroid OS\t{OS_VERSION.replace(chr(9), '')}"


def user_agent() -> str:
    return os.environ.get("LINE_ANDROID_UA") or f"Line/{APP_VERSION}"


class AndroidTabletDevice(Device):
    name = "android"
    device_type = DEVICE_TYPE
    talk_path_candidates = (TALK_PATH,)
    auth_paths = (AUTH_PATH,)
    profile_path = None
    fetch_db_key = False
    thrift_seqid = 1
    send_saved_certificate = False
    auto_login_required = True
    honor_retry_after = True
    honor_x_lc = True
    honor_next_access = False        # no dex has "x-line-next-access" (AUDIT_UNKNOWNS §5.5)
    honor_refresh_required = True    # bb0.h$b: x-line-access-refresh-required → e0.l(token)
    keychain_strict = True           # eg5.z0: hashKeyChain required, AES/CBC/PKCS7Padding
    # checkPinCodeVerified: gg5.f.a() calls fg5.o.J() once (gg5/f.java:138-195); J() runs under a
    # fixed 120 s timeout (fg5.o.h = 120 s, fg5/o.java:10-50) and a timeout is returned, not
    # re-sent. (The QR poll, fg5.o.K, uses longPollingIntervalSec / longPollingMaxCount.)
    pin_poll_timeout = 120

    # read the module globals on access so tests / callers can change them at runtime
    label = property(lambda self: f"LINE for Android {APP_VERSION} (tablet)")
    host = property(lambda self: HOST)
    talk_path = property(lambda self: TALK_PATH)
    sync_path = property(lambda self: SYNC_PATH)
    token_refresh_path = property(lambda self: TOKEN_REFRESH_PATH)
    sqr_path = property(lambda self: SQR_PATH)
    sqr_lp_path = property(lambda self: SQR_LP_PATH)
    tokens_file = property(lambda self: TOKENS_FILE)
    cert_file = property(lambda self: CERT_FILE)
    e2ee_keys_file = property(lambda self: E2EE_KEYS_FILE)
    db_keys_file = property(lambda self: DB_KEYS_FILE)

    def app_name(self) -> str:
        return app_name()

    def user_agent(self) -> str:
        return user_agent()

    def headers(self) -> dict:
        # OkHttp adds accept-encoding: gzip itself and the app sets no Accept header (httpx's
        # default Accept / Connection are removed in NativeTransport).
        return {
            "accept-encoding": "gzip",
            "content-type": "application/x-thrift",
            "user-agent": self.user_agent(),
            "x-line-application": self.app_name(),
            "x-lal": lal(),
            "x-lpv": "1",
        }

    def system_name(self) -> str:
        return MODEL

    def model_name(self) -> str:
        return MODEL

    def post_login(self, transport, result, status=None) -> dict:
        """After qrCodeLoginV2ForSecure: the calls of UserDataRepository.saveUserCredentialsAndSynchronizeUserData
        (gg5.m), see AndroidClient.post_login_sync. Returns its summary (never raises for a server /
        network error: the app reports Failure and keeps the login)."""
        import time

        from ..common import token_store
        from .client import AndroidClient
        client = AndroidClient(result.access_token, result.mid, refresh_token=result.refresh_token,
                               token_v3=result.token_v3, transport=transport, e2ee=False,
                               token_saved_at=time.time(),
                               on_token_refresh=lambda v3: token_store.save_token_v3(v3, path=self.tokens_file))
        out = client.post_login_sync()
        if status:
            status(f"post-login sync: {out['result']}"
                   + (f" (stopped at {out['failed_at']}: {out['error']})" if out.get("failed_at") else ""))
        return out


ANDROID_TABLET = AndroidTabletDevice()
