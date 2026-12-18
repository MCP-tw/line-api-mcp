"""
Account: one LINE account, the same on every platform.

Every rule that does not depend on how we talk to LINE lives here once: caches, human-like
pacing, the read-receipt rule, "read by" from read ranges, search by scrolling, the unread
overview, @mentions, the unsend time limit and saving media. A platform only provides a
Backend (backend.py) with the low-level calls.

Results are plain JSON-friendly dicts (the MCP tools return them as they are); messages are
formatted by `format_message`. The rules follow the LINE Chrome extension 3.7.2, where they
were verified live:
  * caches: chat list / read ranges 30 s (LINE_CACHE_BOXES_TTL), a chat's latest 50 messages
    60 s (LINE_CACHE_MESSAGES_TTL); friend / group lists once per session (refresh=True reloads)
  * read receipt: only up to the newest message newer than lastSeenMessageId that is not mine
    and not SKIP_BADGE_COUNT; nothing is sent otherwise
  * "read by": a member read message id if startMessageId < id <= endMessageId in one of their
    ranges; only current group members count, sender and me excluded
  * official accounts: contact type 8 (PROMOTION_BOT) or capableBuddy
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from ..common.pacing import Pacer
from .backend import Backend, LineError

CACHE_TTL_BOXES = float(os.environ.get("LINE_CACHE_BOXES_TTL", "30"))
CACHE_TTL_MESSAGES = float(os.environ.get("LINE_CACHE_MESSAGES_TTL", "60"))
MEDIA_DIR = Path(os.environ.get("LINE_DOWNLOAD_DIR") or str(Path.home() / "Downloads" / "LINE")).expanduser()
MAX_SEND_BYTES = 1024 ** 3
PAGE = 50

CONTENT_TYPES = {
    0: "text", 1: "image", 2: "video", 3: "audio", 4: "html", 5: "pdf", 6: "call", 7: "sticker",
    8: "presence", 9: "gift", 10: "groupboard", 11: "applink", 12: "link", 13: "contact", 14: "file",
    15: "location", 16: "post", 17: "rich", 18: "chat_event", 19: "music", 20: "payment",
    21: "ext_image", 22: "flex",
}
TEXT_EXTS = {".txt", ".csv", ".json", ".md", ".log", ".xml", ".yaml", ".yml", ".sql", ".ini", ".tsv"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_EXT_BY_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
                "video/mp4": ".mp4", "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/mpeg": ".mp3",
                "application/pdf": ".pdf"}
_DEFAULT_EXT = {1: ".jpg", 2: ".mp4", 3: ".m4a", 14: ""}
_MENTION_TOKEN = re.compile(r"\{@(all|[URC][0-9A-Za-z_\-]{20,})\}", re.I)
# Square (m…) chats mention members by squareMemberMid (mid type p, LINE for Mac 0x101cd5d00)
_SQUARE_MENTION_TOKEN = re.compile(r"\{@(all|p[0-9A-Za-z_\-]{20,})\}", re.I)


# ── helpers (no account state) ──

def chat_kind(chat_id: str) -> str:
    return {"U": "user", "C": "group", "R": "room", "M": "square"}.get(chat_id[:1].upper(), "unknown")


def is_user(mid: str | None) -> bool:
    return bool(mid) and mid[:1] in "uU"


def is_group(mid: str | None) -> bool:
    return bool(mid) and mid[:1] in "cC"


def to_type(chat_id: str) -> int:
    return {"U": 0, "R": 1, "C": 2, "M": 4}.get(chat_id[:1].upper(), 0)    # M: Square chat (LINE for Mac)


def msg_time(m: dict) -> int:
    return int(m.get("deliveredTime") or m.get("createdTime") or 0)


def iso_time(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return ""


def contact_name(c: dict | None) -> str:
    if not c:
        return ""
    return c.get("displayNameOverridden") or c.get("displayName") or ""


def is_official(contact: dict | None) -> bool:
    """3.7.2 treats contact.type == PROMOTION_BOT (8) as an official account; capableBuddy agrees."""
    return bool(contact) and (contact.get("type") == 8 or bool(contact.get("capableBuddy")))


def mentionees(m: dict) -> list[dict]:
    raw = (m.get("contentMetadata") or {}).get("MENTION")
    try:
        return (json.loads(raw) if isinstance(raw, str) else raw or {}).get("MENTIONEES") or []
    except ValueError:
        return []


def readers(message_id: str, ranges: dict) -> list[str]:
    """3.7.2 read count rule: a member read the message if startMessageId < id <= endMessageId."""
    mid = int(message_id)
    return [member for member, rs in ranges.items()
            if any(int(r.get("startMessageId") or 0) < mid <= int(r.get("endMessageId") or 0) for r in rs or [])]


def parse_mentions(text: str, square: bool = False) -> list:
    """Split text at {@<mid>} / {@all} into compose_mentions parts (square: p… member mids)."""
    parts, pos = [], 0
    for m in (_SQUARE_MENTION_TOKEN if square else _MENTION_TOKEN).finditer(text):
        if m.start() > pos:
            parts.append(text[pos:m.start()])
        tok = m.group(1)
        parts.append({"all": True} if tok.lower() == "all" else {"mid": tok})
        pos = m.end()
        if text[pos:pos + 1] == " ":  # compose_mentions adds the space itself
            pos += 1
    if pos < len(text):
        parts.append(text[pos:])
    return parts


def format_message(m: dict, names: dict[str, str], me: str) -> dict:
    ct = m.get("contentType", 0)
    out = {
        "id": m.get("id"),
        "time": iso_time(m.get("deliveredTime") or m.get("createdTime")),
        "from": m.get("from"),
        "from_name": names.get(m.get("from"), ""),
        "is_me": m.get("from") == me,
        "type": CONTENT_TYPES.get(ct, str(ct)),
        "encrypted": bool((m.get("contentMetadata") or {}).get("e2eeVersion")),
    }
    if m.get("_unsent"):                     # retracted: no content (and no encryption mark) is left
        del out["encrypted"]
        out["unsent"] = True
        return out
    if m.get("_e2eeError"):
        out["error"] = f"decrypt failed: {m['_e2eeError']}"
    if m.get("_reactions"):                  # Android: the local reactions table (ops 139 / 140)
        out["reactions"] = [{"from": r.get("member_id"), "from_name": names.get(r.get("member_id"), ""),
                             "type": r.get("reaction_type") or "custom",
                             **({"custom": r["custom_reaction"]} if r.get("custom_reaction") else {}),
                             "time": iso_time(r.get("reaction_time_millis"))} for r in m["_reactions"]]
    if ct == 0 and m.get("text") is not None:
        out["text"] = m["text"]
    elif ct == 7:
        meta = m.get("contentMetadata") or {}
        pkg, sid = str(meta.get("STKPKGID", "")), str(meta.get("STKID", ""))
        from ..common.stickers import STORE
        desc = STORE.descriptions().get((pkg, sid))
        out["text"] = f"[sticker: {desc}]" if desc else f"[sticker {pkg}/{sid}]"
        out["sticker"] = {"package_id": pkg, "sticker_id": sid,
                          **({"description": desc} if desc else {"described": False})}
    elif ct == 14:
        out["text"] = f"[file {(m.get('contentMetadata') or {}).get('FILE_NAME', '')}]"
    elif ct == 15 and m.get("location"):
        loc = m["location"]
        out["text"] = f"[location {loc.get('title') or loc.get('address') or ''}]"
    elif m.get("text"):
        out["text"] = m["text"]
    if ct in (1, 2, 3, 14):
        out["media"] = True  # open with get_media(chat_id, id)
    if m.get("relatedMessageId"):              # messageRelationType 0 FORWARD, 3 REPLY (jm8.rd)
        key = "forwarded_from" if m.get("messageRelationType") == 0 else "reply_to"
        out[key] = m["relatedMessageId"]
    ms = mentionees(m)
    if ms:
        out["mentions"] = [("@all" if "A" in x else names.get(x.get("M"), x.get("M"))) for x in ms]
        out["mentions_me"] = any(("A" in x) or x.get("M") == me for x in ms)
    return out


def _sniff_ext(data: bytes) -> str | None:
    sig = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"GIF8": ".gif", b"%PDF": ".pdf"}
    for k, v in sig.items():
        if data.startswith(k):
            return v
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:8] == b"ftyp":
        return ".mp4"
    return None


_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _safe(name: str) -> str:
    import sys
    limit = 80 if sys.platform == "win32" else 120
    keep = "".join(ch if ch.isalnum() or ch in " ._-()[]" else "_" for ch in name).strip(" .")
    keep = keep[:limit].strip(" .") or "file"
    if keep.split(".", 1)[0].upper() in _WIN_RESERVED:
        keep = "_" + keep
    return keep


class Account:
    """A logged-in LINE account. Get one with `src.open_account(platform)`."""

    def __init__(self, backend: Backend, pacer: Pacer | None = None):
        self.b = backend
        self.pacer = pacer or Pacer()   # LINE_PACING=0 disables
        self._lock = threading.RLock()
        self._contact_ids: list[str] | None = None
        self._chat_mids: list[str] | None = None
        self._boxes: list[dict] | None = None
        self._boxes_at = 0.0
        self._recent: dict[str, tuple[float, list[dict]]] = {}      # chat -> (at, newest-first page)
        self._ranges: dict[str, tuple[float, dict]] = {}            # chat -> (at, ranges)
        self._index: dict[str, dict[str, dict]] = {}                # chat -> message id -> message

    @property
    def platform(self) -> str:
        return self.b.platform

    @property
    def mid(self) -> str:
        return self.b.mid

    def translate(self, e: Exception) -> Exception:
        return self.b.translate(e)

    # ── cached data ──

    def boxes(self, force: bool = False) -> list[dict]:
        """Chat list, reused for CACHE_TTL_BOXES seconds."""
        if force or self._boxes is None or time.monotonic() - self._boxes_at > CACHE_TTL_BOXES:
            self._boxes = self.b.message_boxes()
            self._boxes_at = time.monotonic()
        return self._boxes

    def recent(self, chat_id: str, force: bool = False) -> list[dict]:
        """Latest page (50) of a chat, newest first, reused for CACHE_TTL_MESSAGES seconds."""
        if not self.b.history_supported:
            # no server history (LINE for Android): only the messages known in this process
            return sorted(self._index.get(chat_id, {}).values(), key=msg_time, reverse=True)
        hit = self._recent.get(chat_id)
        if not force and hit and time.monotonic() - hit[0] <= CACHE_TTL_MESSAGES:
            return hit[1]
        msgs = sorted(self.b.recent_messages(chat_id) or [], key=msg_time, reverse=True)
        self._recent[chat_id] = (time.monotonic(), msgs)
        seen = self._index.setdefault(chat_id, {})
        for m in msgs:
            seen[m["id"]] = m
        return msgs

    def read_ranges(self, chat_id: str, force: bool = False) -> dict:
        """{member mid: [ranges]}, reused for CACHE_TTL_BOXES seconds. Platforms that fetch them
        once per chat (read_ranges_once, LINE for Android) keep that snapshot; force is ignored."""
        if self.b.read_ranges_once:
            return self.b.read_ranges(chat_id)
        hit = self._ranges.get(chat_id)
        if not force and hit and time.monotonic() - hit[0] <= CACHE_TTL_BOXES:
            return hit[1]
        ranges = self.b.read_ranges(chat_id)
        self._ranges[chat_id] = (time.monotonic(), ranges)
        return ranges

    def find_message(self, chat_id: str, message_id: str) -> dict | None:
        msg = self._index.get(chat_id, {}).get(message_id)
        if msg is None and self.b.history_supported:
            self.recent(chat_id)
            msg = self._index.get(chat_id, {}).get(message_id)
        return msg

    def _box_for(self, chat_id: str) -> dict | None:
        for b in self.boxes():
            if b.get("id") == chat_id:
                return b
        return self.b.message_box(chat_id)

    def _group(self, chat_id: str) -> dict:
        return self.b.groups([chat_id]).get(chat_id) or {}

    @staticmethod
    def _member_mids(group: dict) -> list[str]:
        return list((((group.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {}))

    def names(self, mids: list) -> dict[str, str]:
        mids = [m for m in dict.fromkeys(mids) if m]
        users = [m for m in mids if is_user(m) and m != self.mid]
        groups = [m for m in mids if is_group(m)]
        out: dict[str, str] = {}
        if users:
            contacts = self.b.contacts(users)
            for m in users:
                out[m] = contact_name(contacts.get(m))
        if groups:
            try:
                chats = self.b.groups(groups)
            except LineError:
                chats = {}              # LINE for Android: groups only from its local store
            for m in groups:
                out[m] = (chats.get(m) or {}).get("chatName") or ""
        square = [m for m in mids if m[:1] in "mMpP"]       # Square chats / members (LINE for Mac)
        if square and callable(getattr(self.b, "square_names", None)):
            out.update(self.b.square_names(square))
        if self.mid in mids:
            out[self.mid] = (self.b.profile or {}).get("displayName") or "me"
        return out

    def _official_set(self, chat_ids: list[str]) -> set[str]:
        users = [m for m in chat_ids if is_user(m)]
        contacts = self.b.contacts(users) if users else {}
        return {m for m in users if is_official(contacts.get(m))}

    def official_chats(self, chat_ids: list[str]) -> set[str]:
        return self._official_set(chat_ids)

    def _box_time(self, box: dict) -> int:
        t = max((msg_time(m) for m in box.get("lastMessages") or []), default=0)
        if not t:                       # boxes without last messages (Android): newest delivery time
            t = int(((box.get("lastDeliveredMessageId") or {}) if isinstance(
                box.get("lastDeliveredMessageId"), dict) else {}).get("deliveredTime") or 0)
        return t

    def _send_read_receipt(self, chat_id: str, newest_first: list[dict]) -> str | None:
        if not self.b.chat_list_supported:
            # no chat list → no lastSeenMessageId: what is unread is unknown, so nothing is sent
            return None
        box = self._box_for(chat_id) or {}
        last_seen = int(box.get("lastSeenMessageId") or 0)
        target = next((m for m in newest_first
                       if int(m.get("id") or 0) > last_seen and m.get("from") != self.mid
                       and (m.get("contentMetadata") or {}).get("SKIP_BADGE_COUNT") != "true"), None)
        if not target:
            return None
        self.b.send_chat_checked(chat_id, target["id"])
        box["unreadCount"] = "0"
        box["lastSeenMessageId"] = target["id"]
        return target["id"]

    def _remember_sent(self, chat_id: str, sent: dict) -> None:
        """Put a sent message in the local store, so reading / unsending needs no refetch."""
        self._index.setdefault(chat_id, {})[sent["id"]] = sent
        store = getattr(self.b, "store_sent", None)     # LINE for Android: its local chat_history
        if callable(store):
            store(chat_id, sent)
        if chat_id in self._recent:
            at, page = self._recent[chat_id]
            self._recent[chat_id] = (at, [sent] + page)

    def _with_cache(self, result: dict) -> dict:
        """Add when the lists were fetched, for platforms that read them from a local cache (LINE
        for Mac: the last server-triggered full sync; refresh=True does not fetch them again)."""
        info = getattr(self.b, "cache_info", None)
        info = info() if callable(info) else None
        if info:
            result["cache"] = info
        return result

    # ── account ──

    def whoami(self) -> dict:
        """The logged-in account (mid, display name, region) and whether E2EE keys are loaded."""
        p = self.b.profile or {}
        return {"platform": self.platform, "mid": self.mid, "display_name": p.get("displayName"),
                "region": p.get("regionCode"), "status_message": p.get("statusMessage"),
                "e2ee_enabled": self.b.e2ee_enabled}

    # ── find ──

    def search_contacts(self, query: str = "", limit: int = 20, refresh: bool = False) -> dict:
        """Friends whose display name or your nickname contains `query` (case-insensitive)."""
        with self._lock:
            self.pacer.before_action()
            if self._contact_ids is None or refresh:
                self._contact_ids = self.b.all_contact_ids()
            contacts = self.b.contacts(self._contact_ids, force=refresh)
            q = query.strip().lower()
            hits = []
            for m in self._contact_ids:
                contact = contacts.get(m)
                if not contact:
                    continue
                names = [contact.get("displayName") or "", contact.get("displayNameOverridden") or ""]
                if q and not any(q in n.lower() for n in names):
                    continue
                hits.append({"mid": contact.get("mid") or m, "display_name": names[0],
                             "nickname": names[1] or None, "status_message": contact.get("statusMessage")})
            return self._with_cache({"total_friends": len(self._contact_ids), "matches": len(hits),
                                     "contacts": hits[:max(1, limit)]})

    def search_groups(self, query: str = "", limit: int = 20, include_invited: bool = False,
                      refresh: bool = False) -> dict:
        """Groups you are in whose name contains `query`."""
        with self._lock:
            self.pacer.before_action()
            if self._chat_mids is None or refresh:
                self._chat_mids = self.b.all_chat_mids(include_invited)
                if refresh and callable(getattr(self.b, "refresh_squares", None)):
                    self.b.refresh_squares()        # LINE for Mac: getJoinedSquareChats
            chats = self.b.groups(self._chat_mids, force=refresh)
            q = query.strip().lower()
            hits = []
            for m in self._chat_mids:
                chat = chats.get(m)
                if not chat:
                    continue
                name = chat.get("chatName") or ""
                if q and q not in name.lower():
                    continue
                hits.append({"chat_id": chat.get("chatMid") or m, "name": name,
                             "member_count": len(self._member_mids(chat))})
            if callable(getattr(self.b, "square_chat_list", None)):     # joined Square chats (Mac)
                hits += [h for h in self.b.square_chat_list() if not q or q in h["name"].lower()]
            return self._with_cache({"total_groups": len(self._chat_mids), "matches": len(hits),
                                     "groups": hits[:max(1, limit)]})

    def list_recent_chats(self, limit: int = 20, refresh: bool = False, exclude_official: bool = False) -> dict:
        """Chats by latest activity with unread count and last message."""
        with self._lock:
            self.pacer.before_action()
            if refresh and callable(getattr(self.b, "refresh_squares", None)):
                self.b.refresh_squares()            # LINE for Mac: getJoinedSquareChats
            boxes = sorted(self.boxes(force=refresh), key=self._box_time, reverse=True)
            if exclude_official:
                official = self._official_set([b["id"] for b in boxes])
                boxes = [b for b in boxes if b["id"] not in official]
            boxes = boxes[:max(1, limit)]
            last_msgs = [(b.get("lastMessages") or [None])[0] for b in boxes]
            names = self.names([b["id"] for b in boxes] + [m.get("from") for m in last_msgs if m])
            out = []
            for b, m in zip(boxes, last_msgs):
                item = {"chat_id": b["id"], "kind": chat_kind(b["id"]), "name": names.get(b["id"], "")}
                if self.b.box_unread_counts:
                    item["unread"] = int(b.get("unreadCount") or 0)
                if m:
                    item["last_message"] = format_message(m, names, self.mid)
                out.append(item)
            return self._with_cache({"chats": out})

    def list_unread(self, limit: int = 20, messages_per_chat: int = 5, exclude_official: bool = True,
                    refresh: bool = False) -> dict:
        """Unread chats, newest activity first, with up to 5 latest messages each. Never marks read."""
        if not self.b.box_unread_counts:
            raise NotImplementedError(
                f"{self.platform}: " + (getattr(self.b, "unread_unsupported_reason", None) or
                "the chat list of this platform has no unread counts (LINE for Android "
                "calls getMessageBoxes with withUnreadCount=false and no last messages), so listing "
                "unread chats is switched off"))
        with self._lock:
            self.pacer.before_action()
            boxes = self.boxes(force=refresh)
            all_unread = sorted([b for b in boxes if int(b.get("unreadCount") or 0) > 0],
                                key=self._box_time, reverse=True)
            official = self._official_set([b["id"] for b in all_unread])
            people = [b for b in all_unread if b["id"] not in official]
            unread = (people if exclude_official else all_unread)[:max(1, limit)]
            per = max(1, min(messages_per_chat, 5))  # getMessageBoxes returns at most 5 per chat
            msgs = {b["id"]: (b.get("lastMessages") or [])[:per] for b in unread}
            names = self.names([b["id"] for b in unread]
                               + [m.get("from") for ms in msgs.values() for m in ms]
                               + [x.get("M") for ms in msgs.values() for m in ms for x in mentionees(m)])
            out = []
            for b in unread:
                formatted = [format_message(m, names, self.mid) for m in msgs[b["id"]]]
                formatted.sort(key=lambda m: m["time"])
                for m in msgs[b["id"]]:
                    self._index.setdefault(b["id"], {})[m["id"]] = m
                out.append({"chat_id": b["id"], "kind": chat_kind(b["id"]), "name": names.get(b["id"], ""),
                            "official": b["id"] in official,
                            "unread": int(b.get("unreadCount") or 0),
                            **({"unread_is_minimum": True} if b.get("unreadExact") is False else {}),
                            "mentions_me": any(m.get("mentions_me") for m in formatted),
                            "latest_messages": formatted})
            n = lambda bs: sum(int(b.get("unreadCount") or 0) for b in bs)  # noqa: E731
            result = {"unread_chats": len(all_unread), "unread_messages": n(all_unread),
                      "people_and_groups": {"chats": len(people), "messages": n(people)},
                      "official_accounts": {"chats": len(all_unread) - len(people),
                                            "messages": n(all_unread) - n(people)},
                      "showing": "people and groups only" if exclude_official else "all",
                      "chats": out}
            if any(b.get("unreadExact") is False for b in all_unread):
                # LINE for Mac: a chat the full sync's message step did not count (failed)
                # keeps the chat list's seed, a lower bound
                result["note"] = ("some counts are lower bounds (unread_is_minimum): the last full "
                                  "sync could not count those chats and only saw their newest message")
            return self._with_cache(result)

    def get_group_members(self, chat_id: str, include_invitees: bool = False) -> dict:
        """Members of a group: mid, display name, your nickname, friend or not."""
        with self._lock:
            if chat_kind(chat_id) == "square" and callable(getattr(self.b, "square_members", None)):
                self.pacer.before_action()
                return self.b.square_members(chat_id)
            if not is_group(chat_id):
                raise ValueError("not a group chat id (C...)")
            self.pacer.before_action()
            chat = self.b.groups([chat_id]).get(chat_id)
            if not chat:
                raise LookupError("group not found (or you are not a member)")
            extra = (chat.get("extra") or {}).get("groupExtra") or {}
            members = list((extra.get("memberMids") or {}).keys())
            invitees = list((extra.get("inviteeMids") or {}).keys()) if include_invitees else []
            others = [m for m in members + invitees if m != self.mid]
            contacts = self.b.group_member_contacts(others) if others else {}
            friends = set(self._contact_ids or [])

            def row(mid, invited=False):
                if mid == self.mid:
                    return {"mid": mid, "display_name": (self.b.profile or {}).get("displayName"), "is_me": True}
                ct = contacts.get(mid) or {}
                r = {"mid": mid, "display_name": ct.get("displayName"),
                     "nickname": ct.get("displayNameOverridden") or None}
                if friends:
                    r["is_friend"] = mid in friends
                if invited:
                    r["invited"] = True
                return r

            return {"chat_id": chat_id, "name": chat.get("chatName"), "member_count": len(members),
                    "members": [row(m) for m in members] + [row(m, True) for m in invitees]}

    # ── read ──

    def get_messages(self, chat_id: str, count: int = 20, before_message_id: str | None = None,
                     mark_as_read: bool = True, refresh: bool = False) -> dict:
        """Messages oldest first, decrypted. Like opening the chat: the latest 50 are loaded once
        and a read receipt is sent for new incoming messages (mark_as_read). before_message_id
        scrolls back from a message returned earlier (no read receipt)."""
        with self._lock:
            if not self.b.history_supported:
                raise NotImplementedError(self.b.history_unsupported_reason or
                                          f"reading chat history is not supported on {self.platform}")
            self.pacer.before_action()
            seen = self._index.setdefault(chat_id, {})
            if before_message_id:
                anchor = seen.get(before_message_id)
                if not anchor:
                    raise ValueError("before_message_id must be a message id returned earlier for this chat")
                msgs = self.b.previous_messages(chat_id, anchor, count)
                msgs = [m for m in msgs if m.get("id") != before_message_id]
            else:
                msgs = self.recent(chat_id, force=refresh)
            msgs = (msgs or [])[:max(1, min(count, 50))]
            for m in msgs:
                seen[m["id"]] = m
            names = self.names([chat_id] + [m.get("from") for m in msgs]
                               + [x.get("M") for m in msgs for x in mentionees(m)])
            ordered = sorted(msgs, key=msg_time)
            formatted = [format_message(m, names, self.mid) for m in ordered]
            if any(f["is_me"] for f in formatted):
                try:
                    ranges = self.read_ranges(chat_id, force=refresh)
                    current = set(self._member_mids(self._group(chat_id))) if is_group(chat_id) else None
                    for f in formatted:
                        if f["is_me"] and f["id"] and not str(f["id"]).startswith("local-"):
                            f["read_count"] = len([r for r in readers(f["id"], ranges)
                                                   if r != self.mid and (current is None or r in current)])
                except Exception:
                    pass
            self.pacer.mark_read(chat_id)
            read_up_to = None
            if mark_as_read and not before_message_id:
                read_up_to = self._send_read_receipt(chat_id, self.recent(chat_id))
            return {
                "read_receipt_sent": bool(read_up_to),
                "chat_id": chat_id, "chat_name": names.get(chat_id, ""), "kind": chat_kind(chat_id),
                "messages": formatted,
                "has_more": len(msgs) >= min(count, 50),
            }

    def search_messages(self, chat_id: str, query: str, max_pages: int = 4, limit: int = 20) -> dict:
        """Text search in one chat by scrolling back like a person: 50 per page, at most
        max_pages pages (hard cap 10)."""
        with self._lock:
            if not self.b.history_supported:
                raise NotImplementedError(self.b.history_unsupported_reason or
                                          f"reading chat history is not supported on {self.platform}")
            q = query.strip().lower()
            if not q:
                raise ValueError("query is empty")
            self.pacer.before_action()
            seen = self._index.setdefault(chat_id, {})
            batch = list(self.recent(chat_id))
            scanned, hits, oldest = 0, [], None
            for page in range(max(1, min(max_pages, 10))):
                if page:
                    if not oldest:
                        break
                    self.pacer.before_scroll()
                    batch = [m for m in (self.b.previous_messages(chat_id, oldest, PAGE) or [])
                             if m.get("id") != oldest["id"]]
                if not batch:
                    break
                for m in batch:
                    seen[m["id"]] = m
                    if q in (m.get("text") or "").lower():
                        hits.append(m)
                scanned += len(batch)
                oldest = min(batch, key=msg_time)
                if len(hits) >= limit:
                    break
            hits.sort(key=msg_time, reverse=True)
            hits = hits[:max(1, limit)]
            names = self.names([chat_id] + [m.get("from") for m in hits])
            return {"chat_id": chat_id, "chat_name": names.get(chat_id, ""), "query": query,
                    "scanned_messages": scanned,
                    "oldest_scanned": iso_time((oldest or {}).get("deliveredTime") or (oldest or {}).get("createdTime")),
                    "matches": [format_message(m, names, self.mid) for m in hits]}

    def get_read_status(self, chat_id: str, message_ids: list[str] | None = None, count: int = 5,
                        mine_only: bool = True, refresh: bool = False) -> dict:
        """Who read / did not read messages (message_ids, or the latest `count`, yours only by
        default). Never marks read."""
        with self._lock:
            self.pacer.before_action()
            if message_ids:
                msgs = [m for m in (self.find_message(chat_id, i) for i in message_ids) if m]
                missing = [i for i in message_ids if not self.find_message(chat_id, i)]
            else:
                recent = self.recent(chat_id, force=refresh)
                msgs = [m for m in recent if not mine_only or m.get("from") == self.mid][:max(1, min(count, 20))]
                missing = []
            msgs = [m for m in msgs if not str(m.get("id")).startswith("local-")]
            if not msgs:
                note = ("no matching messages (only the latest 50 are searched)" if self.b.history_supported
                        else f"no matching messages: on {self.platform} only messages sent in this "
                             "session are known (chat history is not read from the server)")
                return {"chat_id": chat_id, "messages": [], "missing": missing, "note": note}
            ranges = self.read_ranges(chat_id, force=refresh)
            if is_group(chat_id):
                members = [m for m in self._member_mids(self._group(chat_id)) if m != self.mid]
            elif is_user(chat_id):
                members = [chat_id]
            elif chat_kind(chat_id) == "square":
                members = []        # Square: only members seen reading are known (no member list)
            else:
                members = [m for m in ranges if m != self.mid]
            names = self.names(members + list(ranges) + [self.mid])
            out = []
            for m in sorted(msgs, key=msg_time):
                sender = m.get("from")
                # ranges also hold members who already left the group: count current members only.
                # The viewer never appears in ranges (they describe *other* members' reads).
                current = set(members) if is_group(chat_id) and members else None
                who = [r for r in readers(m["id"], ranges)
                       if r not in (self.mid, sender) and (current is None or r in current)]
                item = format_message(m, names, self.mid)
                item.update({"read_count": len(who), "read_by": [names.get(r) or r for r in who]})
                if members:
                    item["not_read_by"] = [names.get(x) or x for x in members
                                           if x not in who and x not in (self.mid, sender)]
                out.append(item)
            result = {"chat_id": chat_id, "chat_name": names.get(chat_id) or self.names([chat_id]).get(chat_id, ""),
                      "member_count": len(members) + 1 if members else None, "messages": out}
            if missing:
                result["missing"] = missing
            return result

    # STKOPT of a sticker package's stickerResourceType (q4 field 5): STATIC "", ANIMATION A, SOUND S,
    # ANIMATION_SOUND AS, POPUP P, POPUP_SOUND PS; NAME_TEXT (7) / PER_STICKER_TEXT (8) need user text
    _STKOPT = {1: "", 2: "A", 3: "S", 4: "AS", 5: "P", 6: "PS"}
    _TEXT_TYPES = (7, 8)

    def _need_stickers(self, what: str) -> None:
        if not hasattr(self.b, "fetch_owned_stickers"):
            raise NotImplementedError(f"{what} is not available on {self.platform} "
                                      "(only the Android login has the app's evidence)")

    def list_owned_stickers(self, refresh: bool = False) -> dict:
        """The sticker packages the account owns (ShopService, cached in stickers.db; refetched when
        refresh=True or nothing is cached)."""
        with self._lock:
            self._need_stickers("listing owned stickers")
            return {"packages": [self._package_info(p) for p in self._owned(refresh)]}

    def _owned(self, refresh: bool = False) -> list[dict]:
        from ..common.stickers import STORE
        rows = [] if refresh else STORE.owned(self.mid)
        if not rows:
            self.pacer.before_action()
            STORE.save_owned(self.mid, self.b.fetch_owned_stickers())
            rows = STORE.owned(self.mid)
        return rows

    def _owned_package(self, package_id: str) -> dict:
        """The owned package's row; the list is refetched once when it is not there."""
        from ..common.stickers import STORE
        pkg = str(package_id)
        for refresh in (False, True):
            for p in self._owned(refresh):
                if p["package_id"] == pkg:
                    return p
        raise LookupError(f"package {pkg} is not among the owned stickers (line_list_owned_stickers)")

    def _package_info(self, p: dict) -> dict:
        rt = p.get("resource_type")
        out = {"package_id": p["package_id"], "name": p.get("name") or "", "version": p.get("version"),
               "type": {1: "static", 2: "animation", 3: "sound", 4: "animation_sound", 5: "popup",
                        6: "popup_sound", 7: "name_text", 8: "per_sticker_text"}.get(rt, "static")}
        if rt in self._TEXT_TYPES:
            out["sendable"] = False
        return out

    def _sticker_meta(self, p: dict, sticker_id: str) -> dict:
        """contentMetadata of a sticker message, in the app's order (eh8.b.v()): STKPKGID, STKVER, STKID,
        STKOPT (not when empty), STKHASH (not when empty); all strings."""
        meta = {"STKPKGID": str(p["package_id"]), "STKVER": str(p.get("version") or 0), "STKID": str(sticker_id)}
        opt = self._STKOPT.get(p.get("resource_type"), "")
        if opt:
            meta["STKOPT"] = opt
        if p.get("hash"):
            meta["STKHASH"] = p["hash"]
        return meta

    def list_package_stickers(self, package_id: str) -> dict:
        """The sticker ids of an owned package (productInfo.meta, fetched once and cached) with the saved
        descriptions; undescribed ones are marked."""
        from ..common.stickers import STORE
        with self._lock:
            self._need_stickers("listing a package's stickers")
            p = self._owned_package(package_id)
            ids = STORE.package_stickers(p["package_id"])
            if not ids:
                self.pacer.before_action()
                info = self.b.fetch_package_info(p["package_id"], p.get("version") or 0, p.get("hash") or "")
                ids = info["stickers"]
                if not ids:
                    raise LookupError("the package lists no stickers")
                STORE.save_package_stickers(p["package_id"], ids, info.get("title"))
                p = STORE.package(self.mid, p["package_id"]) or p
            desc = STORE.descriptions()
            stickers = []
            for sid in ids:
                d = desc.get((p["package_id"], sid))
                stickers.append({"sticker_id": sid, **({"description": d} if d else {"described": False})})
            return {**self._package_info(p), "stickers": stickers}

    def list_frequent_stickers(self, limit: int = 20, days: int | None = None) -> dict:
        """The stickers the user sent most (Android login), counted from the local chat_history: only
        local data, nothing is sent to LINE. The app's own recent-sticker list is local as well."""
        from ..common.stickers import STORE
        with self._lock:
            db = getattr(self.b, "db", None)
            if not hasattr(self.b, "fetch_owned_stickers") or not hasattr(db, "own_sticker_usage"):
                raise NotImplementedError(f"frequent stickers are not available on {self.platform} "
                                          "(only the Android login has the app's evidence)")
            since = int((time.time() - days * 86400) * 1000) if days else None
            rows = db.own_sticker_usage(limit, since)
            desc = STORE.descriptions()
            owned = {p["package_id"]: p for p in STORE.owned(self.mid)}
            out = []
            for pkg, sid, n, last in rows:
                item = {"package_id": pkg, "sticker_id": sid, "count": n, "last_used": iso_time(last)}
                d = desc.get((pkg, sid))
                item.update({"description": d} if d else {"described": False})
                if owned:
                    item["owned"] = pkg in owned
                if pkg in owned and owned[pkg].get("name"):
                    item["package_name"] = owned[pkg]["name"]
                out.append(item)
            return {"stickers": out}

    def send_sticker(self, chat_id: str, package_id: str, sticker_id: str,
                     reply_to_message_id: str | None = None) -> dict:
        """Send a sticker of an owned package. Not idempotent."""
        from ..common.stickers import STORE
        with self._lock:
            self._need_stickers("sending stickers")
            if chat_kind(chat_id) == "square":
                raise ValueError("stickers are not sent to Square chats")
            p = self._owned_package(package_id)
            if p.get("resource_type") in self._TEXT_TYPES:
                raise ValueError("this sticker package needs text typed by the user (text stickers); not supported")
            sid = str(sticker_id)
            if sid not in STORE.package_stickers(p["package_id"]):
                self.list_package_stickers(p["package_id"])
                if sid not in STORE.package_stickers(p["package_id"]):
                    raise LookupError(f"sticker {sid} is not in package {p['package_id']} (line_list_package_stickers)")
            meta = self._sticker_meta(p, sid)
            self.pacer.before_send(chat_id, "[sticker]")
            res = self.b.send_sticker(chat_id, meta, reply_to_message_id) or {}
            if res.get("id"):
                sent = {"to": chat_id, "toType": to_type(chat_id), "contentType": 7, "text": None,
                        "contentMetadata": meta, **res, "from": self.mid,
                        "createdTime": res.get("createdTime") or str(int(time.time() * 1000))}
                if reply_to_message_id:
                    sent["relatedMessageId"] = reply_to_message_id
                self._remember_sent(chat_id, sent)
            return {"sent": True, "message_id": res.get("id"), "time": iso_time(res.get("createdTime")),
                    "package_id": p["package_id"], "sticker_id": sid}

    def get_sticker_image(self, chat_id: str | None = None, message_id: str | None = None, *,
                          package_id: str | None = None, sticker_id: str | None = None) -> dict:
        """The picture of a sticker, from ~/.line-client/stickers/ when fetched before: a sticker message
        (chat_id + message_id) or an owned package's sticker (package_id + sticker_id)."""
        from ..common.stickers import STORE
        by_message = bool(chat_id or message_id)
        by_package = bool(package_id or sticker_id)
        if by_message == by_package or (by_message and not (chat_id and message_id)) \
                or (by_package and not (package_id and sticker_id)):
            raise ValueError("give chat_id + message_id, or package_id + sticker_id")
        with self._lock:
            if by_package:
                if not hasattr(self.b, "download_sticker"):
                    raise NotImplementedError(f"sticker images are not fetched on {self.platform} "
                                              "(only the Android login has the app's evidence)")
                p = self._owned_package(package_id)
                if p.get("resource_type") in self._TEXT_TYPES:
                    raise NotImplementedError("text stickers are drawn from templates by the app; "
                                              "there is no image to fetch")
                meta = self._sticker_meta(p, sticker_id)
            else:
                msg = self.find_message(chat_id, message_id)
                db = getattr(self.b, "db", None)
                if msg is None and db is not None and hasattr(db, "message_by_id"):
                    msg = db.message_by_id(chat_id, message_id)
                if msg is None:
                    raise LookupError("message not found in the latest messages; read it first with get_messages")
                if msg.get("contentType") != 7:
                    raise ValueError("message is not a sticker")
                meta = msg.get("contentMetadata") or {}
            pkg, sid = str(meta.get("STKPKGID", "")), str(meta.get("STKID", ""))
            info = {"package_id": pkg, "sticker_id": sid}
            desc = STORE.descriptions().get((pkg, sid))
            if desc:
                info["description"] = desc
            cached = STORE.image(pkg, sid)
            if cached:
                return {**info, "cached": True, "data": cached.read_bytes()}
            if not hasattr(self.b, "download_sticker"):
                raise NotImplementedError(f"sticker images are not fetched on {self.platform} "
                                          "(only the Android login has the app's evidence)")
            self.pacer.before_action()
            data, animated = self.b.download_sticker(meta)
            STORE.save_image(pkg, sid, data, ".png")
            return {**info, "cached": False, "animated": animated, "data": data}

    def get_media(self, chat_id: str, message_id: str, original: bool = False, save: bool = False) -> dict:
        """Open an image / video / audio / file message (decrypted). Images: thumbnail unless
        original=True; files / video / audio are saved to ~/Downloads/LINE/<chat>/ (save=True saves
        images too). Returns info plus "data" (bytes) and "inline_image" (whether data is an image
        worth showing); "error" when the server no longer has the file."""
        with self._lock:
            # pause first (thumbnail scrolls into view / click to open), then look the message up
            peek = self._index.get(chat_id, {}).get(message_id) or {}
            thumb = not original and peek.get("contentType") in (1, 2)
            (self.pacer.before_thumbnail if thumb else self.pacer.before_action)()
            msg = self.find_message(chat_id, message_id)
            if msg is None:
                raise LookupError("message not found in the latest messages; read it first with "
                                  "get_messages / search_messages" if self.b.history_supported else
                                  f"message not known: on {self.platform} chat history is not read from "
                                  "the server, so only messages sent in this session can be opened")
            ct = msg.get("contentType")
            kind = CONTENT_TYPES.get(ct, str(ct))
            if ct not in (1, 2, 3, 14):
                raise ValueError(f"message is not media (type {kind})")
            meta = msg.get("contentMetadata") or {}
            preview = (ct in (1, 2)) and not original

            info = {"message_id": message_id, "type": kind, "preview": preview,
                    "encrypted": bool(meta.get("ENC_KM")), "size": meta.get("FILE_SIZE")}
            name = meta.get("FILE_NAME")
            if not preview and ct != 1:  # saving a file: 3.7.2 checks object_info.obs first
                oi = self.b.media_object_info(msg)
                if oi.get("status") == "notexist":
                    return {**info, "error": "file no longer available on the server"}
                if oi.get("encodeStatus") == "ing":
                    return {**info, "error": "still being processed on the server; try later"}
                name = name or oi.get("name")
            try:
                res = self.b.download_media(msg, preview)
            except NotImplementedError as e:
                if preview and getattr(self.b, "full_download_supported", True):
                    raise NotImplementedError(f"{e} Use original=True to download the full file.") from None
                raise NotImplementedError(f"cannot download this {kind} on {self.platform}: {e}") from None
            data = res["data"]
            info["bytes"] = len(data)

            ext = Path(name).suffix.lower() if name else ""
            if not ext:
                ext = (_sniff_ext(data) or _EXT_BY_MIME.get((res.get("mime") or "").split(";")[0])
                       or _DEFAULT_EXT.get(ct, ""))
                if ct == 3 and ext == ".mp4":                # same container, but sound only
                    ext = ".m4a"
            filename = _safe(Path(name).stem if name else message_id) + ext
            if name:
                info["file_name"] = name

            if (ct != 1 and not preview) or save:
                chat_name = self.names([chat_id]).get(chat_id) or chat_id
                folder = MEDIA_DIR / _safe(chat_name)
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / filename
                if preview:
                    target = target.with_name(target.stem + "_preview" + target.suffix)
                target.write_bytes(data)
                info["saved_to"] = str(target)

            inline = ct == 1 or (ct == 2 and preview) or ext in IMAGE_EXTS
            if not inline and ext in TEXT_EXTS and len(data) <= 200_000:
                info["text"] = data.decode("utf-8", errors="replace")
            return {**info, "data": data, "inline_image": inline}

    # ── write ──

    def send_message(self, chat_id: str, text: str, reply_to_message_id: str | None = None) -> dict:
        """Send text. {@<mid>} / {@all} become @mentions in groups. Not idempotent."""
        with self._lock:
            if not text.strip():
                raise ValueError("text is empty")
            square = chat_kind(chat_id) == "square" and self.b.square_mentions_supported
            parts = parse_mentions(text, square=square)
            meta = None
            if square and any(m.group(1).lower() != "all" for m in _MENTION_TOKEN.finditer(text)):
                raise ValueError("in Square chats mention members by their squareMemberMid "
                                 "({@p…}, from line_get_group_members), not by a LINE mid")
            if any(not isinstance(x, str) for x in parts):
                tagged = [x for x in parts if isinstance(x, dict) and "mid" in x]
                if square:
                    self._square_mention_names(chat_id, parts, tagged)
                elif chat_kind(chat_id) not in ("group", "room"):
                    raise ValueError("mentions only work in groups" + (
                        f" (Square chats: not supported on {self.platform})"
                        if chat_kind(chat_id) == "square" else ""))
                else:
                    # 3.7.2 labels a mention with the contact's own displayName (not your nickname)
                    contacts = self.b.contacts([x["mid"] for x in tagged]) if tagged else {}
                    for x in tagged:
                        x["name"] = (contacts.get(x["mid"]) or {}).get("displayName") or "Unknown"
                text, meta = self.b.compose_mentions(parts)
            self.pacer.before_send(chat_id, text)
            res = self.b.send_text(chat_id, text, meta, reply_to_message_id) or {}
            if res.get("id"):
                sent = {"to": chat_id, "toType": to_type(chat_id), "contentType": 0, "text": text,
                        "contentMetadata": meta or {}, **res, "from": self.mid,
                        "createdTime": res.get("createdTime") or str(int(time.time() * 1000))}
                if reply_to_message_id:
                    sent["relatedMessageId"] = reply_to_message_id
                self._remember_sent(chat_id, sent)
            return {"sent": True, "message_id": res.get("id"), "time": iso_time(res.get("createdTime")),
                    "encrypted": bool((res.get("contentMetadata") or {}).get("e2eeVersion"))
                    or (not getattr(self.b, "send_reports_e2ee", False) and self.b.is_e2ee_chat(chat_id))}

    def _square_mention_names(self, chat_id: str, parts: list, tagged: list) -> None:
        """LINE for Mac labels a Square mention with the SquareMember's displayName (0x1009f5074,
        key "displayName" on line::SquareMemberExt) and puts its squareMemberMid in M. @All in a
        Square chat (0x100963638, AUDIT_MAC_SQUARE §14) needs configMap
        "function.square.chatroom.allmention.enabled" == "Y" (which we have) AND SquareUtil's
        checkAuthority(chat, 12) (0x100500680): my SquareMember role <= the Square's
        authority.sendAllMention (0x102e33838). SquareAuthority comes with the Square record,
        which none of our Square requests returns, so it is refused."""
        if any(isinstance(x, dict) and x.get("all") for x in parts):
            raise ValueError("@all in Square chats is not supported: LINE for Mac also requires "
                             "the Square's authority.sendAllMention to allow your member role "
                             "(SquareAuthority), which this client's Square requests do not return")
        names = {r["mid"]: r.get("display_name") or "" for r in self.b.square_members(chat_id)["members"]}
        for x in tagged:
            if x["mid"] not in names:
                raise LookupError(f"{x['mid']} is not a member of this Square chat "
                                  "(see line_get_group_members)")
            x["name"] = names[x["mid"]] or "Unknown"

    def send_media(self, chat_id: str, file_path: str, quality: str = "original", as_file: bool = False) -> dict:
        """Send a local image ("original" / "standard") or file (as_file, video, audio, others)."""
        with self._lock:
            if not self.b.media_send_supported:
                # fail before any pacing / request: the upload format is not verified for this app
                raise NotImplementedError(f"sending media is disabled on {self.platform}: its upload "
                                          "format has not been verified against the official app")
            path = Path(file_path).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"file not found: {path}")
            size = path.stat().st_size
            if size == 0:
                raise ValueError("file is empty")
            if size > MAX_SEND_BYTES:
                raise ValueError("file is larger than 1 GB")
            if quality not in ("original", "standard"):
                raise ValueError('quality must be "original" or "standard"')
            self.pacer.before_attach(chat_id)
            res = self.b.send_media(chat_id, path.read_bytes(), path.name, quality, as_file)
            if res.get("id"):
                # cache the decrypted view (server copy has ENC_KM/FILE_NAME inside the E2EE chunks)
                local = res.get("local_message") or {"from": self.mid, "to": chat_id, "toType": to_type(chat_id),
                                                     "contentType": res.get("content_type"),
                                                     "contentMetadata": res.get("contentMetadata") or {}}
                self._remember_sent(chat_id, {**local, "id": res["id"],
                                              "createdTime": res.get("createdTime") or str(int(time.time() * 1000))})
            return {"sent": True, "message_id": res.get("id"), "time": iso_time(res.get("createdTime")),
                    "sent_as": {1: "image", 2: "video", 3: "voice"}.get(res.get("content_type"), "file"), "name": res.get("name"),
                    "encrypted_media": res.get("flow") == 2, "notes": res.get("notes") or []}

    def send_images(self, chat_id: str, file_paths: list[str], quality: str = "original") -> dict:
        """Send several local images as one group (the app's multi-image send)."""
        with self._lock:
            if not self.b.media_send_supported:
                raise NotImplementedError(f"sending media is disabled on {self.platform}")
            if quality not in ("original", "standard"):
                raise ValueError('quality must be "original" or "standard"')
            datas, names = [], []
            for fp in file_paths:
                path = Path(fp).expanduser()
                if not path.is_file():
                    raise FileNotFoundError(f"file not found: {path}")
                if path.stat().st_size == 0:
                    raise ValueError(f"file is empty: {path}")
                if path.stat().st_size > MAX_SEND_BYTES:
                    raise ValueError(f"file is larger than 1 GB: {path}")
                datas.append(path.read_bytes())
                names.append(path.name)
            self.pacer.before_attach(chat_id)
            # LINE for Mac uses each file's name (upload params, copy suffix); Android does not
            kw = {"names": names} if self.platform == "mac" else {}
            results = self.b.send_image_group(chat_id, datas, quality, **kw)
            for res in results:
                if res.get("id"):
                    self._remember_sent(chat_id, {"from": self.mid, "to": chat_id, "toType": to_type(chat_id),
                                                  "contentType": 1, "contentMetadata": res.get("contentMetadata") or {},
                                                  "id": res["id"],
                                                  "createdTime": res.get("createdTime") or str(int(time.time() * 1000))})
            return {"sent": True, "message_ids": [r.get("id") for r in results],
                    "encrypted_media": bool(results) and results[0].get("flow") == 2,
                    "notes": (results[0].get("notes") if results else []) or []}

    def unsend_message(self, chat_id: str, message_id: str) -> dict:
        """Retract one of your own messages for everyone, within the server's time limit."""
        with self._lock:
            msg = self.find_message(chat_id, message_id)
            if msg is None:
                raise LookupError("message not found in the latest messages of this chat; "
                                  "read further back with get_messages first" if self.b.history_supported else
                                  f"message not known: on {self.platform} only messages sent in this "
                                  "session can be unsent (chat history is not read from the server)")
            if msg.get("from") != self.mid:
                raise ValueError("only your own messages can be unsent")
            limit = (self.b.unsend_time_limit_ms(chat_id) if getattr(self.b, "unsend_limit_per_chat", False)
                     else self.b.unsend_time_limit_ms())
            if int(time.time() * 1000) > int(msg.get("createdTime") or 0) + limit:
                raise ValueError(f"too late to unsend (limit {limit // 60000} min after sending)")
            self.pacer.before_unsend()
            self.b.unsend(message_id)
            msg["_unsent"] = True
            if chat_id in self._recent:  # update the local store like the extension (isUnsent)
                at, page = self._recent[chat_id]
                self._recent[chat_id] = (at, [m for m in page if m.get("id") != message_id])
            return {"unsent": True, "message_id": message_id}

    def react(self, chat_id: str, message_id: str, reaction: str | None = None) -> dict:
        """React to a message with one of the 6 predefined reactions (nice / love / fun / amazing /
        sad / omg), or cancel your reaction when reaction is empty / None. Android login only;
        Square chats (m… / t…) are refused. Real action from the user's account."""
        allowed = ("nice", "love", "fun", "amazing", "sad", "omg")
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"message reactions are only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if chat_kind(chat_id) == "square" or chat_id[:1] in ("m", "t"):
                raise ValueError("reactions are not supported on Square chats")
            r = (reaction or "").strip().lower() or None
            if r is not None and r not in allowed:
                raise ValueError(f"unsupported reaction {reaction!r}; use one of {', '.join(allowed)} "
                                 "or empty string to cancel (paid/custom emoji reactions are not supported)")
            msg = self.find_message(chat_id, message_id)
            if msg is None:
                raise LookupError("message not found in this chat's local history; "
                                  "read the chat with get_messages first")
            self.b.react(chat_id, message_id, r)
            if r is None:
                return {"cancelled": True, "chat_id": chat_id, "message_id": message_id}
            return {"reacted": True, "chat_id": chat_id, "message_id": message_id, "reaction": r}

    def forward_message(self, from_chat_id: str, message_id: str, to_chat_id: str) -> dict:
        """Forward a message (text, image, video, or file) to another chat. Android login only;
        Square chats (m… / t…) and stickers are refused. Real action from the user's account."""
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"forwarding messages is only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if (chat_kind(from_chat_id) == "square" or chat_kind(to_chat_id) == "square"
                    or from_chat_id[:1] in ("m", "t") or to_chat_id[:1] in ("m", "t")):
                raise ValueError("forwarding to or from Square chats is not supported")
            msg = self.find_message(from_chat_id, message_id)
            if msg is None:
                raise LookupError("source message not found in this chat's local history; "
                                  "read the chat with get_messages first")
            ct = int(msg.get("contentType") or 0)
            if ct == 7:
                raise ValueError("forwarding sticker messages is not supported on LINE for Android")
            if ct not in (0, 1, 2, 14):
                raise ValueError(f"forwarding content type {ct} is not supported (only text, image, video, file)")
            if ct == 0:
                self.pacer.before_send(to_chat_id, msg.get("text") or "[forward]")
            else:
                self.pacer.before_attach(to_chat_id)
            res = self.b.forward_message(from_chat_id, msg, to_chat_id) or {}
            if res.get("id"):
                local = res.get("local_message") or {"from": self.mid, "to": to_chat_id,
                                                     "toType": to_type(to_chat_id),
                                                     "contentType": res.get("content_type", ct),
                                                     "contentMetadata": res.get("contentMetadata") or {}}
                self._remember_sent(to_chat_id, {**local, "id": res["id"],
                                                 "createdTime": res.get("createdTime") or str(int(time.time() * 1000))})
            out = {"forwarded": True, "from_chat_id": from_chat_id, "source_message_id": message_id,
                   "to_chat_id": to_chat_id, "message_id": res.get("id"),
                   "time": iso_time(res.get("createdTime")),
                   "content_type": {0: "text", 1: "image", 2: "video", 14: "file"}.get(ct, str(ct))}
            if res.get("flow") in (1, 2):
                out["encrypted_media"] = res["flow"] == 2
            if res.get("name"):
                out["name"] = res["name"]
            if res.get("notes"):
                out["notes"] = res["notes"]
            return out

    def get_announcements(self, chat_id: str) -> dict:
        """Read pinned announcements of a group chat (C...). Read-only; Android login only.
        Square chats (m... / t...) and 1:1 chats are refused."""
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"reading group announcements is only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if chat_kind(chat_id) == "square" or chat_id[:1] in ("m", "t"):
                raise ValueError("announcements are not supported on Square chats")
            if not is_group(chat_id):
                raise ValueError("only group chats (C...) have announcements")
            rows = self.b.get_announcements(chat_id) or []
            names = self.names([r.get("creator_mid") for r in rows if r.get("creator_mid")])
            out = []
            for idx, r in enumerate(rows, 1):
                cmid = r.get("creator_mid") or ""
                item = {
                    "order": idx,
                    "seq": r.get("seq"),
                    "type": r.get("type"),
                    "text": r.get("text") or "",
                    "creator_mid": cmid,
                    "creator_name": names.get(cmid) or (self.b.profile.get("displayName") if cmid == self.mid else ""),
                    "created_time": iso_time(r.get("created_time")),
                }
                if r.get("link"):
                    item["link"] = r["link"]
                out.append(item)
            return {"chat_id": chat_id, "announcements": out}

    def get_notes(self, chat_id: str, limit: int = 10) -> dict:
        """Read note posts of a group chat (C...). Read-only; Android login only.
        Square chats (m... / t...) and 1:1 chats are refused."""
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"reading group notes is only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if chat_kind(chat_id) == "square" or chat_id[:1] in ("m", "t"):
                raise ValueError("group notes are not supported on Square chats")
            if not is_group(chat_id):
                raise ValueError("only group chats (C...) have group notes")
            res = self.b.get_notes(chat_id, limit=limit) or {}
            rows = res.get("posts") or []
            names = self.names([r.get("author_mid") for r in rows if r.get("author_mid")])
            posts = []
            for r in rows:
                amid = r.get("author_mid") or ""
                aname = (r.get("author_name") or names.get(amid)
                         or (self.b.profile.get("displayName") if amid == self.mid else ""))
                posts.append({
                    "post_id": r.get("post_id") or "",
                    "author_mid": amid,
                    "author_name": aname,
                    "text": r.get("text") or "",
                    "created_time": iso_time(r.get("created_time")),
                    "updated_time": iso_time(r.get("updated_time")),
                    "like_count": int(r.get("like_count") or 0),
                    "comment_count": int(r.get("comment_count") or 0),
                    "has_media": bool(r.get("has_media")),
                })
            return {"chat_id": chat_id, "posts": posts, "has_next": bool(res.get("has_next"))}

    def get_note_comments(self, chat_id: str, post_id: str, limit: int = 20) -> dict:
        """Read comments of a group note post (C...). Read-only; Android login only.
        Square chats (m... / t...) and 1:1 chats are refused."""
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"reading group note comments is only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if chat_kind(chat_id) == "square" or chat_id[:1] in ("m", "t"):
                raise ValueError("group notes are not supported on Square chats")
            if not is_group(chat_id):
                raise ValueError("only group chats (C...) have group notes")
            pid = str(post_id or "").strip()
            if not pid:
                raise ValueError("post_id is empty")
            res = self.b.get_note_comments(chat_id, pid, limit=limit) or {}
            rows = res.get("comments") or []
            mids = [r.get("author_mid") for r in rows if r.get("author_mid")]
            for r in rows:
                mids += [m.get("mid") for m in (r.get("mentions") or []) if m.get("mid")]
            names = self.names(mids)
            comments = []
            for r in rows:
                amid = r.get("author_mid") or ""
                aname = (r.get("author_name") or names.get(amid)
                         or (self.b.profile.get("displayName") if amid == self.mid else ""))
                item = {
                    "comment_id": r.get("comment_id") or "",
                    "author_mid": amid,
                    "author_name": aname,
                    "text": r.get("text") or "",
                    "created_time": iso_time(r.get("created_time")),
                    "like_count": int(r.get("like_count") or 0),
                }
                mentions = []
                for m in r.get("mentions") or []:
                    mmid = m.get("mid") or ""
                    mname = (m.get("display_text") or names.get(mmid)
                             or (self.b.profile.get("displayName") if mmid == self.mid else ""))
                    mentions.append({"mid": mmid, "name": mname, "start": m.get("start"), "end": m.get("end")})
                if mentions:
                    item["mentions"] = mentions
                comments.append(item)
            return {"chat_id": chat_id, "post_id": pid, "comments": comments,
                    "comment_count": int(res.get("comment_count") or len(comments)),
                    "has_next": bool(res.get("has_next"))}

    def comment_note(self, chat_id: str, post_id: str, text: str) -> dict:
        """Post a comment on a group note (C...). {@<mid>} in text becomes an @tag (group members
        only; @all is not supported in note comments). Android login only. Not idempotent."""
        with self._lock:
            if self.platform != "android":
                raise NotImplementedError(f"commenting on group notes is only supported on LINE for Android "
                                          f"(current login: {self.platform})")
            if chat_kind(chat_id) == "square" or chat_id[:1] in ("m", "t"):
                raise ValueError("group notes are not supported on Square chats")
            if not is_group(chat_id):
                raise ValueError("only group chats (C...) have group notes")
            pid = str(post_id or "").strip()
            if not pid:
                raise ValueError("post_id is empty")
            if not (text or "").strip():
                raise ValueError("text is empty")

            parts = parse_mentions(text)
            recall_infos: list[dict] = []
            if any(not isinstance(x, str) for x in parts):
                if any(isinstance(x, dict) and x.get("all") for x in parts):
                    raise ValueError("@all mentions are not supported in note comments; "
                                     "tag specific group members with {@mid}")
                tagged = [x for x in parts if isinstance(x, dict) and x.get("mid")]
                group = self.b.groups([chat_id]).get(chat_id)
                if not group:
                    raise LookupError(f"group {chat_id} is not in local storage; cannot verify tagged members")
                members = set(self._member_mids(group))
                if self.mid:
                    members.add(self.mid)
                bad = [x["mid"] for x in tagged if x["mid"] not in members]
                if bad:
                    raise ValueError(f"only group members can be tagged in note comments: {', '.join(bad)} "
                                     f"not in {chat_id}")
                contacts = self.b.contacts([x["mid"] for x in tagged])
                me_name = (self.b.profile or {}).get("displayName") or ""
                buf: list[str] = []
                pos_u16 = 0
                for p in parts:
                    if isinstance(p, str):
                        buf.append(p)
                        pos_u16 += len(p.encode("utf-16-le")) // 2
                    else:
                        mid = p["mid"]
                        if mid == self.mid:
                            name = me_name or "Unknown"
                        else:
                            c = contacts.get(mid) or {}
                            name = c.get("displayName") or c.get("displayNameOverridden") or "Unknown"
                        tag = "@" + name
                        tag_len = len(tag.encode("utf-16-le")) // 2
                        recall_infos.append({"start": pos_u16, "end": pos_u16 + tag_len, "mid": mid})
                        buf.append(tag + " ")
                        pos_u16 += tag_len + 1
                final_text = "".join(buf)
            else:
                final_text = text

            self.pacer.before_send(chat_id, final_text)
            res = self.b.comment_note(chat_id, pid, final_text, recall_infos=recall_infos or None) or {}
            out = {
                "commented": True,
                "chat_id": chat_id,
                "post_id": pid,
                "comment_id": res.get("comment_id") or "",
                "text": res.get("text") or final_text,
                "created_time": iso_time(res.get("created_time")),
            }
            if recall_infos:
                out["tagged_mids"] = [ri["mid"] for ri in recall_infos]
            return out
