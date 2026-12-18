"""
Chrome platform for `Account`: LineChromeClient behind the Backend interface, plus the
Chrome login / logout (tokens in ~/.line-client/tokens.json, E2EE keys, sqr_cert).
"""

from __future__ import annotations

import json
from pathlib import Path

from ..account.backend import Backend, LineError, NotLoggedIn, Platform
from . import eol
from .client import APIError, LineChromeClient
from .hmac import HmacSigner

TOKENS_FILE = Path.home() / ".line-client" / "tokens.json"
CERT_FILE = TOKENS_FILE.parent / "sqr_cert"

_signer: HmacSigner | None = None


def signer() -> HmacSigner:
    """One Node signer / LTSM process shared by the client and the login flow."""
    global _signer
    if _signer is None:
        _signer = HmacSigner(mode="server")
    return _signer


def _aligned(mids: list[str], items: list) -> dict[str, dict]:
    return {m: x for m, x in zip(mids, items or []) if x}


class ChromeBackend(Backend):
    platform = "chrome"

    def __init__(self, client: LineChromeClient):
        self.c = client

    @property
    def mid(self) -> str:
        return self.c.mid

    @property
    def profile(self) -> dict:
        return self.c.profile or {}

    @property
    def e2ee_enabled(self) -> bool:
        return bool(self.c.e2ee)

    def all_contact_ids(self) -> list[str]:
        return self.c.get_all_contact_ids()

    def contacts(self, mids, force=False):
        return _aligned(mids, self.c.get_contacts(mids, forcibly=force)) if mids else {}

    def all_chat_mids(self, include_invited=False):
        res = self.c.get_all_chat_mids() or {}
        return list(res.get("memberChatMids") or []) + (list(res.get("invitedChatMids") or []) if include_invited else [])

    def groups(self, chat_mids, force=False):
        return _aligned(chat_mids, self.c.get_groups(chat_mids, forcibly=force)) if chat_mids else {}

    def message_boxes(self):
        return self.c.get_message_boxes(count=self.c._config_limit("function.limit.sync.messageboxes", 100))

    def message_box(self, chat_id):
        res = self.c.get_message_boxes_by_ids([chat_id]) or {}
        return (res.get("messageBoxesByIds") or {}).get(chat_id)

    def recent_messages(self, chat_id):
        return self.c.get_recent_messages(chat_id)

    def previous_messages(self, chat_id, anchor, count=50):
        return self.c.get_previous_messages(chat_id, anchor["id"],
                                            anchor.get("deliveredTime") or anchor.get("createdTime"), count)

    def read_ranges(self, chat_id):
        res = self.c.get_message_read_range([chat_id])
        items = res if isinstance(res, list) else (res or {}).get("messageReadRanges") or [res or {}]
        ranges = {}
        for item in items:
            if isinstance(item, dict) and item.get("chatId", chat_id) == chat_id:
                ranges = item.get("ranges") or {}
        return ranges

    def send_chat_checked(self, chat_id, message_id):
        self.c.send_chat_checked(chat_id, message_id)

    def compose_mentions(self, parts):
        return self.c.compose_mentions(parts)

    def send_text(self, chat_id, text, metadata, reply_to):
        return self.c.send_message(chat_id, text, content_metadata=metadata, reply_to=reply_to)

    def is_e2ee_chat(self, chat_id):
        return bool(self.c.e2ee and self.c.e2ee.negotiate(chat_id))

    def unsend(self, message_id):
        self.c.unsend_message(message_id)

    def unsend_time_limit_ms(self):
        return self.c._config_limit("function.chatroom.message.unsend.timelimit", 24 * 60 * 60 * 1000)

    def send_media(self, chat_id, data, name, quality, as_file):
        return self.c.send_media(chat_id, data, name, photo_resolution=quality, as_file=as_file)

    def media_object_info(self, message):
        return self.c.media_object_info(message)

    def download_media(self, message, preview):
        return self.c.download_media(message, preview=preview)

    @staticmethod
    def translate(e):
        if not isinstance(e, APIError):
            return e
        detail = e.data.get("reason") if isinstance(e.data, dict) else None
        code = e.data.get("code") if isinstance(e.data, dict) else e.code
        # REQUEST_NEED_LOGIN, AUTH_INVALID_REQUEST (refresh token dead), NOT_AUTHORIZED_DEVICE,
        # MUST_REFRESH_V3_TOKEN that could not be refreshed
        if e.code in (10004, 10201) or code in (1, 8, 119):
            return LineError(f"LINE session expired ({code}: {detail or e.api_message})", code, need_login=True)
        return LineError(f"LINE API error {code}: {detail or e.api_message}", code)


