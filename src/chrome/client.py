"""
LINE Chrome Gateway Client — JSON API.

The LINE Chrome extension uses a JSON-based REST API at line-chrome-gw.line-apps.com,
NOT the Thrift binary protocol. This is dramatically simpler.

Usage:
    client = LineChromeClient(auth_token="your_jwt_token")
    profile = client.get_profile()
    client.send_message("recipient_mid", "Hello!")
    
    for event in client.poll():
        print(event)
"""

import json
import random
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import requests
from typing import Callable
from . import eol
from .hmac import HmacSigner
from . import browser


BASE_URL = "https://line-chrome-gw.line-apps.com"
OBS_BASE = "https://obs.line-apps.com"   # getServerBaseUrl("obs") default in 3.7.2
CHROME_VERSION = "3.7.2"
OBS_APPLICATION = f"CHROMEOS\t{CHROME_VERSION}\tChrome_OS\t"
MEDIA_CONTENT_TYPES = {1: "image", 2: "video", 3: "audio", 14: "file"}

# Operation types handled by the 3.7.2 extension (vU / OpType)
OP = {
    "END_OF_OPERATION": 0, "UPDATE_PROFILE": 1, "NOTIFIED_UPDATE_PROFILE": 2, "ADD_CONTACT": 4,
    "BLOCK_CONTACT": 6, "UNBLOCK_CONTACT": 7, "NOTIFIED_RECOMMEND_CONTACT": 8, "NOTIFIED_INVITE_INTO_ROOM": 22,
    "SEND_MESSAGE": 25, "RECEIVE_MESSAGE": 26, "NOTIFIED_UNREGISTER_USER": 33, "UPDATE_SETTINGS": 36,
    "SEND_CHAT_CHECKED": 40, "SEND_CHAT_REMOVED": 41, "NOTIFIED_FORCE_SYNC": 42, "SEND_CONTENT": 43,
    "NOTIFIED_UPDATE_PURCHASES": 47, "DUMMY": 48, "UPDATE_CONTACT": 49, "NOTIFIED_READ_MESSAGE": 55,
    "NOTIFIED_JOIN_CHAT": 60, "NOTIFIED_LEAVE_CHAT": 61, "DESTROY_MESSAGE": 64, "NOTIFIED_DESTROY_MESSAGE": 65,
    "REGISTER_E2EE_PUBLICKEY": 72, "CREATE_CHAT": 120, "UPDATE_CHAT": 121, "NOTIFIED_UPDATE_CHAT": 122,
    "INVITE_INTO_CHAT": 123, "NOTIFIED_INVITE_INTO_CHAT": 124, "CANCEL_CHAT_INVITATION": 125,
    "NOTIFIED_CANCEL_CHAT_INVITATION": 126, "DELETE_SELF_FROM_CHAT": 127, "NOTIFIED_DELETE_SELF_FROM_CHAT": 128,
    "ACCEPT_CHAT_INVITATION": 129, "NOTIFIED_ACCEPT_CHAT_INVITATION": 130, "REJECT_CHAT_INVITATION": 131,
    "DELETE_OTHER_FROM_CHAT": 132, "NOTIFIED_DELETE_OTHER_FROM_CHAT": 133, "SEND_CHAT_HIDDEN": 137,
    "SEND_REACTION": 139, "NOTIFIED_SEND_REACTION": 140,
}
OP_NAME = {v: k for k, v in OP.items()}
MEDIA_SID = {1: "emi", 2: "emv", 3: "ema", 14: "emf"}  # V2 object service ids
TALK_BASE = f"{BASE_URL}/api/talk/thrift/Talk/TalkService"

# SyncReason enum (3.7.2 `DU`): the extension appends one to most read calls.
SYNC_UNKNOWN = 1
SYNC_INITIALIZATION = 2

# 3.7.2 runs batched reads through a pool of at most 3 concurrent requests, no extra delay.
MAX_CONCURRENCY = 3
DEFAULT_PAGE_SIZE = 50
POLL_BASE = f"{BASE_URL}/api/talk/thrift/Talk"


