"""
Mac platform for `Account`: NativeClient (LINE for Mac 26.5.0) behind the Backend interface,
plus the native login / logout (~/.line-client/native_tokens.json, native_e2ee_keys.json,
native_sqr_cert). Logging in takes the account's desktop slot (signs LINE for Mac / Windows out).
"""

from __future__ import annotations

import json
import os
import time

from ..account.backend import Backend, LineError, NotLoggedIn, Platform
from .client import NativeClient
from .square import SquareService, SquareUnsupported, is_square_chat
from .device import MAC, Device
from .transport import NativeError, NativeTransport

TTL_CONTACTS = float(os.environ.get("LINE_CACHE_CONTACTS_TTL", "600"))
BATCH = 100


class NativeBackend(Backend):
    platform = "mac"

    def __init__(self, client: NativeClient):
        self.c = client
        self._profile: dict | None = None
        self._contacts: dict[str, tuple[float, dict]] = {}
        self._groups: dict[str, tuple[float, dict]] = {}
        self._square: SquareService | None = None
        self._square_listed = False
        self.square_error: str | None = None

    # ── Square (OpenChat, m… chats), LINE for Mac only: src/native/square.py ──

    @property
    def square(self) -> SquareService:
        if self.platform != "mac":
            raise SquareUnsupported(f"Square chats are only supported on LINE for Mac, not {self.platform}")
        if self._square is None:
            self._square = SquareService(self.c)
        return self._square

    def _sq_own(self, chat_id: str, msgs: list[dict]) -> list[dict]:
        """Square messages carry the sender's squareMemberMid; the own one is shown as this account."""
        me = ((self.square.chats.get(chat_id) or {}).get("myMember") or {}).get("squareMemberMid")
        for m in msgs:
            if me and m.get("from") == me:
                m["squareMemberMid"], m["from"] = me, self.mid
        return msgs

    def refresh_squares(self) -> None:
        """getJoinedSquareChats (all pages). Only on request: the chat list is otherwise read from
        the local cache without any request, and what starts the app's own call (SquareService
        vtable 0x105e43278 +0x248 → 0x10240aff4) was not found in the binary."""
        if self.platform != "mac":
            return
        self._square_listed = True
        try:
            self.square.get_joined_square_chats()
            self.square_error = None
        except Exception as e:          # the Talk chat list still works without Square chats
            self.square_error = f"getJoinedSquareChats failed: {e}"

    def _square_boxes(self) -> list[dict]:
        """Square chats known in this session (refresh_squares) as chat-list boxes; no request."""
        if self._square is None:
            return []
        boxes = []
        for mid, item in self.square.chats.items():
            st = item.get("status") or {}
            last = dict(st["lastMessage"]) if st.get("lastMessage") else None
            b = {"id": mid, "lastMessages": self._sq_own(mid, [last]) if last else [],
                 "unreadCount": int(st.get("unreadMessageCount") or 0), "unreadExact": True}
            if st.get("markedAsReadMessageId"):
                b["lastSeenMessageId"] = st["markedAsReadMessageId"]
            boxes.append(b)
        return boxes

    def square_names(self, mids) -> dict[str, str]:
        """Names of Square chats (m…) and Square members (p…) seen in Square answers."""
        if self.platform != "mac":
            return {}
        sq = self.square
        if not self._square_listed and any(is_square_chat(m) for m in mids):
            self.refresh_squares()      # a Square chat is used: its name / own member mid are needed
        out = {}
        for m in mids:
            if is_square_chat(m):
                out[m] = ((sq.chats.get(m) or {}).get("chat") or {}).get("name") or ""
            elif m in sq.member_names:
                out[m] = sq.member_names[m]
        return out

    def square_chat_list(self) -> list[dict]:
        if self.platform != "mac" or self._square is None:
            return []
        return [{"chat_id": mid, "name": (it.get("chat") or {}).get("name") or "",
                 "member_count": (it.get("status") or {}).get("memberCount"), "square": True}
                for mid, it in self.square.chats.items()]

    def square_members(self, chat_id: str) -> dict:
        name = self.square_names([chat_id]).get(chat_id, "")
        me = self.square.my_member_mid(chat_id)
        rows = []
        for m in self.square.get_chat_members(chat_id):
            r = {"mid": m["squareMemberMid"], "display_name": m["displayName"]}
            if me and m["squareMemberMid"] == me:
                r["is_me"] = True
            rows.append(r)
        return {"chat_id": chat_id, "name": name, "member_count": len(rows), "members": rows}

    @property
    def mid(self) -> str:
        return self.c.mid

    @property
    def profile(self) -> dict:
        if self._profile is None and getattr(self.c, "session_profile", None):
            self._profile = self.c.session_profile       # this session's startup getProfiles(2) answer
        if self._profile is None and self.platform == "mac" and hasattr(self.c, "cache_path"):
            # the own profile from the last full sync (ProfileService.getProfiles), when there is one
            from . import sync_cache
            for p in sync_cache.load(self.c.cache_path()).get("profiles") or []:
                if isinstance(p, dict) and p.get("mid") == self.mid:
                    self._profile = p
        if self._profile is None:
            self._profile = self.c.get_profile() or {}
            if self.platform == "mac" and self._profile.get("regionCode"):
                self.c.profile_region_code = self._profile["regionCode"]
        return self._profile

    @property
    def e2ee_enabled(self) -> bool:
        return bool(self.c.e2ee)

    # LINE for Mac (platform "mac"): friends, groups, the chat list and names come only from the
    # local cache its full sync filled (src/native/fullsync.py, sync_cache.py), like the app reads
    # its local database. No getAllContactIds / getContactsV2 / getAllChatMids / getChats /
    # getMessageBoxes of our own. With an empty cache, sync_cache() makes the session's
    # initialising /S4 sync once; only a fullSyncResponse in its answer fills the cache.
    # Other platforms (Android subclasses this) keep the calls below, cached for TTL_CONTACTS.

    def _mac_cache(self, section: str) -> dict:
        try:
            data = self.c.sync_cache()
        except NativeError as e:
            raise self.translate(e) from None
        steps = data.get("steps") or {}
        if not steps:
            raise LineError("the server did not ask for a full sync (伺服器未要求全量同步): LINE for Mac "
                            "only runs its full sync when a sync answer carries fullSyncResponse, so "
                            f"there is no local {section} data and nothing else is requested")
        status = {"contacts": data.get("contactsStatus") or (steps.get("1") or {}).get("status"),
                  "groups": data.get("groupsStatus") or (steps.get("1") or {}).get("status"),
                  "chat list": (steps.get("4") or {}).get("status")}.get(section, "ok")
        if status != "ok":
            detail = status if status and status.startswith("failed") else (
                (steps.get("1" if section != "chat list" else "4") or {}).get("error") or status)
            raise LineError(f"the last full sync did not get the {section} ({detail}); it is not "
                            "retried, the server starts the next one")
        return data

    def cache_info(self) -> dict | None:
        """When and how the cached full sync data was fetched (LINE for Mac), else None."""
        if self.platform != "mac":
            return None
        from . import sync_cache
        data = sync_cache.load(self.c.cache_path()) if hasattr(self.c, "cache_path") else {}
        return {"synced_at": data.get("lastLineContactsSyncDateV2"),
                "steps": {k: v.get("status") for k, v in (data.get("steps") or {}).items()}} if data else None

    def all_contact_ids(self):
        if self.platform == "mac":
            ids = self._mac_cache("contacts").get("contactIds") or {}
            # friends: user friends + official account friends (getUserFriendIds / getBotFriendIds)
            return list(dict.fromkeys((ids.get("userFriend") or []) + (ids.get("botFriend") or [])))
        return self.c.get_all_contact_ids()

    def contacts(self, mids, force=False):
        if self.platform == "mac":
            db = self._mac_cache("contacts").get("contacts") or {}
            return {m: db[m] for m in mids if m in db and db[m]}
        now = time.monotonic()
        need = [m for m in dict.fromkeys(mids) if m and (force or not (
            m in self._contacts and now - self._contacts[m][0] <= TTL_CONTACTS))]
        for i in range(0, len(need), BATCH):
            chunk = need[i:i + BATCH]
            got = self.c.get_contacts(chunk)
            for m in chunk:
                self._contacts[m] = (now, got.get(m) or {})
        return {m: self._contacts[m][1] for m in mids if m in self._contacts and self._contacts[m][1]}

    def all_chat_mids(self, include_invited=False):
        if self.platform == "mac":
            cm = self._mac_cache("groups").get("chatMids") or {}
            return list(cm.get("member") or []) + (list(cm.get("invited") or []) if include_invited else [])
        res = self.c.get_all_chat_mids() or {}
        return list(res.get("memberChatMids") or []) + (list(res.get("invitedChatMids") or []) if include_invited else [])

    def groups(self, chat_mids, force=False):
        if self.platform == "mac":
            db = self._mac_cache("groups").get("chats") or {}
            return {m: db[m] for m in chat_mids if m in db}
        now = time.monotonic()
        need = [m for m in dict.fromkeys(chat_mids) if m and (force or not (
            m in self._groups and now - self._groups[m][0] <= TTL_CONTACTS))]
        for i in range(0, len(need), BATCH):
            for chat in self.c.get_chats(need[i:i + BATCH], with_members=True, with_invitees=True):
                if chat.get("chatMid"):
                    self._groups[chat["chatMid"]] = (now, chat)
        return {m: self._groups[m][1] for m in chat_mids if m in self._groups}

    # Unread counts (LINE for Mac): the app never asks the server for them (getMessageBoxes of its
    # full sync: withUnreadCount false); it keeps a counter per chat in its chat table, changed
    # only by received operations (ChatMergeTask). Here the same counters (sync_cache "unread",
    # kept by NativeClient._mac_merge_ops from every sync answer this client reads, seeded by the
    # full sync's chat list), put on the cached boxes by message_boxes(). No request of its own.
    # (AndroidBackend subclasses this and sets its own box_unread_counts = False.)
    box_unread_counts = True
    unread_unsupported_reason = None

    @property
    def full_download_supported(self):
        # Both apps' originals are downloaded (src/native/media.py); on Mac a video preview is off
        # but its original is not, so "use original=True" is a way out on either platform.
        return True

    def message_boxes(self):
        # Mac: the chat list of the last full sync (getMessageBoxes, one last message per chat),
        # with the chat table's state kept from operations since (sync_cache "unread"): the
        # unread counter ("unreadCount", "unreadExact" False when it is a lower bound) and a newer
        # last message; chats only known from operations are added. Last messages are decrypted
        # when read.
        if self.platform == "mac":
            from .sync_cache import from_json
            boxes = from_json(self._mac_cache("chat list").get("messageBoxes") or [])
            state = self.c.unread_state() if hasattr(self.c, "unread_state") else {}
            seen = set()
            for b in boxes:
                seen.add(b.get("id"))
                self._apply_unread(b, state.get(b.get("id")))
            for chat, st in state.items():
                if chat not in seen and isinstance(st, dict) and st.get("lastMessage"):
                    b = {"id": chat, "lastMessages": []}
                    self._apply_unread(b, st)
                    boxes.append(b)
            for b in boxes:
                b["lastMessages"] = self.c._decrypt(b.get("lastMessages") or [])
            return boxes + self._square_boxes()
        return self.c.get_message_boxes()

    @staticmethod
    def _apply_unread(box: dict, st: dict | None) -> None:
        from .sync_cache import _newer, from_json
        if not isinstance(st, dict):
            box["unreadCount"], box["unreadExact"] = 0, False     # never seen: unknown
            return
        box["unreadCount"] = max(0, int(st.get("count") or 0))
        box["unreadExact"] = bool(st.get("exact"))
        if st.get("checkedId"):
            box["lastSeenMessageId"] = st["checkedId"]
        last = (box.get("lastMessages") or [None])[0]
        if st.get("lastMessage") and (not last or _newer(st.get("lastMessageId"), (last or {}).get("id"))):
            box["lastMessages"] = [from_json(st["lastMessage"])]

    def recent_messages(self, chat_id):
        if is_square_chat(chat_id):
            msgs, _ = self.square.fetch_chat_events(chat_id)
            return self._sq_own(chat_id, msgs)
        return self.c.get_recent_messages(chat_id, 50)

    def previous_messages(self, chat_id, anchor, count=50):
        if is_square_chat(chat_id):
            return self._sq_own(chat_id, self.square.fetch_previous(chat_id, anchor.get("_syncToken") or "", count))
        t = int(anchor.get("deliveredTime") or anchor.get("createdTime") or 0)
        return self.c.get_previous_messages(chat_id, t, int(anchor["id"]), count)

    def read_ranges(self, chat_id):
        if is_square_chat(chat_id):
            raise SquareUnsupported("Square chats have no getMessageReadRange")
        ranges = {}
        for item in self.c.get_message_read_range([chat_id]) or []:
            if (item or {}).get("chatId", chat_id) == chat_id:
                ranges = item.get("ranges") or {}
        return ranges

    def send_chat_checked(self, chat_id, message_id):
        if is_square_chat(chat_id):
            return self.square.mark_as_read(chat_id, message_id)
        self.c.send_chat_checked(chat_id, message_id)

    def compose_mentions(self, parts):
        if self.platform == "mac":
            # the mention inserter trims the name first (0x100963b90 → trimmed() 0x100963be8)
            parts = [{**x, "name": (x.get("name") or "").strip() or x.get("name")} if isinstance(x, dict) else x
                     for x in parts]
            return self.c.compose_mentions(parts, mac=True)
        return self.c.compose_mentions(parts)

    def send_text(self, chat_id, text, metadata, reply_to):
        if is_square_chat(chat_id):
            sent = self.square.send_message(chat_id, text, metadata, reply_to)
            return {k: v for k, v in sent.items() if k in ("id", "createdTime", "contentMetadata")}
        return self.c.send_message(chat_id, text, metadata=metadata, reply_to=reply_to)

    def is_e2ee_chat(self, chat_id):
        if is_square_chat(chat_id):
            return False                # Square messages are not end-to-end encrypted
        if not (self.c.e2ee and self.c.e2ee_available()):
            return False
        try:
            return bool(self.c.e2ee.negotiate(chat_id))
        except Exception:               # a failed negotiation: the message would not be sent encrypted
            return False

    def unsend(self, message_id):
        chat = self._square.message_chat.get(message_id) if self._square else None
        if chat:
            self.square.unsend_message(chat, message_id)
            return
        self.c.unsend_message(message_id)

    # Mac: images, files, video / audio and image groups as LINE for Mac classifies and sends them
    # (src/native/media.py send_mac / send_mac_images, AUDIT_MAC_MEDIA.md §5, §7, §9–§13); what the
    # app does that cannot be reproduced raises MediaUnsupported there.
    # (AndroidBackend overrides this with its own class attribute.)
    @property
    def media_send_supported(self):
        return self.platform == "mac"

    def send_media(self, chat_id, data, name, quality, as_file):
        return self.c.send_media(chat_id, data, name, quality, as_file)

    def send_image_group(self, chat_id, items, quality, names=None):
        """Mac: several dropped / picked files, grouped like the app (media.send_mac_images); the file
        names matter there (params name, copy suffix)."""
        return self.c.media.send_images(chat_id, items, original=(quality == "original"), names=names)

    def download_media(self, message, preview):
        return self.c.download_media(message, preview)

    def get_db_key(self, refresh: bool = False) -> str:
        """Key of the app's local databases (TalkService.getEncryptedIdentity), from
        ~/.line-client/native_db_keys.json, fetched and saved there when missing or refresh=True."""
        from .keychain import load_db_key, save_db_key
        key = None if refresh else load_db_key(self.mid)
        if not key:
            key = self.c.get_encrypted_identity()
            if not key:
                raise LineError("getEncryptedIdentity returned empty")
            save_db_key(self.mid, key)
        return key

    @staticmethod
    def translate(e):
        if not isinstance(e, NativeError):
            return e
        # AUTHENTICATION_FAILED, NOT_AUTHORIZED_DEVICE, MUST_REFRESH_V3_TOKEN not refreshable, HTTP 401/403
        if e.code in (1, 8, 119) or e.status in (401, 403):
            return LineError(f"LINE session expired ({e.method}: {e.code} {e.message})".strip(), e.code,
                             need_login=True)
        return LineError(f"LINE API error {e.method}: {e.code} {e.message}".strip(), e.code)


