"""
Android tablet platform for `Account`: AndroidClient (LINE for Android 26.19.0, ANDROIDSECONDARY)
behind the Backend interface, plus QR login / logout.

State: ~/.line-client/android_tokens.json, android_e2ee_keys.json, android_counters.json.
Logging in takes the account's tablet slot (one LINE for Android / iPad tablet per account), not
the desktop slot used by LINE for Mac / Windows and not the Chrome extension's.
"""

from __future__ import annotations

from ..account.backend import LineError
from ..native.backend import NativeBackend, NativePlatform
from ..native.transport import NativeError
from . import config
from .client import AndroidClient
from .compact import CompactError
from .transport import AndroidTransport

GROUPS_OFF = ("group data is not available yet on LINE for Android: the app reads groups from its local "
              "database, filled by its full sync and the push stream's group operations. The MCP server runs both in the "
              "background (SDK: listen()); try again when line_login_status shows sync.full_sync done")
CONTACTS_OFF = ("the friend list is not available yet on LINE for Android: the app reads it from its local "
                "contact table, filled by the full sync's contact category. The MCP server runs it in the background (SDK: "
                "listen()); try again when line_login_status shows sync.full_sync done")


# string 0x7f154978 (gi8 / jg8.r: a mention of a mid with no local contact) per resource config of
# base.apk resources.arsc; resolved like Android: language + country, then language, then default
UNKNOWN_LABELS = {"": "Unknown", "ja": "Unknown", "de": "Unbekannt", "th": "Unknown", "vi": "Unknown",
                  "in": "Tidak Diketahui", "ko": "Unknown", "ar": "غير معروف", "fr": "Inconnu",
                  "tr": "Bilinmiyor", "es": "desconocido", "ms": "Tidak diketahui", "it": "Sconosciuto",
                  "ru": "Неизвестный", "zh_CN": "不明", "pt_BR": "Desconhecido", "es_ES": "desconocido",
                  "pt_PT": "Desconhecido", "zh_TW": "不明"}


def unknown_label(locale: str) -> str:
    lang, _, country = (locale or "").replace("-", "_").partition("_")
    lang, country = lang.lower(), country.split("_")[0].upper()
    if lang == "id":
        lang = "in"
    return UNKNOWN_LABELS.get(f"{lang}_{country}") or UNKNOWN_LABELS.get(lang) or UNKNOWN_LABELS[""]


