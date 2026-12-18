"""
QR login as a native LINE app (SecondaryQrCodeLoginService, Thrift Compact on legy): LINE for Mac
by default, LINE for Android tablet mode with an Android transport (src/android). Both apps use the
same calls; device.py supplies systemName / modelName, paths and where state is saved.

    1  createSession                       → authSessionId
    2  createQrCodeForSecure(authSessionId) → { 1 callbackUrl, 2 longPollingMaxCount,
                                             3 longPollingIntervalSec, 4 nonce }
                                          QR = callbackUrl?secret=<curve pub>&e2eeVersion=1
    3  checkQrCodeVerified   (long poll on /acct/lp/lgn/sq/v1, X-Line-Access: authSessionId)
    4  verifyCertificate(authSessionId, certificate)
         Mac: the saved certificate ("" when none); Android: always "" (eg5.q0.w7)
       └ declared error code 2 → createPinCode → show PIN → checkPinCodeVerified (long poll)
         any other error ends the login (Mac 0x1014ff2e4, Android gg5.f.h)
    5  qrCodeLoginV2ForSecure(1 authSessionId, 2 systemName, 3 modelName,
                              4 autoLoginIsRequired (Android only), 5 nonce)
         → QrCodeLoginV2Response { 1 certificate, 3 tokenV3IssueResult, 4 mid, 10 metaData }

Long polls carry X-Line-Access: <authSessionId> and no X-LST (Android has no such string; the Mac
binary only ever removes it: 0x101497090, 0x1014a0930, 0x1014a8588, 0x1014ac488). No other login
call carries X-Line-Access (Mac clears flag bit 1 on createQrSession 0x1014de004, createQrCode
0x1014f5190, verifyCertificate 0x1014f5578, createPinCode 0x1014f592c, qrCodeLoginV2 0x101450224).
  LINE for Mac  QR poll: HTTP timeout max(longPollingIntervalSec, 120) s, max(longPollingMaxCount,
                1) requests in all; only an HTTP 408 answer re-sends, on the same session
                (0x1014f8a2c: error code 40 = HTTP 408, 0x101506084). PIN poll: timeout fixed
                120 s (0x1014f5cc8), not re-sent. Our httpx read timeout is that + 10 s so the
                server's 408 arrives first; if httpx still times out locally the login ends, as
                re-sending then would be a request the app does not make.
  Android       QR poll (gg5.f.b → fg5.o.K): each request held longPollingIntervalSec (read
                timeout = that + 10 s); only a read timeout is retried, on the same session, up
                to longPollingMaxCount requests in all. PIN poll (gg5.f.a → fg5.o.J): a fixed
                120 s timeout (fg5.o.h) and one request; a timeout ends the login
                (device pin_poll_timeout = 120, src/android/config.py).
Any other error ends the login: no 5xx retry and no new session / QR code (both apps leave
regenerating the QR code to the user).

The app has Command classes only for the *ForSecure variants (CreateQrCodeForSecureCommand,
QrCodeLoginV2ForSecureCommand); createQrCode / qrCodeLoginV2 are what the Chrome extension
uses. Request field ids were read from the app's Thrift write() code.

Mac state is saved under ~/.line-client/native_*, Android tablet under ~/.line-client/android_*;
the Chrome client's files are not touched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ..common import token_store
from .client import NativeClient
from .device import MAC, Device
from .keychain import CurveKey, KeyChainError, save_db_key, save_keys, unwrap_key_chain
from .transport import NativeError, NativeTransport, _s

# Used only when createQrCodeForSecure omits longPollingIntervalSec / longPollingMaxCount: one
# request held 120 s (LINE for Android's long-poll client default, fg5.o).
DEFAULT_POLL_INTERVAL_S = 120
DEFAULT_POLL_COUNT = 1


@dataclass
class NativeLoginResult:
    mid: str
    access_token: str
    refresh_token: str | None
    token_v3: dict
    certificate: str | None
    e2ee_key_ids: list[int] = field(default_factory=list)
    e2ee_error: str | None = None
    encrypted_identity: str | None = None
    db_key_error: str | None = None
    server_time: int | None = None                       # getServerTime (ms) right after login, Mac
    post_login: dict | None = None                       # Device.post_login summary (Android)


def qr_url(callback_url: str, curve: CurveKey) -> str:
    """callbackUrl + secret + e2eeVersion (replacing any already present)."""
    parts = urlsplit(callback_url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k not in ("secret", "e2eeVersion")]
    query += [("secret", curve.public_b64), ("e2eeVersion", "1")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def token_v3_to_json(t: dict) -> dict:
    """TokenV3IssueResult (field ids) → the same JSON names the Chrome client stores."""
    policy = t.get(4) if isinstance(t.get(4), dict) else {}
    out = {
        "accessToken": _s(t.get(1)),
        "refreshToken": _s(t.get(2)),
        "durationUntilRefreshInSec": t.get(3),
        "refreshApiRetryPolicy": {"initialDelayInMillis": policy.get(1), "maxDelayInMillis": policy.get(2),
                                  "multiplier": policy.get(3), "jitterRate": policy.get(4)} if policy else None,
        "loginSessionId": _s(t.get(5)),
        "tokenIssueTimeEpochSec": t.get(6),
    }
    return {k: v for k, v in out.items() if v is not None}


class NativeQRLogin:
    def __init__(self, transport: NativeTransport | None = None,
                 status: Callable[[str], None] = print,
                 on_qr: Callable[[str], None] | None = None,
                 on_pin: Callable[[str], None] | None = None):
        self.t = transport or NativeTransport()
        self.device: Device = getattr(self.t, "device", None) or MAC
        self.status = status
        self.on_qr = on_qr or (lambda url: status(f"QR: {url}"))
        self.on_pin = on_pin or (lambda pin: status(f"PIN: {pin}  (enter it on your phone)"))
        self.curve: CurveKey | None = None
        self.poll_interval = DEFAULT_POLL_INTERVAL_S   # createQrCodeForSecure field 3
        self.poll_count = DEFAULT_POLL_COUNT           # createQrCodeForSecure field 2

    # ── service calls ──

    def _sqr(self, method: str, fields: list, **kw):
        return self.t.call(self.device.sqr_path, method, [[12, 1, fields]], **kw)

    def _long_poll(self, method: str, session_id: str, *, pin: bool = False) -> None:
        """Returns once the phone acted; raises otherwise (see the module docstring).

        Mac: re-sent on the same session only after HTTP 408, up to poll_count requests in all;
        the PIN poll (fixed 120 s) is never re-sent. A local httpx timeout ends the login.
        Android: the QR poll's read timeout is re-sent, up to poll_count requests in all; the
        PIN poll (fixed 120 s, gg5.f.a → fg5.o.J) is sent once."""
        d = self.device
        headers = {"x-line-access": session_id}
        on_408 = getattr(d, "long_poll_retry", "read_timeout") == "http_408"
        fixed = getattr(d, "pin_poll_timeout", None) if pin else None
        # Android's PIN poll runs under withTimeout(120 s) with no read timeout of its own
        # (fg5.o.J: u2.b(o.h, …), F() = 0): the limit is exactly 120 s, no margin
        timeout = fixed if (fixed and not on_408) else (fixed if fixed else self.poll_interval) + 10
        count = 1 if fixed else max(1, self.poll_count)
        for _ in range(count):
            try:
                self.t.call(d.sqr_lp_path, method, [[12, 1, [[11, 1, session_id]]]],
                            headers=headers, timeout=timeout)
                return
            except httpx.TimeoutException:
                if on_408:
                    raise TimeoutError(f"{method}: no answer within {timeout} s (not re-sent)") from None
                continue                                    # Android: nothing yet, same session again
            except NativeError as e:
                if on_408 and e.status == 408:
                    continue                                # Mac: server ended the hold, same session
                raise
        raise TimeoutError(f"{method}: no answer from the phone")

    def create_session(self) -> str:
        return _s(self.t.call(self.device.sqr_path, "createSession", [[12, 1, []]])[1])

    def create_qr_code(self, session_id: str) -> tuple[str, str | None]:
        """createQrCodeForSecure → (callbackUrl, nonce)."""
        res = self._sqr("createQrCodeForSecure", [[11, 1, session_id]])
        count, interval = res.get(2), res.get(3)            # live: 2 × 150 s
        if isinstance(interval, int) and interval > 0:
            self.poll_interval = interval
        if isinstance(count, int) and count > 0:
            self.poll_count = count
        # Mac: std::max with 120 / 1 (0x1014fd508–0x1014fd580); Android uses the values as given
        self.poll_interval = max(self.poll_interval, getattr(self.device, "long_poll_min_interval", 0))
        self.poll_count = max(self.poll_count, getattr(self.device, "long_poll_min_count", 1))
        return _s(res[1]), _s(res.get(4))

    def verify_certificate(self, session_id: str, cert: str) -> bool:
        """True when the server accepts the certificate (no PIN needed); False only for the declared
        error code 2 (VERIFICATION_FAILED: go to the PIN). Every other error is raised, as both apps
        end the login there (Mac 0x1014ff2e4 `_exCode == 2`, Android gg5.f.h)."""
        try:
            self._sqr("verifyCertificate", [[11, 1, session_id], [11, 2, cert]])
            return True
        except NativeError as e:
            if e.status is None and e.code == 2:
                self.status("verifyCertificate: code 2 → PIN")
                return False
            raise

    def create_pin_code(self, session_id: str) -> str:
        return _s(self._sqr("createPinCode", [[11, 1, session_id]])[1])

    def qr_code_login_v2(self, session_id: str, nonce: str | None) -> dict:
        fields = [[11, 1, session_id], [11, 2, self.device.system_name()], [11, 3, self.device.model_name()]]
        if self.device.auto_login_required is not None:      # Android true; Mac never sets it
            fields.append([2, 4, self.device.auto_login_required])
        if nonce:
            fields.append([11, 5, nonce])
        return self._sqr("qrCodeLoginV2ForSecure", fields)

    # ── flow ──

    def login(self) -> NativeLoginResult:
        """One QR code, one session. If it is not scanned in time the login fails; a new QR code
        is only made when the caller starts a new login."""
        self.device.pre_login(self.t)
        self.curve = CurveKey()
        session_id = self.create_session()
        callback, nonce = self.create_qr_code(session_id)
        self.status("Scan the QR code with LINE on your phone")
        self.on_qr(qr_url(callback, self.curve))
        self._long_poll("checkQrCodeVerified", session_id)
        self.status("QR code scanned")

        # Both apps always call verifyCertificate after the scan. LINE for Mac sends the saved
        # certificate ("" when none: SQSessionManager::login(cert), 0x1014f43f8 → 0x1014f5534);
        # LINE for Android always sends "" (eg5.q0.w7). Skipping the call makes the server answer
        # createPinCode with code 100 "QR code has expired".
        cert_file = self.device.cert_file
        cert = ""
        if self.device.send_saved_certificate and cert_file.exists():
            cert = cert_file.read_text(encoding="utf-8").strip()
        if self.verify_certificate(session_id, cert):
            self.status("Certificate accepted, no PIN needed")
        else:
            if cert:
                # Rejected (e.g. its session was logged out): drop it so later logins don't keep
                # presenting a dead certificate.
                cert_file.unlink(missing_ok=True)
                self.status("Saved certificate rejected and deleted")
            self.on_pin(self.create_pin_code(session_id))
            self._long_poll("checkPinCodeVerified", session_id, pin=True)
            self.status("PIN confirmed")

        return self._finish(self.qr_code_login_v2(session_id, nonce))

    def _finish(self, res: dict) -> NativeLoginResult:
        token_v3 = token_v3_to_json(res.get(3) or {})
        access = token_v3.get("accessToken") or _s(res.get(2))
        if not access:
            raise NativeError("qrCodeLoginV2", message="no access token in the login result")
        mid = _s(res.get(4))
        cert = (_s(res.get(1)) or "").strip() or None      # Mac stores it trimmed (0x100425db8)
        d = self.device
        if cert and d.send_saved_certificate:              # Android never presents it again
            d.cert_file.parent.mkdir(parents=True, exist_ok=True)
            d.cert_file.write_text(cert, encoding="utf-8")
            d.cert_file.chmod(0o600)

        token_store.save_token_v3(token_v3 or {"accessToken": access}, mid=mid, path=d.tokens_file)
        rec = token_store.load(d.tokens_file)
        rec.update({"device_type": d.device_type, "app": d.app_name(), "login_at": time.time()})
        token_store.save(rec, d.tokens_file)

        result = NativeLoginResult(mid=mid, access_token=access, refresh_token=token_v3.get("refreshToken"),
                                   token_v3=token_v3, certificate=cert)
        meta = res.get(10) or {}
        if meta:
            try:
                keys = unwrap_key_chain(self.curve, meta, strict=getattr(d, "keychain_strict", False))
                save_keys(mid, keys, d.e2ee_keys_file)
                result.e2ee_key_ids = sorted(keys)
                self.status(f"E2EE keys saved (keyIds {result.e2ee_key_ids})")
            except KeyChainError as e:
                result.e2ee_error = str(e)
                self.status(f"E2EE key chain not saved: {e}")
        else:
            result.e2ee_error = "login result had no metaData"

        if not d.fetch_db_key:
            # LINE for Android: the post-login sync (getProfile → bulkGetSetting → getConfigurations
            # → getSettings, Device.post_login); the base Device does nothing
            result.post_login = d.post_login(self.t, result, self.status)
            self.status(f"Logged in as {mid}")
            return result
        try:
            client = NativeClient(access, mid, refresh_token=result.refresh_token,
                                  token_v3=token_v3, transport=self.t, e2ee=False)
            db_key = client.get_encrypted_identity()
            if db_key:
                save_db_key(mid, db_key, d.db_keys_file)
                result.encrypted_identity = db_key
                self.status(f"DB key saved ({len(db_key)} chars)")
            else:
                result.db_key_error = "getEncryptedIdentity returned empty"
        except NativeError as e:
            result.db_key_error = str(e)
            self.status(f"DB key not saved: {e}")
        # LINE for Mac SessionManager: getEncryptedIdentity first (0x10150d76c), and only on its
        # success branch with a non-empty key requestServerTime → TalkService getServerTime
        # (0x10150e0a8 / 0x10150e0b4; GetServerTimeCommand service 0, pargs without fields,
        # 0x102cc5688). The rest of the session start (getProfiles(2) → getE2EEPublicKeys →
        # onLogin getConfigurations(…, 0)) runs when the account is opened (backend._mac_startup).
        if result.encrypted_identity and getattr(d, "server_time_after_login", False):
            try:
                result.server_time = client.get_server_time()
            except NativeError as e:
                self.status(f"getServerTime failed: {e}")

        self.status(f"Logged in as {mid}")
        return result
