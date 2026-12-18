"""
LINE QR Login via Chrome Gateway.

Complete flow:
  createSession → createQrCode → checkQrCodeVerified →
  verifyCertificate → createPinCode → checkPinCodeVerified →
  qrCodeLoginV2 → token

Usage:
    from src.chrome.qr_login import QRLogin
    
    login = QRLogin(signer)
    result = login.run(on_qr=callback, on_pin=callback)
"""

import json
import os
import stat
import time
import base64
import urllib.parse
import requests
from pathlib import Path

BASE = "https://line-chrome-gw.line-apps.com"
CACHE_DIR = Path.home() / ".line-client"

from . import eol
from . import browser as _browser

# Same headers as the extension's gateway calls (no access token before login)
HEADERS = _browser.gateway_headers(None, "3.7.2")

SQR = "/api/talk/thrift/LoginQrCode/SecondaryQrCodeLoginService"
POLL = "/api/talk/thrift/LoginQrCode/SecondaryQrCodeLoginPermitNoticeService"


class QRLoginResult:
    def __init__(self, auth_token, refresh_token, mid, certificate=None, metadata=None, e2ee_key_ids=None):
        self.auth_token = auth_token
        self.refresh_token = refresh_token
        self.mid = mid
        self.certificate = certificate
        self.metadata = metadata
        self.e2ee_key_ids = e2ee_key_ids or []