class AndroidBackend(NativeBackend):
    """Reads as LINE for Android makes them in normal use (see client.py and AUDIT_USER_ACTIONS):
    no friend / group list from the server (those calls only run in the app's FULL_SYNC / repair).
    The chat list, unread counts and chat history come from the local database android_local.db
    (local_db.py), as the app's chat list and chat screen read theirs; it is filled by the push
    stream (push.py; events.py runs it in the MCP server) and by the messages sent here. The own profile, contacts and
    groups come from android_local.json only; read ranges (1:1 chats) and group members' contacts
    are requested once when missing there, as the app's chat / member-list screens do."""

    platform = "android"
    # unread = chat.message_count - read_message_count (dm3.y; am3.b1 sums it over unarchived chats)
    box_unread_counts = True
    box_last_messages = True
    chat_list_supported = True
    # the chat screen reads chat_history (AUDIT_USER_ACTIONS §0.1); no server history call
    history_supported = True
    read_ranges_once = True
    # send_text's contentMetadata has e2eeVersion exactly when the message went out encrypted
    send_reports_e2ee = True

    def __init__(self, client):
        super().__init__(client)
        self.local = client.local
        self._events = None

    # ── push stream + full sync in the background (MCP server; events.py) ──

    def ensure_events(self) -> None:
        if self._events is None:
            from .events import EventsThread
            self._events = EventsThread(self.c)
        self._events.ensure()

    def session_replaced(self) -> bool:
        """Another process logged out or in again: this client's login is gone."""
        return self.c.saved_state() == "other"

    def check_ready(self) -> None:
        """MCP tools that need friends, groups or chats: refused while the first full sync runs."""
        if self._events is not None and self._events.first_sync_running():
            left = self._events.status().get("remaining")
            raise LineError("the first sync after login is still running (usually 1-2 minutes"
                            + (f"; left: {', '.join(left)}" if left else "") + "). Nothing was sent or changed: "
                            "wait until line_login_status shows sync.full_sync = \"done\", then call this again")

    def stop_events(self) -> None:
        if self._events is not None:
            self._events.stop()

    def events_status(self) -> dict | None:
        return self._events.status() if self._events is not None else None

    @property
    def db(self):
        return self.c.local_db

    @property
    def history_unsupported_reason(self):
        from .client import HISTORY_OFF
        return HISTORY_OFF

    @property
    def profile(self) -> dict:
        """The local profile, stored by the post-login getProfile(2). The app shows its own profile
        from the local database; getProfile with syncReason 1 only runs in background / settings
        tasks (vi8.a, bb8.e0, impl.d), not for a user action, so it is not asked here: without a
        stored profile this is {}."""
        if self._profile is None:
            self._profile = self.local.profile() or {}
        return self._profile

    # ── local database (no requests) ──

    def _box(self, row: dict) -> dict:
        """A chat row as the message box Account expects. lastSeenMessageId: read_up while there
        are unread messages, otherwise the last message (nothing to mark read)."""
        unread = max(0, int(row.get("message_count") or 0) - int(row.get("read_message_count") or 0))
        last = self.db.messages(row["chat_id"], limit=5)
        seen = row.get("read_up") if unread else (row.get("last_message_id") or row.get("read_up"))
        return {"id": row["chat_id"], "unreadCount": str(unread), "lastMessages": last,
                "lastSeenMessageId": str(seen or 0), "archived": bool(row.get("is_archived")),
                "lastDeliveredMessageId": {"deliveredTime": int(row.get("last_created_time") or 0),
                                           "messageId": row.get("last_message_id")}}

    def message_boxes(self):
        """The local chat table (gm3.d), newest first; archived chats are left out like the app's
        unarchived chat list (MainChatDataManager.getUnarchivedChatDataListOrderedByLastMessage)."""
        return [self._box(r) for r in self.db.chats() if not r.get("is_archived")]

    def message_box(self, chat_id):
        row = self.db.chat(chat_id)
        return self._box(row) if row else None

    def recent_messages(self, chat_id):
        return self.db.messages(chat_id, limit=50)

    def previous_messages(self, chat_id, anchor, count=50):
        return self.db.messages(chat_id, limit=count,
                                before=(int(anchor.get("createdTime") or 0), str(anchor.get("id") or "")))

    def store_sent(self, chat_id, message):
        """The app writes a sent message to chat_history when it sends (kk8.e4 / me8.a.d)."""
        try:
            self.db.add_message(chat_id, message, count_unread=False)
        except Exception:
            pass

    def send_chat_checked(self, chat_id, message_id):
        """sendChatChecked, then the chat's unread count is cleared locally (am3.l0, as the
        SEND_CHAT_CHECKED operation does: kk8.n3 → am3.f0)."""
        super().send_chat_checked(chat_id, message_id)
        self.db.clear_unread(chat_id, message_id)

    def cache_info(self) -> dict | None:
        st = self.db.sync_state()
        out = {"source": "local database android_local.db (full sync, push stream and messages sent here)",
               "local_revision": st["local_revision"]}
        sync = self.events_status()                  # None: the SDK user runs listen() themselves
        if sync:
            out["sync"] = sync
        return out

    def _local_contacts(self, mids, sync_reason):
        """ContactDataManager.k(set, …, false): local first, getContactsV3 only for the rest."""
        stored = self.local.section("contacts")
        mids = [m for m in dict.fromkeys(mids) if m]
        need = [m for m in mids if m not in stored]
        if need:
            got = {}
            for i in range(0, len(need), 100):
                got.update(self.c.get_contacts(need[i:i + 100], sync_reason=sync_reason))
            got = {m: c for m, c in got.items() if c}
            self.local.put_many("contacts", got)
            stored.update(got)
        return {m: stored[m] for m in mids if stored.get(m)}

    def contacts(self, mids, force=False):
        """Local contacts only. The app's getContactsV3 with syncReason 8 comes from the chat screen
        (re8.b, the senders of the messages shown); we have no chat screen (history is off) and
        the uses here (names in get_read_status, mention labels) have no such call in the app
        (the read list shows counts from the local READ_COUNT table), so nothing is requested."""
        stored = self.local.section("contacts")
        return {m: stored[m] for m in dict.fromkeys(mids) if m and stored.get(m)}

    def group_member_contacts(self, mids):
        """Group member list (xm3.d.m(): local first, getContactsV3 syncReason 1 for the rest)."""
        from .client import SYNC_REASON_UNKNOWN
        return self._local_contacts(mids, SYNC_REASON_UNKNOWN)

    def _synced(self, category: str) -> bool:
        """The local table was filled: the full sync's category completed at least once
        (fullsync.FullSync.run records it; push operations keep it current afterwards)."""
        return bool(self.local.section("fullSyncDone").get(category))

    def all_contact_ids(self):
        """The friend list reads the local contact table (status FRIEND); no request. Before the full
        sync's contact category has run the table is not filled, so this is refused."""
        if not self._synced("contact"):
            raise NotImplementedError(CONTACTS_OFF)
        return [m for m, c in self.local.section("contacts").items()
                if isinstance(c, dict) and c.get("contactStatus") == "FRIEND"]

    def all_chat_mids(self, include_invited=False):
        """The group list reads the local group table (status MEMBER / ON_INVITATION); no request."""
        if not self._synced("group"):
            raise NotImplementedError(GROUPS_OFF)
        out = []
        for m, g in self.local.section("groups").items():
            if not isinstance(g, dict):
                continue
            if g.get("_membership", "MEMBER") == "MEMBER" or include_invited:
                out.append(m)
        return out

    def groups(self, chat_mids, force=False):
        """GroupDataManager.getGroupData (xm3.r) reads the local group table and returns null when
        the group is missing; getChats is never asked for a read. The table is filled by the full
        sync's group category and kept current by the push stream's group operations (push.py);
        before that category has completed, a group that is not stored is an error here."""
        stored = self.local.section("groups")
        missing = [m for m in dict.fromkeys(chat_mids) if m and m not in stored]
        if missing and not self._synced("group"):
            raise LineError(GROUPS_OFF)
        return {m: stored[m] for m in chat_mids if isinstance(stored.get(m), dict)}

    def read_ranges(self, chat_id):
        """ij8.e.a(): getMessageReadRange only while the chat has no stored sync time (lj8.a); the
        stored snapshot afterwards (later changes arrive as push operations in the app). The app
        asks when the chat's message list is shown (z68.t); get_read_status stands for that. For
        a group the member list is needed too, which is not available (groups()), so nothing is
        requested for a group that is not stored."""
        row = self.local.read_ranges(chat_id)
        if row is not None:
            return row.get("ranges") or {}
        if chat_id[:1] not in ("u", "U") and chat_id not in self.local.section("groups"):
            if not self._synced("group"):
                raise LineError(GROUPS_OFF)
            return {}
        ranges = super().read_ranges(chat_id)
        self.local.save_read_ranges(chat_id, ranges)
        return ranges

    def compose_mentions(self, parts):
        """The mention label the app sends: jg8.r → gi8.e.b(ctx, mid) → jg8.f.a, whose sent text is
        "@" + sendableMentioneeName (jg8/f.java:66-80, ne8.e.a S/E around it):
          own mid          the local profile's displayName (dw3.b.getProfile().h)
          a stored contact its server name (ContactData.serverName, jm3.u1.r0()), else its name
          not stored       the string resource 0x7f154978 of the system locale ("Unknown"; zh_TW /
                           zh_CN "不明", …): the app does not ask the server for it
          @All             resource 0x7f150c82 "All" in every locale (cj1.b.b)
        Nothing is requested here."""
        from . import config
        stored = self.local.section("contacts")
        me = self.profile or {}
        out = []
        for p in parts:
            if isinstance(p, dict) and p.get("mid") and not p.get("all"):
                mid = p["mid"]
                if mid == self.mid:
                    name = me.get("displayName") or ""
                else:
                    c = stored.get(mid) or {}
                    name = c.get("displayName") or c.get("displayNameOverridden") or \
                        unknown_label(config.LOCALE) if c else unknown_label(config.LOCALE)
                p = {**p, "name": name}
            out.append(p)
        return super().compose_mentions(out)

    # Per content type (src/native/media.py NativeMedia.send, AndroidClient.media_message_flow):
    #   image   flow V1 (POST /r/{talk|g2}/m/reqseq) or V2 (emi upload + preview + E2EE sendMessage);
    #           groups (send_image_group) as pk8.p / pk8.o
    #   file    as_file=True, V1 (content-type = Android 14 MimeTypeMap) or V2 (emf); extension must be
    #           in function.file.extension.whitelist
    #   voice   MP4 / M4A audio (V1 or V2 ema), duration as MediaPlayer reads it
    #   resend  an image this account uploaded before is copied on the server (qk8.c hit → copy.obs
    #           on legy /oa, h51.v / h51.h), with the app's fallback to a new upload
    #   video   re-encoded with ffmpeg to the app's transcoding targets (h51.f0.a / f87.l.g); V1
    #           "<UUID>.mp4" upload with duration; V2 (emv main + __ud-preview + __ud-hash, E2EE
    #           sendMessage) when LINE_ANDROID_DENSITY_DPI is set; copy.obs first on a cache hit
    #   refused with the reason (MediaUnsupported): video in flow V2 without LINE_ANDROID_DENSITY_DPI
    #           (preview = 240dp in px), video without ffmpeg / ffprobe, transcoded result over 200 MB
    media_send_supported = True

    def send_image_group(self, chat_id, items, quality):
        return self.c.media.send_images(chat_id, items, original=(quality == "original"))

    def is_e2ee_chat(self, chat_id):
        """Encrypted only when the app would encrypt (lh8.c.b()); no negotiation call otherwise.
        (After a send the chat's state is stored, so this makes no request.) Square chats (m… / t…)
        are never encrypted: kk8.e4 skips mk8.b for them and da1.f never negotiates them."""
        if chat_id[:1] in ("m", "t"):
            return False
        try:
            return bool(self.c.e2ee_send_enabled() and self.c.e2ee.negotiate(chat_id))
        except Exception:
            return False

    def send_text(self, chat_id, text, metadata, reply_to):
        try:
            return super().send_text(chat_id, text, metadata, reply_to)
        except (NotImplementedError, CompactError) as e:
            raise LineError(str(e)) from None

    def get_db_key(self, refresh: bool = False) -> str:
        raise LineError("LINE for Android has no local database key (getEncryptedIdentity is Mac only)")

    def download_sticker(self, meta: dict) -> tuple[bytes, bool]:
        """The sticker's bubble image from the sticker CDN (sticker_cdn.py), no LINE token."""
        from .sticker_cdn import fetch
        return fetch(meta)


    # ── stickers ──

    def fetch_owned_stickers(self) -> list[dict]:
        """The account's sticker packages (ShopService getOwnedProductSummaries, /TSHOP4)."""
        try:
            return self.c.get_owned_product_summaries("stickershop")
        except NativeError as e:
            raise LineError(f"could not list the owned stickers: {e}") from None

    def fetch_package_info(self, package_id: str, version: int, sticker_hash: str = "") -> dict:
        """A package's sticker ids from the sticker CDN's productInfo.meta (sticker_cdn.py)."""
        from .sticker_cdn import fetch_product_info
        return fetch_product_info(package_id, version, sticker_hash)

    def send_sticker(self, chat_id: str, meta: dict, reply_to: str | None) -> dict:
        """A sticker message (contentType 7, no text) through the send path text uses."""
        if chat_id[:1] in ("m", "t"):
            raise LineError("stickers are not sent to Square chats")
        try:
            return self.c.send_message(chat_id, None, content_type=7, metadata=meta, reply_to=reply_to) or {}
        except NativeError as e:
            if e.code == 32:
                raise LineError("USER_NOT_STICKER_OWNER: this account does not own that sticker package "
                                "(not sent, not retried)") from None
            raise
        except (NotImplementedError, CompactError) as e:
            raise LineError(str(e)) from None

    # ── reactions (ke8/m1.java) & forward (jk8/o.java) ──

    def react(self, chat_id: str, message_id: str, reaction: str | None) -> None:
        """MessageDataManager$updateMessageReaction$2 (jd13 ke8/m1.java:42-123):
        calls TalkService react / cancelReaction on /S4 (client.react), then updates the local
        reactions table (me8.a1.a insert or DELETE WHERE server_message_id=? AND member_id=?).
        Square chats (m… / t…) use SquareService reactToMessage on /SQ1 (not implemented) and are refused."""
        import time
        if chat_id[:1] in ("m", "t"):
            raise LineError("reactions are not supported on Square chats")
        try:
            self.c.react(message_id, reaction)
        except NativeError as e:
            if e.code == 64:                          # l9.MESSAGE_NOT_FOUND (jd13 jm8/l9.java:69, ke8/m1.java:107)
                raise LineError("MESSAGE_NOT_FOUND: the message no longer exists on the server", code=64) from None
            raise
        sid = int(message_id)
        if reaction:
            self.db.put_reaction(sid, self.mid, chat_id, reaction, None, int(time.time() * 1000))
        else:
            self.db.delete_reaction(sid, self.mid)

    def forward_message(self, from_chat_id: str, message: dict, to_chat_id: str) -> dict:
        """Forward a message following jk8.o.run() (jd13 jk8/o.java:138-415):
          - Text (ct 0, jk8/o.java:151-180 → jk8/p1.java:1037-1052 → kk8/e4.java:1177-1181):
            drops mentions (ne8.z first arg null), sends text via /S4 sendMessage with
            relatedMessageId = source server id, messageRelationType = 0 (FORWARD, jd11 jm8/rd.java:7),
            relatedMessageServiceCode = 1 (TALK, jd11 jm8/tg.java:8), encrypted for to_chat_id if E2EE.
          - Sticker (ct 7): refused — jk8/o.java does not handle ne8.g.q (jd5 ne8/g$q.java:8-42).
          - Image (1) / Video (2) / File (14): server-side OBS copy via NativeMedia.forward_android_media
            (jd5 h51/d.java:84-119, h51/v.java, h51/h.java; V2 copy also sends E2EE sendMessage with
            FORWARD relation).
        Square chats (m… / t…) as source or destination are refused."""
        from ..native.media import MediaUnsupported
        if from_chat_id[:1] in ("m", "t") or to_chat_id[:1] in ("m", "t"):
            raise LineError("forwarding to or from Square chats is not supported")
        ct = int(message.get("contentType") or 0)
        src_id = str(message.get("id") or "")
        if not src_id.isdigit() or int(src_id) <= 0:
            raise LineError(f"source message has no valid server id: {src_id!r}")
        if ct == 0:
            text = message.get("text")
            if text is None:
                raise LineError("cannot forward text message with empty/undecrypted text")
            try:
                res = self.c.send_message(to_chat_id, text, content_type=0, metadata=None,
                                          forward_from=src_id) or {}
            except (NotImplementedError, CompactError) as e:
                raise LineError(str(e)) from None
            return {**res, "content_type": 0, "text": text,
                    "local_message": {"from": self.mid, "to": to_chat_id, "contentType": 0, "text": text,
                                      "contentMetadata": res.get("contentMetadata") or {},
                                      "relatedMessageId": src_id, "messageRelationType": 0,
                                      "relatedMessageServiceCode": 1}}
        if ct == 7:
            raise LineError("forwarding sticker messages is not supported on LINE for Android "
                            "(jk8/o.java does not forward ne8.g.q sticker messages)")
        if ct in (1, 2, 14):
            try:
                return self.c.media.forward_android_media(message, to_chat_id)
            except (MediaUnsupported, NotImplementedError, CompactError) as e:
                raise LineError(str(e)) from None
        raise LineError(f"forwarding content type {ct} is not supported")

    # ── group announcements (/S4) & notes (/CH4 + /ext/note/nt) ──

    def get_announcements(self, chat_id: str) -> list[dict]:
        """Group announcements via TalkService getChatRoomAnnouncements on /S4 (ee8.e.d → ee8.q →
        ge8.a.a, jd13 ee8/e.java:324-387, ge8/a.java:31, 44-63, jd14 .../impl/o0.java:24-42).
        Only group chats (C...) are accepted; Square chats (m.../t...) and 1:1 chats are refused."""
        if chat_id[:1] in ("m", "t"):
            raise LineError("Square chats are not supported for announcements")
        if chat_id[:1] not in ("c", "C"):
            raise LineError("only group chats (C...) have announcements")
        return self.c.get_chat_room_announcements(chat_id)

    def get_notes(self, chat_id: str, limit: int = 10) -> dict:
        """Group notes via /CH4 issueChannelToken (+ getChannelInfo once) and legy HTTP/2 GET
        /ext/note/nt/api/v57/post/list.json (zz3.j.e → zz3.j.i, jd8 zz3/j.java:369-384, 502-517).
        Only group chats (C...) are accepted; Square chats and 1:1 chats are refused."""
        if chat_id[:1] in ("m", "t"):
            raise LineError("Square chats are not supported for group notes")
        if chat_id[:1] not in ("c", "C"):
            raise LineError("only group chats (C...) have group notes")
        try:
            return self.c.get_group_notes(chat_id, limit=limit)
        except NotImplementedError as e:
            raise LineError(str(e)) from None

    def get_note_comments(self, chat_id: str, post_id: str, limit: int = 20) -> dict:
        """Group note comments via GET /ext/note/nt/api/v57/comment/getList.json
        (zz3.a.a, jd8 zz3/a.java:40-65; actorId from cache or post/get.json, jd8 zz3/j.java:334-360)."""
        if chat_id[:1] in ("m", "t"):
            raise LineError("Square chats are not supported for group notes")
        if chat_id[:1] not in ("c", "C"):
            raise LineError("only group chats (C...) have group notes")
        try:
            return self.c.get_group_note_comments(chat_id, post_id, limit=limit)
        except NotImplementedError as e:
            raise LineError(str(e)) from None

    def comment_note(self, chat_id: str, post_id: str, text: str,
                     recall_infos: list[dict] | None = None) -> dict:
        """Create a comment on a group note via POST /ext/note/nt/api/v57/comment/create.json
        (zz3.a.b, jd8 zz3/a.java:81-208; sx3/r0.java:38-46)."""
        if chat_id[:1] in ("m", "t"):
            raise LineError("Square chats are not supported for group notes")
        if chat_id[:1] not in ("c", "C"):
            raise LineError("only group chats (C...) have group notes")
        try:
            return self.c.comment_group_note(chat_id, post_id, text, recall_infos=recall_infos)
        except NotImplementedError as e:
            raise LineError(str(e)) from None