_STARTED: set[str] = set()
# accounts logged in by QR code in this process → whether that login got its getServerTime answer
# (qr_login.py already sent getEncryptedIdentity → getServerTime, the first two session steps)
_QR_LOGINS: dict[str, bool] = {}


def _mac_startup(client) -> None:
    """What LINE for Mac sends once per session, here once per process and account, in the app's
    order (AUDIT_MAC_E2EE §16). Each step waits for the one before; a failure in steps 1–3 ends the
    chain like the app's session never becomes ready. Failures never stop opening the account.
      1 getEncryptedIdentity (SessionManager 0x10150d76c; every start, the DB key is not cached)
      2 getServerTime, only after a non-empty key (0x10150e0b4) → onSessionReady
      3 ProfileService.getProfiles(syncReason 2) on /PFS4 (0x101c2cd80) → initDatabase
      4 onStorageInitialized → SettingService::initialize: getSettings(2) (§23), then
        checkE2EEKeyExchange(force): getE2EEPublicKeys when the stored settings had E2EE on
      5 onSessionCreated → onLogin (every LoginMethod) → getConfigurations(rev, "", regionCode,
        <locale country>, "", 0), getChatEffectMetaList({0, 1}), notifyUpdated (version changed)
        → getSettings answer's getE2EEPublicKeys, getConfigurations answer's getE2EEPublicKeys,
        each when E2EE is available then (fullsync.on_login)
      6 after that reply: the needed premium calls (premium.update_premium_info), then after all of
        them ShopService.getSubscriptionStatus on /TSHOP4; polling only starts afterwards
        (without a getConfigurations reply the app never gets there, so neither do we)
    A stored-token start makes no login request (AuthManager::login builds the result locally).
    After a QR login in this process steps 1–2 were part of the login."""
    if client.mid in _STARTED:
        return
    _STARTED.add(client.mid)
    from . import fullsync
    qr = _QR_LOGINS.pop(client.mid, None)
    try:
        if qr is None:
            key = client.get_encrypted_identity()
            if not key:
                return
            from .keychain import save_db_key
            save_db_key(client.mid, key, getattr(client.device, "db_keys_file", None))
            import time as _time
            st = client.get_server_time()
            if st:
                client.server_time_offset_ms = st - int(_time.time() * 1000)
        elif not qr:
            return
        fullsync.session_profiles(client)
    except Exception:
        return
    # onStorageInitialized: SettingService::initialize → getSettings(2), then checkE2EEKeyExchange
    # with what was stored before; the getSettings answer is in before onLogin's requests go out
    # (one request at a time), its getE2EEPublicKeys is queued behind them. The switch before the
    # answer is ChatSecurity's, loaded from the stored settings when the client was created
    # (fresh install: off → plain); the answer updates it (onGetSettings re-reads the stored
    # lineSettings). Without an answer the stored value stays.
    e2ee_before = bool(client.e2ee and client.e2ee_available())
    answered = fullsync.session_settings(client)
    settings_e2ee = bool(answered and client.e2ee and fullsync.session_settings_answered(client))
    if e2ee_before:
        try:
            client.get_e2ee_public_keys()
        except Exception:
            pass
    try:
        if not fullsync.on_login(client, settings_e2ee=settings_e2ee):
            return                       # no getConfigurations answer: its callback never runs
    except Exception:
        return
    from . import premium
    try:
        premium.update_premium_info(client)
    except Exception:
        pass
    try:
        premium.get_subscription_status(client)
    except Exception:
        pass


