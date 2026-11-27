"""
NativeClient — the account as the LINE for Mac app (DESKTOPMAC) sees it.

Thrift Compact over HTTP/2 to legy with X-Line-Access; Letter Sealing done locally
(src/native/e2ee.py); events by TalkService.sync long polling on /SYNC4 (the app's
LegyH2LongPollingService path; its primary HTTP/2 push channel is not implemented).

Argument field ids of every call below were read from the app binary (the *_pargs write()).
Response structs are mapped in structs.py.
"""

from __future__ import annotations

import json
import random
import threading
import time
from typing import Callable, Iterator

import httpx

from ..pacing import Pacer
from . import config
from . import structs as ST
from .e2ee import NativeE2EE
from .transport import NativeError, NativeTransport, _s

TALK_PATH_CANDIDATES = ("/S4", "/S5", "/S3")
MAX_MENTIONS = 20
NOT_E2EE_CODES = {98, 100, 89, 97}            # server: send this one in plaintext
RENEGOTIATE_CODES = {82, 84, 86, 87, 88, 90}
REGISTER_GROUP_KEY_CODE = 99
SYNC_REASON_UNKNOWN = 0


class NativeClient:
    def __init__(self, access_token: str, mid: str | None = None, *, refresh_token: str | None = None,
                 token_v3: dict | None = None, on_token_refresh: Callable[[dict], None] | None = None,
                 transport: NativeTransport | None = None, pacer: Pacer | None = None,
                 talk_path: str | None = None, e2ee: bool = True):
        self.access_token = access_token
        self.refresh_token = refresh_token or (token_v3 or {}).get("refreshToken")
        self.token_v3 = dict(token_v3 or {})
        self.on_token_refresh = on_token_refresh
        self.t = transport or NativeTransport()
        self.pacer = pacer or Pacer(enabled=False)
        self.talk_path = talk_path or config.TALK_PATH
        self._talk_path_confirmed = talk_path is not None
        self._seq = random.randint(1, 1000)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.mid = mid or self.get_profile()["mid"]
        self.e2ee = NativeE2EE(self) if e2ee else None

    # ── transport ──

    def _headers(self) -> dict:
        return {"x-line-access": self.access_token}

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def call(self, method: str, params: list | None = None, *, path: str | None = None, timeout: float = 30,
             _retried: bool = False):
        """TalkService call (or another service when `path` is given), with token refresh on expiry."""
        try:
            if path is None and not self._talk_path_confirmed:
                return self._discover_talk_path(method, params, timeout)
            return self.t.call(path or self.talk_path, method, params, headers=self._headers(), timeout=timeout)
        except NativeError as e:
            if not _retried and self._token_expired(e) and self.refresh_token:
                self.renew_token()
                return self.call(method, params, path=path, timeout=timeout, _retried=True)
            raise

    def _discover_talk_path(self, method, params, timeout):
        """First authenticated call: confirm which path serves TalkService (then fixed)."""
        last = None
        for p in dict.fromkeys((self.talk_path,) + TALK_PATH_CANDIDATES):
            try:
                res = self.t.call(p, method, params, headers=self._headers(), timeout=timeout)
            except NativeError as e:
                if e.status in (403, 404):
                    last = e
                    continue
                self.talk_path, self._talk_path_confirmed = p, True   # a Thrift reply: right path
                raise
            self.talk_path, self._talk_path_confirmed = p, True
            return res
        raise last or NativeError(method, message="no TalkService path answered")

    @staticmethod
    def _token_expired(e: NativeError) -> bool:
        return e.code == 119 or (e.status == 401)

    # ── token refresh (AccessTokenRefreshService on /EXT/auth/tokenrefresh/v1) ──

    def renew_token(self) -> dict:
        res = self.t.call(config.TOKEN_REFRESH_PATH, "refresh", [[12, 1, [[11, 1, self.refresh_token]]]],
                          headers={}, timeout=30)
        r = ST.struct(res, "RefreshAccessTokenResponse")
        if not r or not r.get("accessToken"):
            raise NativeError("refresh", message="no accessToken in refresh response")
        self.access_token = r["accessToken"]
        if r.get("refreshToken"):
            self.refresh_token = r["refreshToken"]
        self.token_v3.update({"accessToken": self.access_token, "refreshToken": self.refresh_token,
                              "durationUntilRefreshInSec": r.get("durationUntilRefreshInSec"),
                              "tokenIssueTimeEpochSec": r.get("tokenIssueTimeEpochSec")})
        if self.on_token_refresh:
            self.on_token_refresh(dict(self.token_v3))
        return r

    # ── logout (AuthService.logoutV2, no arguments) ──

    AUTH_PATH_CANDIDATES = ("/RS4", "/api/v4p/rs")

    def logout(self) -> str:
        """Sign this device out on the server; returns the AuthService path that answered."""
        last = None
        for p in self.AUTH_PATH_CANDIDATES:
            try:
                self.t.call(p, "logoutV2", [], headers=self._headers(), timeout=30)
                return p
            except NativeError as e:
                if e.status in (403, 404):
                    last = e
                    continue
                raise
        raise last or NativeError("logoutV2", message="no AuthService path answered")

    # ── profile / contacts / chats ──

    def get_all_contact_ids(self) -> list[str]:
        return [_s(m) for m in self.call("getAllContactIds", [[8, 1, SYNC_REASON_UNKNOWN]]) or []]

    def get_profile(self) -> dict:
        return ST.struct(self.call("getProfile", [[8, 1, SYNC_REASON_UNKNOWN]]), "Profile")

    def get_all_chat_mids(self, with_member=True, with_invited=True) -> dict:
        res = self.call("getAllChatMids", [[12, 1, [[2, 1, with_member], [2, 2, with_invited]]],
                                           [8, 2, SYNC_REASON_UNKNOWN]])
        return ST.struct(res, "GetAllChatMidsResponse")

    def get_chats(self, chat_mids: list[str], with_members=True, with_invitees=False) -> list[dict]:
        res = self.call("getChats", [[12, 1, [[15, 1, [11, chat_mids]], [2, 2, with_members],
                                              [2, 3, with_invitees]]], [8, 2, SYNC_REASON_UNKNOWN]])
        return (ST.struct(res, "GetChatsResponse") or {}).get("chats") or []

    def get_contacts(self, mids: list[str]) -> dict[str, dict]:
        res = self.call("getContactsV2", [[12, 1, [[15, 1, [11, mids]]]], [8, 2, SYNC_REASON_UNKNOWN]])
        entries = (ST.struct(res, "GetContactsV2Response") or {}).get("contacts") or {}
        return {mid: (e or {}).get("contact") or {} for mid, e in entries.items()}

    # ── messages ──

    def get_message_boxes(self, count=50, unread_only=False, last_messages=1) -> list[dict]:
        req = [[2, 3, True], [8, 4, count], [2, 5, True], [8, 6, last_messages], [2, 7, unread_only]]
        res = self.call("getMessageBoxes", [[12, 2, req], [8, 3, SYNC_REASON_UNKNOWN]])
        boxes = (ST.struct(res, "MessageBoxList") or {}).get("messageBoxes") or []
        for b in boxes:
            b["lastMessages"] = self._decrypt(b.get("lastMessages") or [])
        return boxes

    def get_recent_messages(self, chat_mid: str, count: int = 50) -> list[dict]:
        res = self.call("getRecentMessagesV2", [[11, 2, chat_mid], [8, 3, count]])
        return self._decrypt([ST.struct(m, "Message") for m in res or []])

    def get_previous_messages(self, chat_mid: str, end_delivered_time: int, end_message_id: int,
                              count: int = 50, with_read_count: bool = False) -> list[dict]:
        req = [[11, 1, chat_mid], [12, 2, [[10, 1, int(end_delivered_time)], [10, 2, int(end_message_id)]]],
               [8, 3, count], [2, 4, with_read_count], [2, 5, False]]
        res = self.call("getPreviousMessagesV2WithRequest", [[12, 2, req], [8, 3, SYNC_REASON_UNKNOWN]])
        return self._decrypt([ST.struct(m, "Message") for m in res or []])

    def _decrypt(self, messages: list[dict]) -> list[dict]:
        return self.e2ee.decrypt_messages(messages) if self.e2ee else messages

    @staticmethod
    def compose_mentions(parts: list) -> tuple[str, dict]:
        """Text + contentMetadata.MENTION from strings and {"mid", "name"} / {"all": True} parts
        (S/E are UTF-16 offsets as strings, M the mid, A="1" for @All)."""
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
        if len(mentionees) > MAX_MENTIONS:
            raise ValueError(f"at most {MAX_MENTIONS} mentions per message")
        meta = {"MENTION": json.dumps({"MENTIONEES": mentionees}, separators=(",", ":"))} if mentionees else {}
        return text, meta

    @staticmethod
    def _message_fields(m: dict) -> list:
        out = []
        for key, (ftype, fid) in ST.MESSAGE_WRITE.items():
            v = m.get(key)
            if v is None:
                continue
            if ftype == 13:
                v = [11, 11, {k: str(x) for k, x in v.items()}]
            elif ftype == 15:
                v = [11, list(v)]
            out.append([ftype, fid, v])
        return out

    def _to_type(self, to: str) -> int:
        return {"u": 0, "r": 1, "c": 2}.get(to[:1].lower(), 0)

    def send_message(self, to: str, text: str | None = None, *, content_type: int = 0,
                     metadata: dict | None = None, reply_to: str | None = None, _plain: bool = False) -> dict:
        """sendMessage(1 seq, 2 Message). E2EE when the chat negotiated it; reply via relatedMessageId."""
        msg = {"from": self.mid, "to": to, "toType": self._to_type(to), "id": f"local-{int(time.time() * 1000)}",
               "createdTime": int(time.time() * 1000), "text": text, "contentType": content_type,
               "contentMetadata": dict(metadata or {}), "hasContent": False, "sessionId": 0}
        if reply_to:
            msg.update({"relatedMessageId": reply_to, "messageRelationType": 3, "relatedMessageServiceCode": 1})
        out = msg
        if self.e2ee and not _plain:
            out = self.e2ee.encrypt_message(msg)
        try:
            res = self.call("sendMessage", [[8, 1, self._next_seq()], [12, 2, self._message_fields(out)]])
        except NativeError as e:
            if self.e2ee and out is not msg:
                if e.code in NOT_E2EE_CODES:
                    self.e2ee.mark_plain(to)
                    return self.send_message(to, text, content_type=content_type, metadata=metadata,
                                             reply_to=reply_to, _plain=True)
                if e.code in RENEGOTIATE_CODES:
                    self.e2ee.negotiate(to, force=True)
                    return self.send_message(to, text, content_type=content_type, metadata=metadata,
                                             reply_to=reply_to)
                if e.code == REGISTER_GROUP_KEY_CODE and not to[:1] in ("u", "U"):
                    self.e2ee.register_group_key(to)
                    return self.send_message(to, text, content_type=content_type, metadata=metadata,
                                             reply_to=reply_to)
            raise
        sent = ST.struct(res, "Message") or {}
        return {**msg, **{k: v for k, v in sent.items() if k in ("id", "createdTime")}}

    def unsend_message(self, message_id: str) -> None:
        self.call("unsendMessage", [[8, 1, self._next_seq()], [11, 2, message_id]])

    # ── read receipts ──

    def send_chat_checked(self, chat_mid: str, last_message_id: str) -> None:
        self.call("sendChatChecked", [[8, 1, self._next_seq()], [11, 2, chat_mid], [11, 3, last_message_id]])

    def get_message_read_range(self, chat_mids: list[str]) -> list[dict]:
        res = self.call("getMessageReadRange", [[15, 2, [11, chat_mids]], [8, 3, SYNC_REASON_UNKNOWN]])
        return [ST.struct(r, "TMessageReadRange") for r in res or []]

    # ── E2EE service calls (used by NativeE2EE) ──

    def negotiate_e2ee_public_key(self, mid: str) -> dict:
        return ST.struct(self.call("negotiateE2EEPublicKey", [[11, 2, mid]]), "E2EENegotiationResult")

    def get_e2ee_public_key(self, mid: str, key_version: int, key_id: int) -> dict:
        return ST.struct(self.call("getE2EEPublicKey", [[11, 2, mid], [8, 3, key_version], [8, 4, key_id]]),
                         "E2EEPublicKey")

    def get_last_e2ee_public_keys(self, chat_mid: str) -> dict:
        res = self.call("getLastE2EEPublicKeys", [[11, 2, chat_mid]]) or {}
        return {_s(k): ST.struct(v, "E2EEPublicKey") for k, v in res.items()}

    def get_last_e2ee_group_shared_key(self, key_version: int, chat_mid: str) -> dict:
        return ST.struct(self.call("getLastE2EEGroupSharedKey", [[8, 2, key_version], [11, 3, chat_mid]]),
                         "E2EEGroupSharedKey")

    def get_e2ee_group_shared_key(self, key_version: int, chat_mid: str, group_key_id: int) -> dict:
        res = self.call("getE2EEGroupSharedKey", [[8, 2, key_version], [11, 3, chat_mid], [8, 4, group_key_id]])
        return ST.struct(res, "E2EEGroupSharedKey")

    def register_e2ee_group_key(self, key_version, chat_mid, members, key_ids, wrapped) -> dict:
        res = self.call("registerE2EEGroupKey", [[8, 2, key_version], [11, 3, chat_mid], [15, 4, [11, members]],
                                                 [15, 5, [8, key_ids]], [15, 6, [11, list(wrapped)]]])
        return ST.struct(res, "E2EEGroupSharedKey")

    def acquire_encrypted_access_token(self, feature_type: int = 2) -> str:
        return _s(self.call("acquireEncryptedAccessToken", [[8, 2, feature_type]]))

    def determine_media_message_flow(self, chat_mid: str) -> dict:
        return ST.struct(self.call("determineMediaMessageFlow", [[12, 1, [[11, 1, chat_mid]]]]),
                         "DetermineMediaMessageFlowResponse")

    # ── events: TalkService.sync long polling on /SYNC4 ──

    def get_last_op_revision(self) -> int:
        return int(self.call("getLastOpRevision", []) or 0)

    def sync_once(self, last_revision: int, global_rev: int = 0, individual_rev: int = 0,
                  count: int = 100, timeout: float = 190) -> dict:
        req = [[10, 1, last_revision], [8, 2, count], [10, 3, global_rev], [10, 4, individual_rev]]
        res = self.call("sync", [[12, 1, req]], path=config.SYNC_PATH, timeout=timeout)
        return ST.struct(res, "SyncResponse") or {}

    def listen(self, on_operation: Callable[[dict], None], start_revision: int | None = None) -> None:
        """Long-poll sync until stop(); calls on_operation(op) for each Operation (messages decrypted)."""
        self._stop.clear()
        rev = self.get_last_op_revision() if start_revision is None else start_revision
        backoff = 1.0
        while not self._stop.is_set():
            try:
                resp = self.sync_once(rev)
            except (httpx.TimeoutException, httpx.TransportError):
                continue
            except NativeError as e:
                if e.status and e.status >= 500:
                    time.sleep(min(backoff, 30))
                    backoff *= 2
                    continue
                raise
            backoff = 1.0
            ops = ((resp.get("operationResponse") or {}).get("operations")) or []
            for op in ops:
                if op.get("message"):
                    op["message"] = self._decrypt([op["message"]])[0]
                rev = max(rev, int(op.get("revision") or rev))
                on_operation(op)
            full = resp.get("fullSyncResponse")
            if full and full.get("nextRevision"):
                rev = int(full["nextRevision"])

    def iter_messages(self) -> Iterator[dict]:
        """Convenience: yields incoming messages (RECEIVE_MESSAGE=26, SEND_MESSAGE=25) from listen()."""
        import queue
        q: "queue.Queue[dict]" = queue.Queue()
        th = threading.Thread(target=self.listen, args=(lambda op: op.get("type") in (25, 26) and q.put(op["message"]),),
                              daemon=True)
        th.start()
        while not self._stop.is_set():
            try:
                yield q.get(timeout=1)
            except queue.Empty:
                continue

    def stop(self) -> None:
        self._stop.set()

    # ── media (OBS) ──

    @property
    def media(self):
        if getattr(self, "_media", None) is None:
            from .media import NativeMedia
            self._media = NativeMedia(self)
        return self._media

    def send_media(self, to: str, data: bytes, name: str, photo_resolution: str = "original",
                   as_file: bool = False) -> dict:
        return self.media.send(to, data, name, photo_resolution, as_file)

    def download_media(self, message: dict, preview: bool = False) -> dict:
        return self.media.download(message, preview)