class AndroidPlatform(NativePlatform):
    name = "android"
    device = config.ANDROID_TABLET
    client_cls = AndroidClient
    backend_cls = AndroidBackend

    def transport(self) -> AndroidTransport:
        return AndroidTransport(device=self.device)

    def open(self) -> AndroidBackend:
        """A start with the saved login: the splash task's resend of a failed
        notifyRegistrationComplete (AndroidClient.startup) runs first."""
        backend = super().open()
        try:
            backend.c.startup()
        except Exception:
            pass
        return backend

    @staticmethod
    def wipe_local(mid: str) -> list[str]:
        """clearApplicationUserData() as the app does on a forced logout of a secondary device:
        the token, login certificate, E2EE keys, counters, configurations, android_local.json and
        android_local.db of this account, without any server call."""
        import json
        from ..common.filelock import unlink_retry
        from ..native.client import SeqStore
        from .local_db import AndroidLocalDB, db_file
        from .local_store import local_file
        from .settings import state_file
        d = config.ANDROID_TABLET
        removed = []
        for f, name in ((d.tokens_file, "token"), (d.cert_file, "login_certificate")):
            if f.exists():
                if not unlink_retry(f):          # Windows: another process is reading it; never leave it
                    raise PermissionError(f"{f.name} is in use by another process; close it and log out again")
                removed.append(name)
        for f, name in ((d.e2ee_keys_file, "e2ee_keys"), (local_file(d.tokens_file), "local_state"),
                        (state_file(d.tokens_file), "configurations"),
                        (d.tokens_file.with_name(d.tokens_file.name.replace("tokens", "counters")), "counters")):
            if f.exists():
                try:
                    # clearApplicationUserData also deletes the app's own files ("@app", left by older versions)
                    if SeqStore(f).update(lambda data: any([data.pop(k, None) is not None for k in (mid, "@app")])):
                        removed.append(name)
                except (ValueError, json.JSONDecodeError):
                    unlink_retry(f)
                    removed.append(name)
        if AndroidLocalDB(db_file(d.tokens_file), mid).forget():
            removed.append("local_db")
        return removed

    def logout(self, backend, forget_certificate=False):
        """As NativePlatform.logout, plus this account's android_local.json entry: it holds the
        unwrapped group keys, and the key file is deleted too. (Whether the app clears its local
        databases on logout was not traced; android_configurations.json is kept as before.)"""
        mid = getattr(backend, "mid", None) if isinstance(backend, AndroidBackend) else None
        if mid is None:
            try:
                mid = self._saved().get("mid")
            except Exception:
                mid = None
        result = super().logout(backend, forget_certificate)
        if mid:
            from .local_store import local_file
            from ..native.client import SeqStore
            path = local_file(self.device.tokens_file)
            if path.exists():
                removed = SeqStore(path).update(lambda data: data.pop(mid, None) is not None)
                if removed:
                    result.setdefault("removed", []).append("local_state")
            from .local_db import AndroidLocalDB, db_file
            if AndroidLocalDB(db_file(self.device.tokens_file), mid).forget():
                result.setdefault("removed", []).append("local_db")
        return result