class NativePlatform(Platform):
    """LINE for Mac. Subclasses (src/android) swap the device, client and backend classes."""

    name = "mac"
    device: Device = MAC
    client_cls = NativeClient
    backend_cls = NativeBackend

    @property
    def label(self) -> str:
        return self.device.label

    def transport(self) -> NativeTransport:
        return NativeTransport(device=self.device)

    def has_saved_login(self) -> bool:
        return self.device.tokens_file.exists()

    def translate(self, e):
        return self.backend_cls.translate(e)

    def _saved(self) -> dict:
        from ..common import token_store
        f = self.device.tokens_file
        return token_store.load(f) if f.exists() else {}

    def open(self) -> NativeBackend:
        from ..common import token_store
        rec = self._saved()
        if not rec.get("auth_token"):
            raise NotLoggedIn("Not logged in")
        f = self.device.tokens_file
        client = self.client_cls(rec["auth_token"], rec.get("mid"), refresh_token=rec.get("refresh_token"),
                                 token_v3=rec.get("token_v3"), transport=self.transport(),
                                 token_saved_at=rec.get("saved_at"),
                                 on_token_refresh=lambda v3: token_store.save_token_v3(v3, path=f))
        if self.name == "mac":
            _mac_startup(client)
        return self.backend_cls(client)

    def login_flow(self):
        from .qr_login import NativeQRLogin
        def run(on_qr, on_pin, on_status):
            res = NativeQRLogin(transport=self.transport(), status=on_status, on_qr=on_qr, on_pin=on_pin).login()
            if self.name == "mac" and getattr(res, "mid", None):
                _QR_LOGINS[res.mid] = getattr(res, "server_time", None) is not None
            return res
        return run

    def logout(self, backend, forget_certificate=False):
        """Server logout (errors ignored), then delete the saved token and this account's keys."""
        d = self.device
        result = {"logged_out_on_server": False}
        mid = None
        try:
            if isinstance(backend, NativeBackend):
                c = backend.c
            else:
                rec = self._saved()
                c = self.client_cls(rec["auth_token"], rec.get("mid"), transport=self.transport(),
                                    e2ee=False) if rec.get("auth_token") else None
            if c:
                mid = c.mid
                try:
                    c.logout()
                    result["logged_out_on_server"] = True
                except Exception as e:
                    result["server_note"] = f"logoutV2: {e} (token probably already invalid)"
        except Exception as e:
            result["server_note"] = str(e)
        finally:
            removed = []
            if d.tokens_file.exists():
                d.tokens_file.unlink()
                removed.append("token")
            if mid and d.e2ee_keys_file.exists():
                try:
                    data = json.loads(d.e2ee_keys_file.read_text())
                    if data.pop(mid, None) is not None:
                        d.e2ee_keys_file.write_text(json.dumps(data, indent=2))
                        removed.append("e2ee_keys")
                except ValueError:
                    d.e2ee_keys_file.unlink()
                    removed.append("e2ee_keys")
            if mid and self.name == "mac":
                from . import sync_cache
                if sync_cache.remove(sync_cache.cache_file(d, mid)):
                    removed.append("full_sync_cache")
                # native_local.json: the stored E2EE records and group keys (mac_e2ee.py)
                from .client import SeqStore
                from .local_store import local_file
                lf = local_file(d.tokens_file)
                if lf.exists() and SeqStore(lf).update(lambda data: data.pop(mid, None) is not None):
                    removed.append("local_state")
            if forget_certificate and d.cert_file.exists():
                d.cert_file.unlink()
                removed.append("login_certificate")
            result["removed"] = removed
            result["certificate_kept"] = d.cert_file.exists()
        return result
