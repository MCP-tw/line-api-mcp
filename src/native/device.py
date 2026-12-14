"""
Which native LINE app the native client acts as: identity headers, service paths, login
values and where its state is stored.

The Thrift Compact client in this package (transport, client, QR login, E2EE, media) is the
same for every native app that talks to legy.line-apps.com; only these values differ.

    MAC       LINE for Mac 26.5.0 (DESKTOPMAC), settings in config.py
    android   LINE for Android 26.19.0 in tablet mode (ANDROIDSECONDARY), src/android/config.py

`MacDevice` reads config.py on every access so tests (and callers) that change config at runtime
keep working.
"""

from __future__ import annotations

from pathlib import Path

from . import config


class Device:
    name = "?"
    label = "?"
    device_type = "?"

    # legy service paths
    talk_path = "/S4"
    talk_path_candidates: tuple[str, ...] = ("/S4",)
    # ProfileService path for getProfile; None = the app calls TalkService getProfile on /S4
    profile_path: str | None = None
    sync_path = "/SYNC4"
    token_refresh_path = "/EXT/auth/tokenrefresh/v1"
    auth_paths: tuple[str, ...] = ("/RS4",)
    sqr_path = "/acct/lgn/sq/v1"
    sqr_lp_path = "/acct/lp/lgn/sq/v1"

    # after login: fetch the local database key (getEncryptedIdentity) — Mac only
    fetch_db_key = False

    # TMessage seqid of every Thrift call (LINE for Mac 0, LINE for Android 1)
    thrift_seqid = 0

    # QR login: verifyCertificate sends the saved certificate (Mac) or always "" (Android)
    send_saved_certificate = False
    # qrCodeLoginV2ForSecure field 4 autoLoginIsRequired: True / False = sent, None = not sent
    auto_login_required: bool | None = True

    # On HTTP 503 with retry-after, refuse that path for that many seconds without sending
    # (LINE for Android bb0.h$b / bb0.d), and take x-lc on a 200 as the status code.
    honor_retry_after = False
    honor_x_lc = False
    # Any legy response carrying retry-after stops EVERY later legy request of this transport
    # (refresh and long poll included) until a new client / process: each call then fails locally
    # without being sent. LINE for Mac: retry-after → closeType 31 (performFailureAction
    # 0x10147946c) → SessionManager::startRecovering (0x10150f168) stops all three
    # CommandSessions and the PollingSession; how long the app waits before recovering was NOT
    # confirmed (RecoveryManager+0x54 is only compared, never used as a delay), so there is no
    # automatic resume here.
    retry_after_stops_all = False

    # X-Line-Next-Access: replace the access token with the header's value (LINE for Mac). LINE
    # for Android never reads it (no dex contains the string), so it sets this to False.
    honor_next_access = True
    # x-line-access-refresh-required: schedule a token refresh (LINE for Android bb0.h$b).
    honor_refresh_required = False
    # QR login key chain: refuse it when metaData has no hashKeyChain and check the PKCS7
    # padding of the decrypted chain (LINE for Android eg5.z0: no hash → no key chain; AES/CBC/
    # PKCS7Padding). False keeps LINE for Mac's behaviour (hash checked only when present).
    keychain_strict = False

    # QR / PIN long polls (checkQrCodeVerified / checkPinCodeVerified). The QR defaults are LINE for
    # Android's (gg5.f.b → fg5.o.K): the server's longPollingIntervalSec / longPollingMaxCount as
    # given, a local timeout re-sends on the same session. Its PIN poll is NOT handled like that:
    # gg5.f.a → fg5.o.J, a fixed 120 s timeout (fg5.o.h) and one request (src/android/config.py).
    #   long_poll_retry        "read_timeout" (Android) or "http_408" (Mac: only HTTP 408 re-sends)
    #   long_poll_min_interval / long_poll_min_count  floor applied to the server's values
    #   pin_poll_timeout       fixed PIN poll timeout in seconds, never re-sent (None = like QR)
    long_poll_retry = "read_timeout"
    long_poll_min_interval = 0
    long_poll_min_count = 1
    pin_poll_timeout: int | None = None
    # After qrCodeLoginV2ForSecure: getServerTime once getEncryptedIdentity returned a key (Mac)
    server_time_after_login = False
    # LINE for Mac's reqSeq scheme (sendMessage persistent from 2, unsendMessage per process from
    # 1, sendChatChecked fixed 538); False = NativeClient._next_seq() for all three.
    mac_req_seq = False
    # LINE for Mac's token refresh (tokenIssueTime + durationUntilRefresh − 60 s, old x-line-access,
    # 35 s timeout, backoff only on _exType 5 / _exCode 1001); False = NativeClient's other path.
    mac_token_refresh = False

    def pre_login(self, transport) -> None:
        """What the app sends at process start before the QR login screen (nothing for Mac;
        Android: the conn-info download, src/android/config.py)."""
        return None

    def post_login(self, transport, result, status=None) -> dict | None:
        """Calls the app makes right after a QR login (qr_login._finish, apps without the DB key
        step). None = nothing (LINE for Mac keeps its getEncryptedIdentity → getServerTime path);
        LINE for Android overrides it (src/android/config.py)."""
        return None

    @property
    def host(self) -> str:
        raise NotImplementedError

    def app_name(self) -> str:
        raise NotImplementedError

    def user_agent(self) -> str:
        raise NotImplementedError

    def headers(self) -> dict:
        """Headers sent with every legy request (X-Line-Access is added per call)."""
        raise NotImplementedError

    def media_headers(self) -> dict:
        """Identity headers for OBS requests."""
        return {"user-agent": self.user_agent(), "x-line-application": self.app_name()}

    # qrCodeLoginV2ForSecure
    def system_name(self) -> str:
        raise NotImplementedError

    def model_name(self) -> str:
        raise NotImplementedError

    # state files
    tokens_file: Path
    cert_file: Path
    e2ee_keys_file: Path
    db_keys_file: Path


