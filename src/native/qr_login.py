"""
QR login as the native LINE for Mac app (SecondaryQrCodeLoginService, Thrift Compact on legy).

    1  createSession                       → authSessionId
    2  createQrCodeForSecure(authSessionId) → { 1 callbackUrl, 2 longPollingMaxCount,
                                             3 longPollingIntervalSec, 4 nonce }
                                          QR = callbackUrl?secret=<curve pub>&e2eeVersion=1
    3  checkQrCodeVerified   (long poll on /acct/lp/lgn/sq/v1, X-Line-Access: authSessionId, X-LST)
    4  verifyCertificate(authSessionId, saved certificate)
       └ fails / none saved → createPinCode → show PIN → checkPinCodeVerified (long poll)
    5  qrCodeLoginV2ForSecure(1 authSessionId, 2 systemName, 3 modelName,
                              4 autoLoginIsRequired, 5 nonce)
         → QrCodeLoginV2Response { 1 certificate, 3 tokenV3IssueResult, 4 mid, 10 metaData }

The app has Command classes only for the *ForSecure variants (CreateQrCodeForSecureCommand,
QrCodeLoginV2ForSecureCommand); createQrCode / qrCodeLoginV2 are what the Chrome extension
uses. Request field ids were read from the app's Thrift write() code.

Everything is saved under ~/.line-client/native_* — the Chrome client's files are not touched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ..auth import token_store
from . import config
from .keychain import CurveKey, KeyChainError, save_keys, unwrap_key_chain
from .transport import NativeError, NativeTransport, _s

QR_LIFETIME_S = 300          # fallback; the server sends longPollingMaxCount × IntervalSec
PIN_LIFETIME_S = 180


@dataclass
class NativeLoginResult:
    mid: str
    access_token: str
    refresh_token: str | None
    token_v3: dict
    certificate: str | None
    e2ee_key_ids: list[int] = field(default_factory=list)
    e2ee_error: str | None = None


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
        self.status = status
        self.on_qr = on_qr or (lambda url: status(f"QR: {url}"))
        self.on_pin = on_pin or (lambda pin: status(f"PIN: {pin}  (enter it on your phone)"))
        self.curve: CurveKey | None = None
        self.poll_ms = config.LONG_POLL_MS          # replaced by createQrCodeForSecure's values
        self.qr_lifetime = QR_LIFETIME_S

    # ── service calls ──

    def _sqr(self, method: str, fields: list, **kw):
        return self.t.call(config.SQR_PATH, method, [[12, 1, fields]], **kw)

    def _long_poll(self, method: str, session_id: str, deadline: float) -> bool:
        """True once the phone acted; False when the QR / PIN lifetime ran out."""
        headers = {"x-line-access": session_id, "x-lst": str(self.poll_ms)}
        while time.time() < deadline:
            try:
                self.t.call(config.SQR_LP_PATH, method, [[12, 1, [[11, 1, session_id]]]],
                            headers=headers, timeout=self.poll_ms / 1000 + 10)
                return True
            except httpx.TimeoutException:
                continue                                    # nothing yet: poll again
            except NativeError as e:
                if e.status and e.status >= 500:
                    time.sleep(2)
                    continue
                self.status(f"{method}: {e}")
                return False
        return False

    def create_session(self) -> str:
        return _s(self.t.call(config.SQR_PATH, "createSession", [[12, 1, []]])[1])

    def create_qr_code(self, session_id: str) -> tuple[str, str | None]:
        """createQrCodeForSecure → (callbackUrl, nonce)."""
        res = self._sqr("createQrCodeForSecure", [[11, 1, session_id]])
        count, interval = res.get(2), res.get(3)            # live: 2 × 150 s
        if isinstance(interval, int) and interval > 0:
            self.poll_ms = interval * 1000
            if isinstance(count, int) and count > 0:
                self.qr_lifetime = count * interval
        return _s(res[1]), _s(res.get(4))

    def verify_certificate(self, session_id: str, cert: str) -> bool:
        try:
            self._sqr("verifyCertificate", [[11, 1, session_id], [11, 2, cert]])
            return True
        except NativeError:
            return False

    def create_pin_code(self, session_id: str) -> str:
        return _s(self._sqr("createPinCode", [[11, 1, session_id]])[1])

    def qr_code_login_v2(self, session_id: str, nonce: str | None) -> dict:
        fields = [[11, 1, session_id], [11, 2, config.computer_name()], [11, 3, config.MODEL_NAME],
                  [2, 4, True]]
        if nonce:
            fields.append([11, 5, nonce])
        return self._sqr("qrCodeLoginV2ForSecure", fields)

    # ── flow ──

    def login(self, attempts: int = 3) -> NativeLoginResult:
        session_id = nonce = None
        for attempt in range(1, attempts + 1):
            self.curve = CurveKey()
            session_id = self.create_session()
            callback, nonce = self.create_qr_code(session_id)
            url = qr_url(callback, self.curve)
            self.status(f"Scan the QR code with LINE on your phone (attempt {attempt}/{attempts})")
            self.on_qr(url)
            if self._long_poll("checkQrCodeVerified", session_id, time.time() + self.qr_lifetime):
                break
            self.status("QR code expired, making a new one")
        else:
            raise TimeoutError("QR code was not scanned")
        self.status("QR code scanned")

        cert = config.CERT_FILE.read_text().strip() if config.CERT_FILE.exists() else None
        if cert and self.verify_certificate(session_id, cert):
            self.status("Certificate accepted, no PIN needed")
        else:
            self.on_pin(self.create_pin_code(session_id))
            if not self._long_poll("checkPinCodeVerified", session_id, time.time() + PIN_LIFETIME_S):
                raise TimeoutError("PIN was not confirmed on the phone")
            self.status("PIN confirmed")

        return self._finish(self.qr_code_login_v2(session_id, nonce))

    def _finish(self, res: dict) -> NativeLoginResult:
        token_v3 = token_v3_to_json(res.get(3) or {})
        access = token_v3.get("accessToken") or _s(res.get(2))
        if not access:
            raise NativeError("qrCodeLoginV2", message="no access token in the login result")
        mid = _s(res.get(4))
        cert = _s(res.get(1))
        if cert:
            config.CERT_FILE.parent.mkdir(parents=True, exist_ok=True)
            config.CERT_FILE.write_text(cert)
            config.CERT_FILE.chmod(0o600)

        token_store.save_token_v3(token_v3 or {"accessToken": access}, mid=mid, path=config.TOKENS_FILE)
        rec = token_store.load(config.TOKENS_FILE)
        rec.update({"device_type": config.DEVICE_TYPE, "app": config.app_name()})
        token_store.save(rec, config.TOKENS_FILE)

        result = NativeLoginResult(mid=mid, access_token=access, refresh_token=token_v3.get("refreshToken"),
                                   token_v3=token_v3, certificate=cert)
        meta = res.get(10) or {}
        if meta:
            try:
                keys = unwrap_key_chain(self.curve, meta)
                save_keys(mid, keys)
                result.e2ee_key_ids = sorted(keys)
                self.status(f"E2EE keys saved (keyIds {result.e2ee_key_ids})")
            except KeyChainError as e:
                result.e2ee_error = str(e)
                self.status(f"E2EE key chain not saved: {e}")
        else:
            result.e2ee_error = "login result had no metaData"
        self.status(f"Logged in as {mid}")
        return result