class QRLogin:
    def __init__(self, signer):
        self.signer = signer
        # One session for the whole flow, like the browser: the gateway may set cookies
        # (e.g. `lct`, used by the extension's SSE and sent with every gateway call).
        self.session = eol.Session()
        self.cookie_log: list[tuple[str, list[str]]] = []   # (step, cookie names set)
        _browser.prepare_session(self.session)

    @staticmethod
    def _with_hmac(headers: dict, hmac: str) -> dict:
        out = {}
        for k, v in headers.items():
            if k == "x-lal":
                out["x-hmac"] = hmac
            out[k] = v
        return out

    def _post(self, path, data, extra_headers=None, timeout=10, no_origin=False):
        body = json.dumps(data)
        headers = self._with_hmac(HEADERS, self.signer.sign("", path, body))
        if no_origin:
            headers.pop("origin", None)
        if extra_headers:
            headers.update(extra_headers)
        r = self.session.post(BASE + path, data=body, headers=headers, timeout=timeout)
        self._note_cookies(path, r)
        return r

    def _note_cookies(self, path, r):
        names = sorted({c.name for c in r.cookies})
        if names:
            self.cookie_log.append((path.rsplit("/", 1)[-1], names))

    def _profile_mid(self, auth_token):
        """mid as the rest of the client sees it (3.7.2 takes it from getProfile, not qrCodeLoginV2)."""
        path = "/api/talk/thrift/Talk/TalkService/getProfile"
        body = "[]"
        headers = self._with_hmac(_browser.gateway_headers(auth_token, "3.7.2"), self.signer.sign(auth_token, path, body))
        try:
            r = self.session.post(BASE + path, data=body, headers=headers, timeout=15)
            self._note_cookies(path, r)
            return (r.json().get("data") or {}).get("mid")
        except Exception:
            return None

    def run(self, on_qr=None, on_pin=None, on_status=None, max_attempts=3):
        """Run the QR login flow (see _run). Always releases the LTSM curve key."""
        self._curve_key = None
        try:
            return self._run(on_qr, on_pin, on_status, max_attempts)
        finally:
            if self._curve_key is not None:
                try:
                    self.signer.ltsm("key_free", key=self._curve_key)
                except Exception:
                    pass
                self._curve_key = None

    def _run(self, on_qr=None, on_pin=None, on_status=None, max_attempts=3):
        """
        Run the QR login flow.

        Args:
            on_qr: callback(qr_url: str) — called with the QR URL to display/send
            on_pin: callback(pin: str) — called with the PIN code to show user
            on_status: callback(msg: str) — called with status updates
            max_attempts: number of QR regeneration attempts

        Returns:
            QRLoginResult on success, None on failure
        """
        def status(msg):
            if on_status:
                on_status(msg)

        scanned = False
        for attempt in range(max_attempts):
            # E2EE keypair — generated inside the LTSM WASM so the key chain the phone
            # sends back can be unwrapped there (same as the extension's curveKeyGenerate).
            if self._curve_key is not None:
                self.signer.ltsm("key_free", key=self._curve_key)
            self._curve_key = self.signer.ltsm("curve_generate")
            public_key_b64 = self.signer.ltsm("key_public", key=self._curve_key)

            # Create session
            r = self._post(f"{SQR}/createSession", [{}])
            resp = r.json()
            if resp.get("code") != 0:
                status(f"createSession failed: {resp}")
                continue
            session_id = resp["data"]["authSessionId"]

            # Create QR
            r = self._post(f"{SQR}/createQrCode", [{"authSessionId": session_id}])
            resp = r.json()
            if resp.get("code") != 0:
                status(f"createQrCode failed: {resp}")
                continue
            callback_url = resp["data"]["callbackUrl"]
            lp_interval_ms = int(resp["data"].get("longPollingIntervalSec") or 150) * 1000
            lp_max_count = int(resp["data"].get("longPollingMaxCount") or 30)
            # Same as 3.7.2: new URL(cb).searchParams.set("secret", ...).set("e2eeVersion", "1")
            parts = urllib.parse.urlsplit(callback_url)
            query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                     if k not in ("secret", "e2eeVersion")]
            query += [("secret", public_key_b64), ("e2eeVersion", "1")]
            qr_url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))

            # Deliver QR
            if on_qr:
                on_qr(qr_url)
            status(f"QR ready (attempt {attempt + 1}/{max_attempts})")

            # Poll for scan
            for i in range(lp_max_count):
                try:
                    t0 = time.time()
                    r = self._post(
                        f"{POLL}/checkQrCodeVerified",
                        [{"authSessionId": session_id}],
                        extra_headers={"X-LST": str(lp_interval_ms), "X-Line-Session-ID": session_id, "Referer": ""},
                        timeout=lp_interval_ms / 1000 + 10, no_origin=True,
                    )
                    elapsed = time.time() - t0
                    resp = r.json()

                    if resp.get("code") == 0 and elapsed > 1:
                        scanned = True
                        break
                    elif resp.get("code") == 0:
                        time.sleep(2)
                    elif resp.get("code") == 10051:
                        break
                except requests.exceptions.ReadTimeout:
                    continue

            if scanned:
                break
            status("QR expired, regenerating...")

        if not scanned:
            status("Failed after all attempts")
            return None

        status("QR scanned!")

        # verifyCertificate (REQUIRED state transition)
        cert_file = CACHE_DIR / "sqr_cert"
        cert = cert_file.read_text(encoding="utf-8").strip() if cert_file.exists() else ""
        r = self._post(f"{SQR}/verifyCertificate",
                       [{"authSessionId": session_id, "certificate": cert}])
        resp = r.json()
        need_pin = resp.get("code") != 0

        if need_pin:
            # createPinCode
            r = self._post(f"{SQR}/createPinCode", [{"authSessionId": session_id}])
            resp = r.json()
            pin = resp.get("data", {}).get("pinCode")

            if not pin:
                status(f"createPinCode failed: {resp}")
                return None

            # Deliver PIN immediately
            if on_pin:
                on_pin(pin)
            status(f"PIN: {pin}")

            # Wait for PIN verification
            for i in range(10):
                try:
                    r = self._post(
                        f"{POLL}/checkPinCodeVerified",
                        [{"authSessionId": session_id}],
                        extra_headers={"X-LST": "110000", "X-Line-Session-ID": session_id, "Referer": ""},
                        timeout=120, no_origin=True,
                    )
                    if r.json().get("code") == 0:
                        status("PIN verified!")
                        break
                except requests.exceptions.ReadTimeout:
                    continue
        else:
            status("Certificate verified (no PIN needed)")

        # Login
        r = self._post(f"{SQR}/qrCodeLoginV2",
                       [{"authSessionId": session_id, "systemName": "CHROMEOS",
                         "modelName": "CHROME", "autoLoginIsRequired": False}])
        data = r.json().get("data", {})
        token_v3 = data.get("tokenV3IssueResult", {})
        auth_token = token_v3.get("accessToken")

        if not auth_token:
            status(f"Login failed: {json.dumps(data)[:200]}")
            return None

        # Save certificate
        cert_new = data.get("certificate")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(CACHE_DIR, stat.S_IRWXU)  # 0700

        if cert_new:
            cert_path = CACHE_DIR / "sqr_cert"
            cert_path.write_text(cert_new, encoding="utf-8")
            os.chmod(cert_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600

        # E2EE: unwrap the key chain the phone sent (metaData) and persist our private keys
        e2ee_key_ids = []
        meta = data.get("metaData") or {}
        mid = self._profile_mid(auth_token) or data.get("mid")
        if "keyId" in meta:
            from .e2ee import unwrap_login_key_chain, save_stored_keys
            try:
                if not mid:
                    raise RuntimeError("could not determine mid (getProfile failed)")
                keys = unwrap_login_key_chain(self.signer, self._curve_key, meta)
                save_stored_keys(mid, keys)
                e2ee_key_ids = sorted(keys)
                status(f"E2EE keys saved (keyIds {e2ee_key_ids})")
            except Exception as e:
                status(f"⚠ E2EE key chain unwrap failed: {e}")
        else:
            status(f"⚠ No E2EE key chain in login response (errorCode={meta.get('errorCode')})")

        # Save tokens
        result = QRLoginResult(
            auth_token=auth_token,
            refresh_token=token_v3.get("refreshToken"),
            mid=mid,
            certificate=cert_new,
            metadata=data.get("metaData"),
            e2ee_key_ids=e2ee_key_ids,
        )
        result.token_v3 = token_v3

        from ..common.token_store import save_token_v3, TOKENS_FILE
        TOKENS_FILE.unlink(missing_ok=True)          # a new login replaces the old record entirely
        save_token_v3(token_v3, mid=result.mid)      # full tokenV3IssueResult, needed to refresh
        from ..common.token_store import cookies_to_list, save_cookies
        cookies = cookies_to_list(self.session.cookies)
        save_cookies(cookies)
        result.cookies = cookies
        if self.cookie_log:
            status("Cookies set by: " + "; ".join(f"{step} → {', '.join(n)}" for step, n in self.cookie_log))
        else:
            status("No cookies were set during login")

        status(f"Logged in! MID: {result.mid}")
        return result