class MacDevice(Device):
    name = "mac"
    device_type = config.DEVICE_TYPE
    # TalkService is only ever /S4 (default path table 0x10146b014; no reference to /S5 or /S3).
    talk_path_candidates = ("/S4",)
    # LogoutV2Command (built at 0x1014535c8) sets "/api/v4p/rs" at 0x1014531e0; no /RS4 in the binary.
    auth_paths = ("/api/v4p/rs",)
    fetch_db_key = True
    thrift_seqid = 0                 # 0x102ac7ccc
    send_saved_certificate = True    # SQSessionManager::login(cert) → verifyCertificate (0x1014f43f8)
    auto_login_required = None       # QrCodeLoginV2ForSecure request setters 0x102dc4dec..e88: fields 1, 2, 3, 5
    # Long polls (AUDIT_MAC_UNKNOWNS §1): QR timeout max(longPollingIntervalSec, 120) and
    # max(longPollingMaxCount, 1) requests (createQrCode response 0x1014fd508–0x1014fd580); only
    # HTTP 408 (error code 40, 0x101506084) re-sends on the same session (0x1014f8af0); PIN poll
    # timeout fixed 120 s (0x1014f5cc8), no re-send found.
    long_poll_retry = "http_408"
    long_poll_min_interval = 120
    long_poll_min_count = 1
    pin_poll_timeout = 120
    # onGetEncryptedIdentity success branch → requestServerTime (0x10150e0b4)
    server_time_after_login = True
    mac_req_seq = True               # AUDIT_MAC_UNKNOWNS §3
    mac_token_refresh = True         # AUDIT_MAC_UNKNOWNS §6
    retry_after_stops_all = True     # AUDIT_MAC_UNKNOWNS2 §5

    @property
    def label(self) -> str:
        return f"LINE for Mac {config.APP_VERSION}"

    @property
    def host(self) -> str:
        return config.HOST

    @property
    def talk_path(self) -> str:
        return config.TALK_PATH

    @property
    def profile_path(self) -> str:
        return config.PROFILE_PATH

    @property
    def sync_path(self) -> str:
        return config.SYNC_PATH

    @property
    def token_refresh_path(self) -> str:
        return config.TOKEN_REFRESH_PATH

    @property
    def sqr_path(self) -> str:
        return config.SQR_PATH

    @property
    def sqr_lp_path(self) -> str:
        return config.SQR_LP_PATH

    def app_name(self) -> str:
        return config.app_name()

    def user_agent(self) -> str:
        return config.user_agent()

    def headers(self) -> dict:
        # Global headers (0x1004d85e4 User-Agent, 0x1004d8604 x-lal) plus X-Line-Application;
        # Thrift commands add Content-Type and X-Line-Access; CommLib adds Accept-Encoding
        # "gzip, deflate" (0x10120ecd0). No Accept / Accept-Language on legy requests. The app also
        # sets Connection: Keep-Alive, which HTTP/2 forbids, so it is not sent here.
        return {
            "accept-encoding": "gzip, deflate",
            "content-type": "application/x-thrift",
            "user-agent": self.user_agent(),
            "x-line-application": self.app_name(),
            "x-lal": config.lal(),
        }

    def system_name(self) -> str:
        return config.system_name()

    def model_name(self) -> str:
        return config.model_name()

    @property
    def tokens_file(self) -> Path:
        return config.TOKENS_FILE

    @property
    def cert_file(self) -> Path:
        return config.CERT_FILE

    @property
    def e2ee_keys_file(self) -> Path:
        return config.E2EE_KEYS_FILE

    @property
    def db_keys_file(self) -> Path:
        return config.DB_KEYS_FILE


MAC = MacDevice()