class LineChromeClient:
    """LINE client using the Chrome extension gateway (JSON API)."""

    def __init__(self, auth_token: str, hmac_mode: str = "server", e2ee: bool | None = None,
                 signer: HmacSigner | None = None, refresh_token: str | None = None,
                 token_v3: dict | None = None, on_token_refresh: Callable[[dict], None] | None = None,
                 cookies: list[dict] | None = None, on_cookies_update: Callable[[list], None] | None = None):
        """
        e2ee: True  = require E2EE keys (raise if missing),
              None = use E2EE if keys from QR login are stored (default),
              False = never encrypt/decrypt.
        """
        self.auth_token = auth_token
        self.token_v3: dict = dict(token_v3 or {})
        if refresh_token and not self.token_v3.get("refreshToken"):
            self.token_v3["refreshToken"] = refresh_token
        self.token_v3.setdefault("accessToken", auth_token)
        self.on_token_refresh = on_token_refresh
        self._refresh_lock = threading.Lock()
        self._msg_seq = int(time.time())
        self._session = eol.Session()
        # Gateway cookies (e.g. `lct`): the extension's browser sends them with every gateway
        # request (axios withCredentials) and they authenticate its SSE stream.
        from ..common.token_store import load_cookies_into
        browser.prepare_session(self._session)
        load_cookies_into(self._session.cookies, cookies)
        browser.set_access_cookie(self._session.cookies, auth_token)   # lct = access token
        self.on_cookies_update = on_cookies_update
        self._token_generation = 0
        self._sse_resp = None
        self._partial_syncs: dict = {}
        self._extra_rev: dict = {}
        self._running = False
        self.revision = 0
        self.mid: str | None = None
        self.profile: dict | None = None
        self.config_map: dict = {}
        self._contact_cache: dict[str, dict] = {}
        self._chat_cache: dict[str, dict] = {}
        self._hmac = signer or HmacSigner(mode=hmac_mode)

        # Init
        self._init_profile()
        self.e2ee = None
        if e2ee is True and not self.mid:
            raise RuntimeError("E2EE required but getProfile failed (token expired?)")
        if e2ee is not False and self.mid:
            self._init_e2ee(required=bool(e2ee))

    @property
    def _headers(self) -> dict:
        """Gateway headers exactly as the extension's Chrome sends them (see src/chrome/browser.py)."""
        return browser.gateway_headers(self.auth_token, CHROME_VERSION)

    def _gateway_request_headers(self, hmac: str) -> dict:
        """Chrome order: … user-agent, x-hmac, x-lal, x-line-access, x-line-chrome-version."""
        out = {}
        for k, v in self._headers.items():
            if k == "x-lal":
                out["x-hmac"] = hmac
            out[k] = v
        return out

    def _next_seq(self) -> int:
        self._msg_seq += 1
        return self._msg_seq

    def _sign_request(self, path: str, body: str) -> str:
        """Compute X-Hmac for a request."""
        return self._hmac.sign(self.auth_token, path, body)

    # 3.7.2 axios retry: retryCount 3, retryDelay 1s doubling (max 30s), on network
    # errors, HTTP >= 500, gateway UNKNOWN_ERROR (99999) or TalkException SHOULD_RETRY (115).
    RETRY_COUNT = 3
    RETRY_DELAY = 1.0

    @staticmethod
    def _should_retry(resp, data) -> bool:
        if resp is None or resp.status_code >= 500:
            return True
        if not isinstance(data, dict):
            return False
        if data.get("code") == 99999:
            return True
        inner = data.get("data")
        return isinstance(inner, dict) and inner.get("code") == 115

    def _post_json(self, path: str, params: list | dict | None, timeout: int = 30) -> dict:
        """POST to the gateway and return the JSON envelope {code, message, data}.

        TalkExceptions come back as HTTP 4xx *with* a JSON body (e.g. 400 +
        {"code":10051,"data":{"code":82,...}}), so the body must be parsed
        before looking at the HTTP status. Transient failures are retried like
        the extension does (same body, so the same reqSeq).
        """
        body = json.dumps(params if params is not None else [])
        delay = self.RETRY_DELAY
        for attempt in range(self.RETRY_COUNT + 1):
            headers = self._gateway_request_headers(self._sign_request(path, body))
            resp = data = None
            try:
                resp = self._session.post(BASE_URL + path, data=body, headers=headers, timeout=timeout)
                self._check_new_cookies(resp)
                try:
                    data = resp.json()
                except ValueError:
                    data = None
            except (requests.ConnectionError, requests.Timeout):
                if attempt == self.RETRY_COUNT:
                    raise
            if attempt < self.RETRY_COUNT and self._should_retry(resp, data):
                time.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)
                continue
            break
        if data is None:
            resp.raise_for_status()
            raise ValueError(f"Non-JSON response from {path} (HTTP {resp.status_code})")
        if not isinstance(data, dict) or "code" not in data:
            resp.raise_for_status()
        return data

    def _post(self, path: str, params: list | dict | None = None, timeout: int = 30):
        if self._token_due():
            try:
                self.renew_token()
            except Exception as e:
                print(f"⚠ token refresh failed: {e}", file=sys.stderr)
        data = self._post_json(path, params, timeout)
        if data.get("code") != 0:
            inner = data.get("data")
            # 3.7.2 interceptor (iM): MUST_REFRESH_V3_TOKEN (119) → renewToken, then resend once
            if (isinstance(inner, dict) and inner.get("code") == self.MUST_REFRESH_V3_TOKEN
                    and (getattr(self, "token_v3", None) or {}).get("refreshToken")):
                self.renew_token()
                data = self._post_json(path, params, timeout)
                if data.get("code") == 0:
                    return data.get("data")
            raise APIError(data.get("code"), data.get("message"), data.get("data"))
        return data.get("data")

    # ── Token refresh — mirrors 3.7.2 rT().renewToken / setTokenV3IssueResult ──

    MUST_REFRESH_V3_TOKEN = 119
    AUTH_INVALID_REQUEST = 10201
    AUTH_RETRY_REQUIRED = 10202

    def token_expires_at(self) -> float | None:
        """(tokenIssueTimeEpochSec + durationUntilRefreshInSec) — when the extension renews."""
        try:
            v3 = getattr(self, "token_v3", None) or {}
            return float(v3["tokenIssueTimeEpochSec"]) + float(v3["durationUntilRefreshInSec"])
        except (KeyError, TypeError, ValueError):
            return None

    def _token_due(self) -> bool:
        exp = self.token_expires_at()
        return bool(exp and (getattr(self, "token_v3", None) or {}).get("refreshToken") and time.time() >= exp)

    def renew_token(self) -> dict:
        """POST /api/auth/tokenRefresh {refreshToken}; merge the result into tokenV3IssueResult.

        Retries AUTH_RETRY_REQUIRED (10202) with the server's refreshApiRetryPolicy
        (initialDelayInMillis, multiplier, jitterRate, until maxDelayInMillis); any other error
        — e.g. AUTH_INVALID_REQUEST (10201): refresh token dead, log in again — is raised.
        """
        with self._refresh_lock:
            rt = self.token_v3.get("refreshToken")
            if not rt:
                raise RuntimeError("REFRESH_TOKEN_NOT_EXISTS")
            policy = self.token_v3.get("refreshApiRetryPolicy") or {}
            delay = float(policy.get("initialDelayInMillis") or 1000)
            max_delay = float(policy.get("maxDelayInMillis") or 60000)
            mult = float(policy.get("multiplier") or 2)
            jitter = float(policy.get("jitterRate") or 0.1)
            while delay < max_delay:
                data = self._post_json("/api/auth/tokenRefresh", {"refreshToken": rt})
                if data.get("code") == 0 and isinstance(data.get("data"), dict):
                    self.token_v3 = {**self.token_v3, **data["data"]}
                    self.auth_token = self.token_v3.get("accessToken") or self.auth_token
                    browser.set_access_cookie(self._session.cookies, self.auth_token)
                    print("✓ access token refreshed", file=sys.stderr)
                    self._token_generation = getattr(self, "_token_generation", 0) + 1  # open SSE reconnects
                    if self.on_token_refresh:
                        self.on_token_refresh(dict(self.token_v3))
                    return self.token_v3
                if data.get("code") != self.AUTH_RETRY_REQUIRED:
                    raise APIError(data.get("code"), data.get("message"), data.get("data"))
                time.sleep(delay / 1000 * random.uniform(1 - jitter, 1 + jitter))
                delay *= mult
            raise RuntimeError("TOKEN_REFRESH_FAILED")

    def _call(self, endpoint: str, params: list | dict = None, timeout: int = 30) -> dict:
        """Make a TalkService JSON API call to the Chrome gateway."""
        return self._post(f"/api/talk/thrift/Talk/TalkService/{endpoint}", params, timeout)

    def _call_raw(self, url: str, params: list | dict = None, timeout: int = 30) -> dict:
        """Call an arbitrary endpoint; returns the full JSON envelope."""
        from urllib.parse import urlparse
        return self._post_json(urlparse(url).path, params, timeout)

    # ── Profile & Contacts ──

    def _init_profile(self):
        """Same opening calls as the 3.7.2 extension: getProfile, then getConfigurations."""
        try:
            self.profile = self.get_profile(SYNC_INITIALIZATION)
            self.mid = self.profile.get("mid")
            name = self.profile.get("displayName")
            region = self.profile.get("regionCode")
            print(f"✓ Logged in as {name} ({self.mid}) [{region}]", file=sys.stderr)
        except Exception as e:
            print(f"⚠ Failed to get profile: {e}", file=sys.stderr)
            return
        try:
            self.config_map = (self.get_configurations(sync_reason=SYNC_INITIALIZATION) or {}).get("configMap") or {}
        except Exception as e:
            print(f"⚠ Failed to get configurations: {e}", file=sys.stderr)

    def _config_limit(self, key: str, default: int) -> int:
        """Numeric server limit from getConfigurations (e.g. limit.sync.contacts), like 3.7.2."""
        try:
            v = int(self.config_map.get(key) or 0)
        except (TypeError, ValueError):
            v = 0
        return v if v > 0 else default

    def _init_e2ee(self, required: bool):
        from .e2ee import E2EEManager, E2EEError
        if self._hmac.mode != "server":
            if required:
                raise RuntimeError("E2EE requires hmac_mode='server'")
            return
        try:
            self.e2ee = E2EEManager(self)
            print(f"✓ E2EE keys loaded (latest keyId {self.e2ee.latest_my_key_id})", file=sys.stderr)
            if not self.e2ee.check_has_latest_key():
                print("⚠ Server has a newer E2EE key than stored; re-run QR login", file=sys.stderr)
        except Exception as e:
            if required:
                raise
            self.e2ee = None
            print(f"⚠ E2EE disabled: {e}", file=sys.stderr)

    def get_profile(self, sync_reason: int = SYNC_UNKNOWN) -> dict:
        return self._call("getProfile", [sync_reason])

    def get_contacts_v2(self, mids: list[str], sync_reason: int = SYNC_UNKNOWN) -> dict:
        """Raw getContactsV2 (3.7.2). Returns {"contacts": {mid: {"contact": {...}, ...}}}."""
        return self._call("getContactsV2", [{"targetUserMids": mids, "neededContactCalendarEvents": []}, sync_reason])

    def get_contact(self, mid: str, forcibly: bool = False) -> dict | None:
        # getContact was dropped from the 3.7.2 extension; use getContactsV2.
        return self.get_contacts([mid], forcibly=forcibly)[0] if mid else None

    def get_contacts(self, mids: list[str], forcibly: bool = False, sync_reason: int = SYNC_UNKNOWN) -> list:
        """Contacts for `mids`, in order (None if unknown).

        Mirrors 3.7.2 `contact/fetchContacts`: skip mids already fetched (unless
        forcibly), chunk by configurations["limit.sync.contacts"] (default 100),
        run chunks through a pool of 3 concurrent getContactsV2 calls.
        """
        todo = list(dict.fromkeys(m for m in mids if m and (forcibly or m not in self._contact_cache)))
        if todo:
            size = self._config_limit("limit.sync.contacts", 100)
            chunks = [todo[i:i + size] for i in range(0, len(todo), size)]

            def fetch(chunk):
                return (self.get_contacts_v2(chunk, sync_reason) or {}).get("contacts") or {}

            with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
                for res in pool.map(fetch, chunks):
                    for mid, entry in res.items():
                        if (entry or {}).get("contact"):
                            self._contact_cache[mid] = entry["contact"]
        return [self._contact_cache.get(m) for m in mids]

    def get_all_contact_ids(self, sync_reason: int = SYNC_UNKNOWN) -> list:
        return self._call("getAllContactIds", [sync_reason])

    def find_contact_by_userid(self, userid: str) -> dict:
        """Search for a contact by LINE ID."""
        return self._call("findContactByUserid", [userid])

    def find_and_add_contact_by_mid(self, mid: str) -> dict:
        """Add a friend by MID. findAndAddContactsByMid is unused since 3.7.2; uses addFriendByMid."""
        return self.add_friend_by_mid(mid)

    def find_contacts_by_phone(self, phones: list[str]) -> dict:
        """Search contacts by phone numbers."""
        return self._call("findContactsByPhone", [phones])

    def get_blocked_contact_ids(self, sync_reason: int = SYNC_UNKNOWN) -> list:
        return self._call("getBlockedContactIds", [sync_reason])

    def get_blocked_recommendation_ids(self, sync_reason: int = SYNC_UNKNOWN) -> list:
        return self._call("getBlockedRecommendationIds", [sync_reason])

    def block_contact(self, mid: str) -> dict:
        return self._call("blockContact", [self._next_seq(), mid])

    def unblock_contact(self, mid: str) -> dict:
        return self._call("unblockContact", [self._next_seq(), mid, ""])

    def block_recommendation(self, mid: str) -> dict:
        return self._call("blockRecommendation", [self._next_seq(), mid])

    def update_contact_setting(self, mid: str, flag: int, value: str) -> dict:
        """Update contact setting. flag: 1=CONTACT_SETTING_NOTIFICATION_DISABLE, etc."""
        return self._call("updateContactSetting", [self._next_seq(), mid, flag, value])

    def get_favorite_mids(self) -> list:
        return self._call("getFavoriteMids")

    def get_recommendation_ids(self, sync_reason: int = SYNC_UNKNOWN) -> list:
        return self._call("getRecommendationIds", [sync_reason])

    # ── Messaging ──

    def send_message(
        self,
        to: str,
        text: str,
        content_type: int = 0,
        content_metadata: dict | None = None,
        reply_to: str | None = None,
    ) -> dict:
        """
        Send a text message.

        If E2EE keys are loaded (see QR login), the message is Letter-Sealed
        automatically whenever the chat supports it. Without keys, sending to an
        E2EE chat fails with TalkException 82 (E2EE_RETRY_ENCRYPT).
        """
        seq = self._next_seq()
        message = {
            "from": self.mid,
            "to": to,
            "toType": self._get_to_type(to),
            "id": f"local-{seq}",
            "createdTime": str(int(time.time() * 1000)),
            "sessionId": 0,
            "text": text,
            "contentType": content_type,
            "contentMetadata": content_metadata or {},
            "hasContent": False,
        }
        if reply_to:
            message["relatedMessageId"] = reply_to
            message["messageRelationType"] = 3  # REPLY
            message["relatedMessageServiceCode"] = 1
        if not self.e2ee:
            return self._call("sendMessage", [seq, message])
        return self._send_e2ee(seq, message)

    def _send_e2ee(self, seq: int, message: dict, max_retries: int = 3) -> dict:
        """sendMessage with the 3.7.2 E2EE error-recovery table (same reqSeq on retries)."""
        to = message["to"]
        plain = False
        for attempt in range(max_retries + 1):
            payload = message if plain else self.e2ee.encrypt_message(message)
            try:
                return self._call("sendMessage", [seq, payload])
            except APIError as e:
                code = e.data.get("code") if isinstance(e.data, dict) else None
                if attempt == max_retries or code is None:
                    raise
                if code == 83:  # E2EE_UPDATE_SENDER_KEY: our key is stale
                    raise RuntimeError("Our E2EE key was replaced on the server; re-run QR login") from e
                if code in (82, 84, 86, 87, 88, 90):  # retry encrypt / receiver key / version / disabled
                    self.e2ee.negotiate(to, force=True)
                elif code == 99:  # E2EE_RECREATE_GROUP_KEY
                    self.e2ee.register_group_key(to)
                    self.e2ee.negotiate(to, force=True)
                elif code in (98, 100, 89, 97):  # retry plain / too many members / not allowed
                    self.e2ee.mark_plain(to)
                    plain = True
                else:
                    raise

    MAX_MENTIONS = 20  # 3.7.2 editor limit (Qd[Ad.MENTION])

    @staticmethod
    def compose_mentions(parts: list) -> tuple[str, dict]:
        """Build text + contentMetadata for mentions, like the 3.7.2 editor.

        parts: sequence of plain strings and mention dicts {"mid": U..., "name": displayName}
        or {"all": True}. Each mention is inserted as "@<name>" followed by a space
        (the editor inserts the block and a " "); positions S/E are UTF-16 indices as
        strings, M = mid (A = "1" for @All). MENTION stays in plaintext metadata even
        for E2EE chats (only text/location/REPLACE are encrypted).
        """
        def u16(x: str) -> int:
            return len(x.encode("utf-16-le")) // 2

        text, mentionees = "", []
        for part in parts:
            if isinstance(part, str):
                text += part
                continue
            label = "@All" if part.get("all") else f"@{part.get('name') or 'Unknown'}"
            start = u16(text)
            text += label
            entry = {"S": str(start), "E": str(start + u16(label))}
            entry.update({"A": "1"} if part.get("all") else {"M": part["mid"]})
            mentionees.append(entry)
            if not text.endswith(" "):
                text += " "
        if len(mentionees) > LineChromeClient.MAX_MENTIONS:
            raise ValueError(f"at most {LineChromeClient.MAX_MENTIONS} mentions per message")
        meta = {"MENTION": json.dumps({"MENTIONEES": mentionees}, separators=(",", ":"))} if mentionees else {}
        return text, meta

    def decrypt_messages(self, messages: list) -> list:
        """Decrypt Letter-Sealed messages in place where possible (no-op without E2EE keys)."""
        if not self.e2ee or not isinstance(messages, list):
            return messages
        return self.e2ee.decrypt_messages(messages)

    def is_e2ee_chat(self, chat_id: str) -> bool:
        """Check if a chat uses E2EE (server negotiation when keys are loaded)."""
        if self.e2ee:
            return self.e2ee.negotiate(chat_id) is not None
        try:
            msgs = self.get_recent_messages(chat_id, count=1)
            if msgs and isinstance(msgs, list) and len(msgs) > 0:
                msg = msgs[0]
                if msg.get("chunks"):
                    return True
                meta = msg.get("contentMetadata", {})
                if meta.get("e2eeVersion") == "2":
                    return True
        except Exception:
            pass
        return False

    def unsend_message(self, message_id: str) -> dict:
        return self._call("unsendMessage", [self._next_seq(), message_id])

    def _message_page_size(self, count: int | None = None) -> int:
        # 3.7.2: Math.min(pageSizeForMessage || 50, configurations["limit.sync.messages"] || 100, count ?? 50)
        return min(DEFAULT_PAGE_SIZE, self._config_limit("limit.sync.messages", 100),
                   count if count else DEFAULT_PAGE_SIZE)

    def get_recent_messages(self, chat_id: str, count: int | None = None, decrypt: bool = True) -> list:
        """Latest messages of a chat (at most 50, like the extension), decrypted."""
        msgs = self._call("getRecentMessagesV2", [chat_id, self._message_page_size(count)])
        return self.decrypt_messages(msgs) if decrypt else msgs

    def get_recent_messages_multi(self, chat_ids: list[str], count: int | None = None) -> dict:
        """Several chats at once through a pool of 3, like 3.7.2 `message/fetchMessageLists`."""
        with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
            results = pool.map(lambda c: self.get_recent_messages(c, count), chat_ids)
            return dict(zip(chat_ids, results))

    def get_previous_messages(self, chat_id: str, end_message_id: str, delivered_time: str | int,
                              count: int | None = None, sync_reason: int = SYNC_UNKNOWN) -> list:
        """Get message history before a given message (3.7.2 request shape).

        end_message_id / delivered_time come from the oldest message you already
        have (use its deliveredTime, or createdTime if absent).
        """
        msgs = self._call("getPreviousMessagesV2WithRequest", [{
            "messageBoxId": chat_id,
            "endMessageId": {"deliveredTime": str(delivered_time), "messageId": str(end_message_id)},
            "messagesCount": self._message_page_size(count),
        }, sync_reason])
        return self.decrypt_messages(msgs)

    def get_messages_by_ids(self, message_ids: list[str]) -> list:
        """Fetch specific messages by their IDs."""
        return self._call("getMessagesByIds", [message_ids])

    def get_message_boxes(self, count: int = 100, page_size: int | None = None, active_only: bool = True) -> list:
        """Chat list (most recent first) with last message previews, decrypted.

        Same request as 3.7.2 `messageBox/fetchAllMessageBoxList`; pages of
        configurations["function.limit.sync.messageboxes"] (default 100).
        """
        page_size = page_size or self._config_limit("function.limit.sync.messageboxes", 100)
        boxes: list = []
        min_chat_id = None
        while len(boxes) < count:
            req = {
                "activeOnly": active_only, "unreadOnly": False,
                "messageBoxCountLimit": min(page_size, count - len(boxes)),
                "withUnreadCount": True, "lastMessagesPerMessageBoxCount": 5,
            }
            if min_chat_id:
                req["minChatId"] = min_chat_id
            res = self._call("getMessageBoxes", [req, SYNC_UNKNOWN]) or {}
            page = res.get("messageBoxes") or []
            boxes.extend(page)
            if not res.get("hasNext") or not page:
                break
            min_chat_id = page[-1].get("id")
        for b in boxes:
            if b.get("lastMessages"):
                b["lastMessages"] = self.decrypt_messages(b["lastMessages"])
        return boxes

    def get_message_boxes_by_ids(self, chat_ids: list[str], sync_reason: int = SYNC_UNKNOWN) -> dict:
        """Specific chats with last message preview. Returns {"messageBoxesByIds": {id: box}}."""
        res = self._call("getMessageBoxesByIds", [
            {"messageBoxIds": chat_ids, "withUnreadCount": True, "lastMessagesCount": 1}, sync_reason
        ]) or {}
        for b in (res.get("messageBoxesByIds") or {}).values():
            if b.get("lastMessages"):
                b["lastMessages"] = self.decrypt_messages(b["lastMessages"])
        return res

    def get_message_read_range(self, chat_ids: list[str], sync_reason: int = SYNC_UNKNOWN) -> dict:
        return self._call("getMessageReadRange", [chat_ids, sync_reason])

    def send_chat_checked(self, chat_id: str, last_message_id: str) -> dict:
        """Mark messages as read."""
        return self._call("sendChatChecked", [self._next_seq(), chat_id, last_message_id, 0])

    def send_chat_removed(self, chat_id: str, last_message_id: str) -> dict:
        """Remove/delete a chat from inbox."""
        return self._call("sendChatRemoved", [self._next_seq(), chat_id, last_message_id, 0])

    def send_postback(self, message_id: str, url: str, chat_mid: str, origin_mid: str) -> dict:
        """Send postback (3.7.2 shape: triggered from a bot message's postback URL)."""
        return self._call("sendPostback", [
            {"messageId": message_id, "url": url, "chatMID": chat_mid, "originMID": origin_mid}
        ])

    # ── Chats & Groups ──

    def get_chats(self, chat_ids: list[str], with_members: bool = True, with_invitees: bool = True,
                  sync_reason: int = SYNC_UNKNOWN) -> dict:
        """Returns {"chats": [...]}."""
        return self._call("getChats", [{"chatMids": chat_ids, "withMembers": with_members,
                                        "withInvitees": with_invitees}, sync_reason])

    def get_groups(self, chat_mids: list[str], forcibly: bool = False, sync_reason: int = SYNC_UNKNOWN) -> list:
        """Chats for `chat_mids`, in order (None if unknown).

        Mirrors 3.7.2 `talkChat/fetchTalkChats`: skip cached chats unless forcibly,
        chunk by configurations["limit.sync.groups"] (default 100), pool of 3 getChats calls.
        """
        todo = list(dict.fromkeys(m for m in chat_mids if m and (forcibly or m not in self._chat_cache)))
        if todo:
            size = self._config_limit("limit.sync.groups", 100)
            chunks = [todo[i:i + size] for i in range(0, len(todo), size)]

            def fetch(chunk):
                return (self.get_chats(chunk, sync_reason=sync_reason) or {}).get("chats") or []

            with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
                for chats in pool.map(fetch, chunks):
                    for chat in chats:
                        self._chat_cache[chat["chatMid"]] = chat
        return [self._chat_cache.get(m) for m in chat_mids]

    def get_all_chat_mids(self, sync_reason: int = SYNC_UNKNOWN) -> dict:
        """Returns {"memberChatMids": [...], "invitedChatMids": [...]}."""
        return self._call("getAllChatMids", [{"withMemberChats": True, "withInvitedChats": True}, sync_reason])

    def accept_chat_invitation(self, chat_id: str) -> dict:
        return self._call("acceptChatInvitation", [{"reqSeq": self._next_seq(), "chatMid": chat_id}])

    def create_chat(self, name: str, target_mids: list[str]) -> dict:
        return self._call("createChat", [{"reqSeq": self._next_seq(), "type": 0, "name": name, "targetUserMids": target_mids}])

    def leave_chat(self, chat_id: str) -> dict:
        return self._call("deleteSelfFromChat", [{"reqSeq": self._next_seq(), "chatMid": chat_id}])

    def invite_into_chat(self, chat_id: str, mids: list[str]) -> dict:
        """Invite users into a group chat."""
        return self._call("inviteIntoChat", [{"reqSeq": self._next_seq(), "chatMid": chat_id, "targetUserMids": mids}])

    def cancel_chat_invitation(self, chat_id: str, mids: list[str]) -> dict:
        """Cancel pending invitations."""
        return self._call("cancelChatInvitation", [{"reqSeq": self._next_seq(), "chatMid": chat_id, "targetUserMids": mids}])

    def reject_chat_invitation(self, chat_id: str) -> dict:
        """Reject a group chat invitation."""
        return self._call("rejectChatInvitation", [{"reqSeq": self._next_seq(), "chatMid": chat_id}])

    def delete_other_from_chat(self, chat_id: str, mids: list[str]) -> dict:
        """Kick members from a group chat."""
        return self._call("deleteOtherFromChat", [{"reqSeq": self._next_seq(), "chatMid": chat_id, "targetUserMids": mids}])

    def update_chat(self, chat: dict, updated_attribute: int) -> dict:
        """Update a chat (3.7.2 shape).

        chat: the full chat object (from get_chats) with the field(s) changed.
        updated_attribute: 1=NAME, 2=PICTURE_STATUS, 4=PREVENTED_JOIN_BY_TICKET,
            8=NOTIFICATION_SETTING, 16=INVITATION_TICKET, 32=FAVORITE_TIMESTAMP, 64=CHAT_TYPE
        """
        return self._call("updateChat", [{"reqSeq": self._next_seq(), "chat": chat, "updatedAttribute": updated_attribute}])

    def set_chat_hidden_status(self, chat_id: str, last_message_id: str, hidden: bool) -> dict:
        """Archive/unarchive a chat."""
        return self._call("setChatHiddenStatus", [
            {"reqSeq": self._next_seq(), "chatMid": chat_id, "lastMessageId": last_message_id, "hidden": hidden}
        ])

    def get_rooms(self, room_ids: list[str]) -> dict:
        """Get legacy room info."""
        return self._call("getRoomsV2", [room_ids])

    def invite_into_room(self, room_id: str, mids: list[str]) -> dict:
        """Invite users into a legacy room."""
        return self._call("inviteIntoRoom", [self._next_seq(), room_id, mids])

    def leave_room(self, room_id: str) -> dict:
        return self._call("leaveRoom", [self._next_seq(), room_id])

    # ── Reactions ──

    def react(self, message_id: str, reaction_type: int) -> dict:
        """React to a message. Types: 2=like, 3=love, 4=laugh, 5=surprised, 6=sad, 7=angry"""
        return self._call("react", [{
            "reqSeq": self._next_seq(), "messageId": str(message_id),
            "reactionType": {"predefinedReactionType": reaction_type},
        }])

    def cancel_reaction(self, message_id: str) -> dict:
        """Remove a reaction from a message."""
        return self._call("cancelReaction", [{"reqSeq": self._next_seq(), "messageId": str(message_id)}])

    # ── Profile & Settings ──

    def update_profile_attributes(self, attr: int, value: str, meta: dict = None) -> dict:
        """
        Update a profile attribute.

        Attribute IDs:
            2  = DISPLAY_NAME
            16 = STATUS_MESSAGE
            4  = PHONETIC_NAME
            8  = PICTURE (profile picture path)

        Example: client.update_profile_attributes(16, "Hello world!")
        """
        return self._call("updateProfileAttributes", [
            self._next_seq(),
            {"profileAttributes": {str(attr): {"value": value, "meta": meta or {}}}}
        ])

    def update_status_message(self, message: str) -> dict:
        """Shortcut to update status message."""
        return self.update_profile_attributes(16, message)

    def update_display_name(self, name: str) -> dict:
        """Shortcut to update display name."""
        return self.update_profile_attributes(2, name)

    def get_settings(self, sync_reason: int = SYNC_UNKNOWN) -> dict:
        return self._call("getSettings", [sync_reason])

    def get_settings_attributes(self, attrs: list[int]) -> dict:
        """attrs: list of SettingsAttribute enum values (3.7.2 sends a list)."""
        return self._call("getSettingsAttributes2", [attrs])

    def update_settings_attributes(self, attrs: list[int], settings: dict) -> dict:
        """attrs: list of SettingsAttribute enum values (3.7.2 sends a list, not a bitset)."""
        return self._call("updateSettingsAttributes2", [self._next_seq(), attrs, settings])

    # ── Other Services ──

    def get_server_time(self) -> int:
        return self._call("getServerTime")

    def get_configurations(self, region: str | None = None, sync_reason: int = SYNC_UNKNOWN) -> dict:
        """Returns {"configMap": {key: str}, ...}."""
        region = region or (self.profile or {}).get("regionCode", "")
        return self._call("getConfigurations", ["", "", "", region, "", sync_reason])

    def get_rsa_key_info(self) -> dict:
        return self._call("getRSAKeyInfo", [1])  # IdentityProvider.LINE

    def report_abuse(self, abuse_report_entry: dict) -> dict:
        """3.7.2 shape: [{"abuseReportEntry": {"message": {...}}}]."""
        return self._call("reportAbuseEx", [{"abuseReportEntry": abuse_report_entry}])

    def issue_channel_token(self, channel_id: str) -> dict:
        """Issue a channel token (for LINE Login/LIFF)."""
        return self._post("/api/talk/thrift/Talk/ChannelService/issueChannelToken", [channel_id])

    def get_buddy_detail(self, mid: str) -> dict:
        """Get official account / buddy detail."""
        return self._post("/api/talk/thrift/Talk/BuddyService/getBuddyDetail", [mid])

    def add_friend_by_mid(self, mid: str, tracking_meta: dict | None = None) -> dict:
        """Add friend (3.7.2: Relation/RelationService/addFriendByMid).

        tracking_meta: how the friend was found, e.g. {"friendRecommendation": {}} (default),
            {"chat": {"chatMid": ...}}, {"searchId": {"searchId": ...}}, {"byPhone": {"phone": "+886..."}}
        """
        return self._post("/api/talk/thrift/Relation/RelationService/addFriendByMid", [{
            "reqSeq": self._next_seq(),
            "userMid": mid,
            "tracking": {"reference": "", "trackingMetaV2": tracking_meta or {"friendRecommendation": {}}},
        }])

    # ── Media (OBS) — mirrors 3.7.2 QO / zD / _L ──

    _enc_tokens: dict | None = None

    def get_encrypted_access_token(self, feature: int = 2, renew: bool = False) -> str:
        """OBS token from acquireEncryptedAccessToken (feature 2 = OBS_GENERAL), cached like the extension."""
        if self._enc_tokens is None:
            self._enc_tokens = {}
        if renew or feature not in self._enc_tokens:
            raw = self._call("acquireEncryptedAccessToken", [feature])
            token = None
            if isinstance(raw, str):
                recs = [r.split("\x1f") for r in raw.split("\x1e")]
                token = recs[1][0] if len(recs) > 1 and recs[1] and recs[1][0] else None
            if not token:
                raise RuntimeError(f"unexpected acquireEncryptedAccessToken response: {str(raw)[:80]!r}")
            self._enc_tokens[feature] = token
        return self._enc_tokens[feature]

    @staticmethod
    def talk_meta(message_id: str) -> str:
        """X-Talk-Meta: base64(JSON{"message": base64(Thrift{4: id, 27: []})}) — 3.7.2 lB()."""
        import base64, struct
        mid = str(message_id).encode()
        buf = (b"\x0b" + struct.pack(">h", 4) + struct.pack(">i", len(mid)) + mid
               + b"\x0f" + struct.pack(">h", 27) + b"\x0c" + struct.pack(">i", 0) + b"\x00")
        inner = base64.b64encode(buf).decode()
        return base64.b64encode(json.dumps({"message": inner}, separators=(",", ":")).encode()).decode()

    @staticmethod
    def media_path(message: dict, preview: bool = False) -> str:
        """OBS path for a media message (3.7.2 QO)."""
        meta = message.get("contentMetadata") or {}
        pop = meta.get("OBS_POP")
        q = f"?p={pop}" if pop else ""
        if meta.get("e2eeVersion"):
            sid = meta.get("SID") or "m"
            oid = meta.get("OID") or message["id"]
            return f"/r/talk/{sid}/{oid}{'__ud-preview' if preview else ''}{q}"
        try:
            info = json.loads(meta.get("MEDIA_CONTENT_INFO") or "{}")
        except ValueError:
            info = {}
        tid = "/preview" if preview else ("/original" if info.get("category") == "original" else "")
        return f"/r/talk/m/{message['id']}{tid}{q}"

    def _obs_get(self, url: str, headers: dict, timeout: int = 60) -> requests.Response:
        """GET from OBS: one retry on network/5xx (OBS axios retryCount 1), renew token once on 401."""
        renewed = False
        for attempt in range(3):
            h = {**browser.xhr_headers(json_body=False), **headers}
            if "X-Line-Access" in headers:
                h["X-Line-Access"] = self.get_encrypted_access_token()
            try:
                r = self._session.get(url, headers=h, timeout=timeout)
            except (requests.ConnectionError, requests.Timeout):
                if attempt >= 1:
                    raise
                time.sleep(self.RETRY_DELAY * random.uniform(0.8, 1.2))
                continue
            if r.status_code == 401 and not renewed and "X-Line-Access" in headers:
                renewed = True
                self.get_encrypted_access_token(renew=True)
                continue
            if r.status_code >= 500 and attempt == 0:
                time.sleep(self.RETRY_DELAY * random.uniform(0.8, 1.2))
                continue
            return r
        return r

    def _obs_headers(self, message: dict, with_meta: bool) -> dict:
        h = {"X-Line-Access": "", "X-Line-Application": OBS_APPLICATION}
        if with_meta:
            h["X-Talk-Meta"] = self.talk_meta(message["id"])
        return h

    def media_object_info(self, message: dict) -> dict:
        """object_info.obs (3.7.2 checks this before saving a file): {status, name, mime, ...}."""
        meta = message.get("contentMetadata") or {}
        path = self.media_path(message).split("?")[0] + "/object_info.obs"
        r = self._obs_get(OBS_BASE + path, self._obs_headers(message, bool(meta.get("e2eeVersion"))))
        r.raise_for_status()
        return r.json()

    @staticmethod
    def decrypt_media(blob: bytes, key_material_b64: str, is_video: bool = False) -> bytes:
        """V2 media: HKDF-SHA256(ENC_KM, salt="", info="FileEncryption") → encKey|macKey|nonce;
        blob = ciphertext || HMAC-SHA256(macKey, ct) ; AES-256-CTR(nonce || 0^4)."""
        import base64, hashlib, hmac as _hmac
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        okm = HKDF(hashes.SHA256(), 76, salt=b"", info=b"FileEncryption").derive(base64.b64decode(key_material_b64))
        enc, mac, nonce = okm[:32], okm[32:64], okm[64:]
        if len(blob) < 32:
            raise ValueError("media blob too short")
        ct, tag = blob[:-32], blob[-32:]
        data = (b"".join(hashlib.sha256(ct[i:i + 131072]).digest() for i in range(0, len(ct), 131072))
                if is_video else ct)
        if not _hmac.compare_digest(_hmac.new(mac, data, hashlib.sha256).digest(), tag):
            raise ValueError("E2EE_HMAC_NOT_MATCHED: media integrity check failed")
        d = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\x00\x00\x00\x00")).decryptor()
        return d.update(ct) + d.finalize()

    def download_media(self, message: dict, preview: bool = False, max_bytes: int = 100 * 1024 * 1024) -> dict:
        """Download (and decrypt) an image / video / audio / file message.

        message must be the *decrypted* message (ENC_KM / FILE_NAME live in the E2EE body).
        Returns {"data": bytes, "mime": str|None, "encrypted": bool, "path": str}.
        """
        meta = message.get("contentMetadata") or {}
        ct = message.get("contentType")
        if ct not in MEDIA_CONTENT_TYPES:
            raise ValueError(f"not a media message (contentType {ct})")
        override = meta.get("PREVIEW_URL" if preview else "DOWNLOAD_URL")
        if override:  # absolute URL, no auth, no decryption (3.7.2)
            r = self._session.get(override, headers=browser.xhr_headers(json_body=False), timeout=60)
            r.raise_for_status()
            return {"data": r.content, "mime": r.headers.get("content-type"), "encrypted": False, "path": override}
        km = meta.get("ENC_KM")
        cache_key = (self.media_path(message, preview), km)
        cache = self.__dict__.setdefault("_media_cache", __import__("collections").OrderedDict())
        if cache_key in cache:
            cache.move_to_end(cache_key)
            return {**cache[cache_key], "cached": True}
        if meta.get("e2eeVersion") and not km and (message.get("chunks") or message.get("_e2eeError")):
            raise ValueError("message is still encrypted; decrypt it first (E2EE keys needed)")
        path = self.media_path(message, preview)
        r = self._obs_get(OBS_BASE + path, self._obs_headers(message, bool(km)))
        if r.status_code == 404:
            raise FileNotFoundError("media no longer available on the server (expired or deleted)")
        r.raise_for_status()
        if len(r.content) > max_bytes:
            raise ValueError(f"media too large ({len(r.content)} bytes)")
        data = r.content
        if km:
            data = self.decrypt_media(data, km, is_video=(ct == 2 and not preview))
        result = {"data": data, "mime": r.headers.get("content-type"), "encrypted": bool(km), "path": path}
        cache[cache_key] = result
        while sum(len(v["data"]) for v in cache.values()) > self.MEDIA_CACHE_BYTES and len(cache) > 1:
            cache.popitem(last=False)
        return result

    MEDIA_CACHE_BYTES = 64 * 1024 * 1024

    # ── Sending media — mirrors 3.7.2 sP / PP (V1) / jP (V2) / VP / qD / CL ──

    @staticmethod
    def encrypt_media(data: bytes, key_material_b64: str, is_video: bool = False) -> tuple[bytes, bytes | None]:
        """CL: AES-256-CTR + HMAC-SHA256 (keys from HKDF "FileEncryption"); returns (ct||mac, chunk hashes)."""
        import base64, hashlib, hmac as _hmac
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        okm = HKDF(hashes.SHA256(), 76, salt=b"", info=b"FileEncryption").derive(base64.b64decode(key_material_b64))
        enc, mac, nonce = okm[:32], okm[32:64], okm[64:]
        e = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\x00\x00\x00\x00")).encryptor()
        ct = e.update(data) + e.finalize()
        hashes_blob = (b"".join(hashlib.sha256(ct[i:i + 131072]).digest() for i in range(0, len(ct), 131072))
                       if is_video else None)
        tag = _hmac.new(mac, hashes_blob if is_video else ct, hashlib.sha256).digest()
        return ct + tag, hashes_blob

    def obs_upload(self, sid: str, oid: str, data: bytes, params_b64: str,
                   content_type: str | None = None, timeout: int = 300) -> requests.Response:
        """qD: POST {obs}/r/talk/{sid}/{oid}, raw body, X-Obs-Params; OBS retry rules (1 retry, renew on 401)."""
        url = f"{OBS_BASE}/r/talk/{sid}/{oid}"
        renewed = False
        for attempt in range(3):
            h = browser.xhr_headers(json_body=False)
            if content_type:
                h = {k: v for k, v in h.items()}
                h["content-type"] = content_type
            h.update({"X-Obs-Params": params_b64, "X-Line-Application": OBS_APPLICATION,
                      "X-Line-Access": self.get_encrypted_access_token()})
            try:
                r = self._session.post(url, data=data, headers=h, timeout=timeout)
            except (requests.ConnectionError, requests.Timeout):
                if attempt >= 1:
                    raise
                time.sleep(self.RETRY_DELAY * random.uniform(0.8, 1.2))
                continue
            if r.status_code == 401 and not renewed:
                renewed = True
                self.get_encrypted_access_token(renew=True)
                continue
            if r.status_code >= 500 and attempt == 0:
                time.sleep(self.RETRY_DELAY * random.uniform(0.8, 1.2))
                continue
            r.raise_for_status()
            return r
        r.raise_for_status()
        return r

    def _send_message_object(self, seq: int, message: dict) -> dict:
        return self._send_e2ee(seq, message) if self.e2ee else self._call("sendMessage", [seq, message])

    def send_media(self, to: str, data: bytes, name: str, photo_resolution: str = "original",
                   as_file: bool = False) -> dict:
        """Send an image or file like the extension. Returns the sendMessage result plus
        {"flow": 1|2, "content_type", "name", "notes"}."""
        import base64, mimetypes, os as _os, uuid
        from ..common.media import prepare, obs_params, CONTENT_IMAGE
        att = prepare(data, name, photo_resolution, as_file)
        ct = att.content_type
        flow = self.e2ee.media_flow(to, ct) if self.e2ee else 1
        seq = self._next_seq()
        meta: dict = {}
        if ct == CONTENT_IMAGE:
            if att.media_content_info:
                meta["MEDIA_CONTENT_INFO"] = json.dumps(att.media_content_info, separators=(",", ":"))
        else:
            meta.update({"FILE_NAME": att.name, "FILE_SIZE": str(len(att.data))})
        message = {"from": self.mid, "to": to, "toType": self._get_to_type(to), "id": f"local-{seq}",
                   "createdTime": str(int(time.time() * 1000)), "sessionId": 0,
                   "contentType": ct, "contentMetadata": meta, "hasContent": True}

        if flow != 2:
            # V1: sendMessage first (plain, even in E2EE chats), then upload to /r/talk/m/{messageId}
            res = self._send_message_object(seq, message) or {}
            msg_id = res.get("id")
            if not msg_id:
                raise RuntimeError(f"sendMessage returned no id: {res}")
            type_ = "image" if ct == CONTENT_IMAGE else "file"
            up_name = att.name if (ct != CONTENT_IMAGE or att.original) else re.sub(r"\.[^.]+$", "", att.name) + ".jpg"
            mime = mimetypes.guess_type(att.name)[0] or "application/octet-stream"
            try:
                self.obs_upload("m", msg_id, att.data,
                                obs_params(up_name, type_, "original" if (ct == CONTENT_IMAGE and att.original) else None),
                                content_type=mime)
            except Exception:
                # the extension leaves an empty message behind; we retract it instead
                try:
                    self.unsend_message(msg_id)
                except Exception:
                    pass
                raise
            return {**res, "flow": 1, "content_type": ct, "name": att.name, "notes": att.notes,
                    "local_message": {**message, "id": msg_id}}

        # V2: encrypt + upload first (reqid-uuid, server assigns OID), then encrypted sendMessage
        km = base64.b64encode(_os.urandom(32)).decode()
        sid = {1: "emi", 2: "emv", 3: "ema", 14: "emf"}[ct]
        blob, _ = self.encrypt_media(att.data, km)
        r = self.obs_upload(sid, f"reqid-{uuid.uuid4()}", blob, obs_params(str(int(time.time() * 1000)), "file"))
        oid = r.headers.get("x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload returned no x-obs-oid")
        if att.preview is not None:
            pblob, _ = self.encrypt_media(att.preview, km)
            self.obs_upload(sid, f"{oid}__ud-preview", pblob, obs_params(att.preview_name, "file"),
                            content_type="image/jpeg")
            meta["MEDIA_THUMB_INFO"] = json.dumps(att.preview_size, separators=(",", ":"))
        meta.update({"ENC_KM": km, "SID": sid, "OID": oid, "FILE_NAME": att.name})
        if ct == CONTENT_IMAGE:
            meta["FILE_SIZE"] = str(len(att.data))
        res = self._send_message_object(seq, message) or {}
        # local_message keeps the decrypted view (ENC_KM, FILE_NAME, SID, OID) like the extension's store
        local_meta = {**meta, "e2eeVersion": str((res.get("contentMetadata") or {}).get("e2eeVersion") or 2)}
        return {**res, "flow": 2, "content_type": ct, "name": att.name, "notes": att.notes,
                "local_message": {**message, "contentMetadata": local_meta, "id": res.get("id")}}

    def logout(self) -> dict:
        """Logout and invalidate the current token."""
        return self._post("/api/talk/thrift/Talk/AuthService/logoutV2", [])

    # ── Cookies ──

    def _check_new_cookies(self, resp) -> None:
        """Persist cookies the server sets (Set-Cookie), like the browser's cookie jar."""
        if getattr(resp, "cookies", None) and len(resp.cookies) and getattr(self, "on_cookies_update", None):
            from ..common.token_store import cookies_to_list
            self.on_cookies_update(cookies_to_list(self._session.cookies))

    def has_session_cookie(self) -> bool:
        return any(c.name == "lct" for c in self._session.cookies)

    # ── Operations (live events) ──

    def get_last_op_revision(self) -> int:
        return self._call("getLastOpRevision")

    def listen(self, language: str | None = None):
        """Generator of live operations over SSE — 3.7.2 `/api/operation/receive`.

        Yields operation dicts as the server sends them ({revision, createdTime, type, reqSeq,
        param1..3, message?}); messages (types 25 / 26 / 43) are E2EE-decrypted. Also yields
        {"type": "FULL_SYNC", ...} / {"type": "PARTIAL_FULL_SYNC", "categories": {...}} when the
        server asks for a resync (local caches are cleared). Runs until stop() is called.

        Auth like the extension's EventSource: the `lct` cookie, no headers. Without that
        cookie it falls back to the X-Line-Access header (the gateway accepts it too).
        Keep-alive: the server sends `ping` every ~20 s; 30 s of silence → reconnect.
        """
        self._running = True
        self.revision = self._initial_revision()
        fails = 0
        while self._running:
            if self._token_due():
                try:
                    self.renew_token()
                except Exception as e:
                    print(f"⚠ token refresh failed: {e}", file=sys.stderr)
            generation = self._token_generation
            query = {"version": CHROME_VERSION, "localRev": str(self.revision),
                     "lastPartialFullSyncs": json.dumps(self._partial_syncs, separators=(",", ":")),
                     **self._extra_rev}
            query["language"] = language or browser.LOCALE
            headers = browser.event_source_headers()          # EventSource: no custom headers
            if not self.has_session_cookie():                  # lct is normally set from the token
                headers["x-line-access"] = self.auth_token
            try:
                resp = self._session.get(f"{BASE_URL}/api/operation/receive", params=query, headers=headers,
                                         stream=True, timeout=(10, 30))
                self._check_new_cookies(resp)
                if resp.status_code == 401:
                    resp.close()
                    if self.token_v3.get("refreshToken") and fails == 0:
                        self.renew_token()
                        fails += 1
                        continue
                    raise APIError(10004, "REQUEST_NEED_LOGIN", {"status": 401})
                resp.raise_for_status()
                self._sse_resp = resp
                self._partial_syncs = {}          # sent once, then reset (resetLastPartialFullSyncs)
                fails = 0
                for event, data in self._sse_events(resp):
                    if not self._running or generation != self._token_generation:
                        break                     # stopped, or token refreshed → reconnect
                    if event in ("ping", "connInfoRevision"):
                        continue
                    if event == "reconnect":
                        break
                    if event == "talkException":
                        exc = json.loads(data or "{}")
                        if exc.get("code") == self.MUST_REFRESH_V3_TOKEN:
                            self.renew_token()
                            break
                        raise APIError(10051, "TALK_EXCEPTION", exc)
                    if event == "fullSync":
                        info = json.loads(data or "{}")
                        if info.get("nextRevision"):
                            self.revision = int(info["nextRevision"])
                        self._clear_caches(None)
                        yield {"type": "FULL_SYNC", **info}
                        break
                    if event == "partialFullSync":
                        cats = (json.loads(data or "{}").get("targetCategories") or {})
                        self._partial_syncs = {k: v for k, v in cats.items()}
                        self._clear_caches(set(int(k) for k in cats))
                        yield {"type": "PARTIAL_FULL_SYNC", "categories": cats}
                        break
                    op = self._handle_op(data)
                    if op is not None:
                        yield op
            except APIError:
                raise
            except Exception as e:
                if not self._running:      # stop() closed the stream under us: normal shutdown
                    break
                if not isinstance(e, (requests.ConnectionError, requests.Timeout,
                                      requests.exceptions.ChunkedEncodingError, requests.HTTPError)):
                    raise
                if not self._running:
                    break
                fails += 1
                delay = min(3 + 27 * min(fails, 10) / 10, 30) * random.uniform(0.8, 1.2)
                print(f"[sse] {type(e).__name__}: reconnecting in {delay:.1f}s", file=sys.stderr)
                time.sleep(delay)
            finally:
                if self._sse_resp is not None:
                    self._sse_resp.close()
                    self._sse_resp = None

    def _initial_revision(self) -> int:
        """localRev: getLastOpRevision with the extension's back-off (2^n s, max 600 s)."""
        if self.revision:
            return self.revision
        for n in range(144):
            try:
                return int(self.get_last_op_revision())
            except APIError:
                raise
            except Exception:
                time.sleep(min(2 ** n, 600) * random.uniform(0.9, 1.1))
        raise RuntimeError("getLastOpRevision failed")

    @staticmethod
    def _sse_events(resp):
        """Parse a text/event-stream into (event, data) pairs; event defaults to "message"."""
        event, data = None, []
        for raw in resp.iter_lines(decode_unicode=True):
            if raw is None:
                continue
            line = raw.rstrip("\r")
            if not line:
                if data or event:
                    yield (event or "message"), "\n".join(data)
                event, data = None, []
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)

    def _handle_op(self, data: str) -> dict | None:
        """Dedup by revision, track END_OF_OPERATION revisions, decrypt messages."""
        try:
            op = json.loads(data)
        except ValueError:
            return None
        if not isinstance(op, dict) or "type" not in op:
            return None
        rev = int(op.get("revision") or 0)
        if rev > self.revision:
            self.revision = rev
        elif rev > 0:
            return None                                    # already seen
        if op.get("type") == OP["END_OF_OPERATION"]:
            for key, field in (("individualRev", "param1"), ("globalRev", "param2")):
                if op.get(field):
                    self._extra_rev[key] = op[field].split("\x1e")[0].split("\x1f")[0]
            return None
        if op.get("type") in (OP["SEND_MESSAGE"], OP["RECEIVE_MESSAGE"], OP["SEND_CONTENT"]) and op.get("message"):
            op["message"] = self.decrypt_messages([op["message"]])[0]
        return op

    def _clear_caches(self, categories: set | None) -> None:
        """fullSync / partialFullSync: drop what the server says is stale (None = everything)."""
        if categories is None or categories & {0, 4}:
            self._contact_cache.clear()
        if categories is None or categories & {0, 5}:
            self._chat_cache.clear()
        if self.e2ee and (categories is None or categories & {0, 6}):
            self.e2ee._negotiation.clear()
            self.e2ee._group_keys.clear()
            self.e2ee._channels.clear()

    @staticmethod
    def split_param(value: str | None) -> list[list[str]]:
        """Operation list params: records separated by \\x1e, fields by \\x1f."""
        return [r.split("\x1f") for r in (value or "").split("\x1e") if r]

    def fetch_ops(self, count: int = 50) -> list:
        """Fetch pending operations. May block (long-poll).

        NOTE: the 3.7.2 extension no longer calls fetchOps; it receives operations via
        SSE at /api/operation/receive (cookie auth). This may stop working server-side.
        """
        params = [self.revision, count, 0, 0]
        result = self._call("fetchOps", params, timeout=60)
        if isinstance(result, list):
            for op in result:
                rev = op.get("revision")
                if rev and rev > self.revision:
                    self.revision = rev
            return result
        return []

    def poll(self):
        """Generator yielding operations as they arrive (SSE; see listen())."""
        yield from self.listen()

    def on_operation(self, handler: Callable) -> threading.Thread:
        """Run listen() in a background thread, calling handler(op, client) for every operation."""
        def _run():
            try:
                for op in self.listen():
                    try:
                        handler(op, self)
                    except Exception as e:
                        print(f"[sse] handler error: {e}", file=sys.stderr)
            except Exception as e:
                print(f"[sse] stopped: {e}", file=sys.stderr)
        t = threading.Thread(target=_run, daemon=True)
        t.start()
        return t

    def on_message(self, handler: Callable) -> threading.Thread:
        """Call handler(message, client) for each sent / received message (decrypted), via SSE."""
        def _op(op, client):
            if op.get("type") in (OP["SEND_MESSAGE"], OP["RECEIVE_MESSAGE"], OP["SEND_CONTENT"]) and op.get("message"):
                handler(op["message"], client)
        return self.on_operation(_op)

    def stop(self):
        """Stop listen() / on_message(); closes the open SSE stream."""
        self._running = False
        if self._sse_resp is not None:
            try:
                self._sse_resp.close()
            except Exception:
                pass

    # ── Helpers ──

    @staticmethod
    def _get_to_type(mid: str) -> int:
        """Guess to_type from MID format."""
        if mid.startswith("u") or mid.startswith("U"):
            return 0  # USER
        elif mid.startswith("c") or mid.startswith("C"):
            return 2  # GROUP
        elif mid.startswith("r") or mid.startswith("R"):
            return 1  # ROOM
        return 0


class APIError(Exception):
    def __init__(self, code: int, message: str, data: dict = None):
        self.code = code
        self.api_message = message
        self.data = data
        super().__init__(f"APIError({code}): {message} {data or ''}")