class ChromePlatform(Platform):
    name = "chrome"
    label = "LINE Chrome extension 3.7.2"

    def has_saved_login(self) -> bool:
        return TOKENS_FILE.exists()

    def translate(self, e):
        return ChromeBackend.translate(e)

    def check(self) -> None:
        eol.check()

    def notice(self) -> str | None:
        return eol.notice()

    def open(self) -> ChromeBackend:
        eol.check()
        if not TOKENS_FILE.exists():
            raise NotLoggedIn("Not logged in")
        from ..common.token_store import is_legacy, load, save_cookies, save_token_v3
        rec = load(TOKENS_FILE)
        if is_legacy(rec):
            # Logged in by an older version: no gateway cookies / full token record were kept, so
            # requests would not look like the extension's. Log that session out, ask for a new login.
            info = self.logout(None)
            where = "server + local" if info.get("logged_out_on_server") else "local"
            raise NotLoggedIn("This LINE session was created by an older version of this tool and "
                              f"has been logged out ({where}). Please log in again")
        c = LineChromeClient(auth_token=rec["auth_token"], signer=signer(),
                             refresh_token=rec.get("refresh_token"), token_v3=rec.get("token_v3"),
                             on_token_refresh=lambda v3: save_token_v3(v3, path=TOKENS_FILE),
                             cookies=rec.get("cookies"),
                             on_cookies_update=lambda ck: save_cookies(ck, path=TOKENS_FILE))
        if not c.mid:
            raise NotLoggedIn("LINE session expired and could not be refreshed")
        return ChromeBackend(c)

    def login_flow(self):
        eol.check()
        from .qr_login import QRLogin
        return lambda on_qr, on_pin, on_status: QRLogin(signer()).run(on_qr=on_qr, on_pin=on_pin,
                                                                      on_status=on_status)

    def logout(self, backend, forget_certificate=False):
        """logoutV2 (errors ignored like the extension), then always clean up locally."""
        from .e2ee import remove_stored_keys
        result = {"logged_out_on_server": False}
        mid = None
        try:
            if TOKENS_FILE.exists():
                rec = json.loads(TOKENS_FILE.read_text(encoding="utf-8"))
                mid = rec.get("mid")
                c = backend.c if isinstance(backend, ChromeBackend) else LineChromeClient(
                    auth_token=rec.get("auth_token"), signer=signer(), e2ee=False, cookies=rec.get("cookies"))
                mid = c.mid or mid
                try:
                    c.logout()  # AuthService/logoutV2
                    result["logged_out_on_server"] = True
                except Exception as e:
                    result["server_note"] = f"logoutV2: {e} (token probably already invalid)"
        except Exception as e:
            result["server_note"] = str(e)
        finally:
            # local cleanup always runs (extension: cookies removed, store/E2EE reset)
            removed = []
            if TOKENS_FILE.exists():
                TOKENS_FILE.unlink()
                removed.append("token")
            if mid and remove_stored_keys(mid):
                removed.append("e2ee_keys")
            if forget_certificate and CERT_FILE.exists():
                CERT_FILE.unlink()
                removed.append("login_certificate")
            try:
                signer().ltsm("reset")
            except Exception:
                pass
            result["removed"] = removed
            result["certificate_kept"] = CERT_FILE.exists()
        return result
