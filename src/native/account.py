"""
NativeAccount — high-level, human-paced use of a NativeClient (what the Chrome MCP tools do,
for the native client): caches, random human-like delays, read-receipt rules, search, unread
overview, group members, read status, media saving.

Behaviour copied from the Chrome side (verified live there):
  * caches: chat list / read ranges 30 s (LINE_CACHE_BOXES_TTL), latest messages 60 s
    (LINE_CACHE_MESSAGES_TTL), contacts / groups 10 min (LINE_CACHE_CONTACTS_TTL)
  * read receipt: only up to the newest message newer than lastSeenMessageId that is not mine
    and not SKIP_BADGE_COUNT — nothing is sent otherwise
  * "read by": a member read message id if startMessageId < id <= endMessageId in their range;
    only current group members count, sender and me excluded
  * official accounts (contact type 8 / capableBuddy) hidden from the unread overview by default
  * pacing (src/pacing.py): think time before actions, read→reply gap, typing time, scrolling,
    attach and unsend pauses — all random, LINE_PACING=0 disables
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from ..pacing import Pacer
from .client import NativeClient

TTL_BOXES = float(os.environ.get("LINE_CACHE_BOXES_TTL", "30"))
TTL_MESSAGES = float(os.environ.get("LINE_CACHE_MESSAGES_TTL", "60"))
TTL_CONTACTS = float(os.environ.get("LINE_CACHE_CONTACTS_TTL", "600"))
PAGE = 50
CONTACT_BATCH = 100
DOWNLOAD_DIR = Path(os.environ.get("LINE_DOWNLOAD_DIR", str(Path.home() / "Downloads" / "LINE")))


def _is_official(contact: dict | None) -> bool:
    return bool(contact) and (contact.get("type") == 8 or bool(contact.get("capableBuddy")))


def _ts_key(m: dict) -> int:
    return int(m.get("deliveredTime") or m.get("createdTime") or 0)


def _kind(chat_id: str) -> str:
    return {"u": "user", "c": "group", "r": "room"}.get(chat_id[:1].lower(), "unknown")


class _TTL:
    def __init__(self):
        self.d: dict = {}

    def get(self, key, ttl):
        hit = self.d.get(key)
        return hit[1] if hit and time.monotonic() - hit[0] <= ttl else None

    def put(self, key, value):
        self.d[key] = (time.monotonic(), value)
        return value

    def drop(self, key=None):
        if key is None:
            self.d.clear()
        else:
            self.d.pop(key, None)


class NativeAccount:
    def __init__(self, client: NativeClient, pacer: Pacer | None = None):
        self.c = client
        self.pacer = pacer or Pacer()
        self._lock = threading.RLock()
        self._boxes = _TTL()
        self._recent = _TTL()
        self._ranges = _TTL()
        self._contacts: dict[str, tuple[float, dict]] = {}
        self._groups: dict[str, tuple[float, dict]] = {}
        self._contact_ids = _TTL()
        self._chat_mids = _TTL()
        self._index: dict[str, dict[str, dict]] = {}          # chat -> message id -> message

    @classmethod
    def from_saved(cls, pacer: Pacer | None = None) -> "NativeAccount":
        """Open the account saved by the native QR login (~/.line-client/native_tokens.json);
        refreshed tokens are written back."""
        from ..auth import token_store
        from . import config
        rec = token_store.load(config.TOKENS_FILE)
        if not rec.get("auth_token"):
            raise RuntimeError("not logged in: run scripts/native_qr_login.py")
        client = NativeClient(rec["auth_token"], rec.get("mid"), refresh_token=rec.get("refresh_token"),
                              token_v3=rec.get("token_v3"),
                              on_token_refresh=lambda v3: token_store.save_token_v3(v3, path=config.TOKENS_FILE))
        return cls(client, pacer)

    # ── cached lookups ──

    def contacts(self, mids: list[str]) -> dict[str, dict]:
        now = time.monotonic()
        need = [m for m in dict.fromkeys(mids) if m and not (m in self._contacts and now - self._contacts[m][0] <= TTL_CONTACTS)]
        for i in range(0, len(need), CONTACT_BATCH):
            for m, ct in self.c.get_contacts(need[i:i + CONTACT_BATCH]).items():
                self._contacts[m] = (now, ct)
            for m in need[i:i + CONTACT_BATCH]:
                self._contacts.setdefault(m, (now, {}))
        return {m: self._contacts[m][1] for m in mids if m in self._contacts}

    def groups(self, chat_mids: list[str]) -> dict[str, dict]:
        now = time.monotonic()
        need = [m for m in dict.fromkeys(chat_mids) if m and not (m in self._groups and now - self._groups[m][0] <= TTL_CONTACTS)]
        for i in range(0, len(need), CONTACT_BATCH):
            for chat in self.c.get_chats(need[i:i + CONTACT_BATCH], with_members=True, with_invitees=True):
                self._groups[chat.get("chatMid")] = (now, chat)
        return {m: self._groups[m][1] for m in chat_mids if m in self._groups}

    def names(self, mids: list[str]) -> dict[str, str]:
        mids = [m for m in dict.fromkeys(mids) if m]
        users = [m for m in mids if m[:1] in "uU" and m != self.c.mid]
        groups = [m for m in mids if m[:1] in "cCrR"]
        out = {m: (ct.get("displayNameOverridden") or ct.get("displayName") or "")
               for m, ct in self.contacts(users).items()} if users else {}
        if groups:
            out.update({m: g.get("chatName") or "" for m, g in self.groups(groups).items()})
        if self.c.mid in mids:
            out[self.c.mid] = "me"
        return out

    def message_boxes(self, force: bool = False) -> list[dict]:
        boxes = None if force else self._boxes.get("all", TTL_BOXES)
        if boxes is None:
            boxes = self._boxes.put("all", self.c.get_message_boxes(count=PAGE))
        return boxes

    def recent(self, chat_id: str, force: bool = False) -> list[dict]:
        msgs = None if force else self._recent.get(chat_id, TTL_MESSAGES)
        if msgs is None:
            msgs = self._recent.put(chat_id, sorted(self.c.get_recent_messages(chat_id, PAGE), key=_ts_key, reverse=True))
            self._index.setdefault(chat_id, {}).update({m["id"]: m for m in msgs if m.get("id")})
        return msgs

    def read_ranges(self, chat_id: str, force: bool = False) -> dict:
        r = None if force else self._ranges.get(chat_id, TTL_BOXES)
        if r is None:
            ranges = {}
            for item in self.c.get_message_read_range([chat_id]) or []:
                if (item or {}).get("chatId", chat_id) == chat_id:
                    ranges = item.get("ranges") or {}
            r = self._ranges.put(chat_id, ranges)
        return r

    # ── search ──

    def search_contacts(self, query: str, limit: int = 20) -> list[dict]:
        self.pacer.before_action()
        ids = self._contact_ids.get("all", TTL_CONTACTS)
        if ids is None:
            ids = self._contact_ids.put("all", self.c.get_all_contact_ids())
        q = query.strip().lower()
        out = []
        for m, ct in self.contacts(ids).items():
            names = [ct.get("displayNameOverridden"), ct.get("displayName")]
            if any(q in (n or "").lower() for n in names):
                out.append({"mid": m, "name": ct.get("displayNameOverridden") or ct.get("displayName"),
                            "display_name": ct.get("displayName"), "official": _is_official(ct)})
        return out[:limit]

    def search_groups(self, query: str, limit: int = 20) -> list[dict]:
        self.pacer.before_action()
        mids = self._chat_mids.get("all", TTL_CONTACTS)
        if mids is None:
            res = self.c.get_all_chat_mids() or {}
            mids = self._chat_mids.put("all", list(res.get("memberChatMids") or []))
        q = query.strip().lower()
        out = []
        for m, g in self.groups(mids).items():
            if q in (g.get("chatName") or "").lower():
                members = ((g.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {}
                out.append({"chat_id": m, "name": g.get("chatName"), "member_count": len(members)})
        return out[:limit]

    def search_messages(self, chat_id: str, query: str, max_pages: int = 4, limit: int = 20) -> dict:
        """No server-side search: scroll back like a person (50 per page, pause between pages)."""
        self.pacer.before_action()
        q = query.strip().lower()
        batch, scanned, hits, oldest = list(self.recent(chat_id)), 0, [], None
        for page in range(max(1, min(max_pages, 10))):
            if page:
                if not oldest:
                    break
                self.pacer.before_scroll()
                batch = [m for m in self.c.get_previous_messages(chat_id, _ts_key(oldest), int(oldest["id"]), PAGE)
                         if m.get("id") != oldest["id"]]
                self._index.setdefault(chat_id, {}).update({m["id"]: m for m in batch if m.get("id")})
            if not batch:
                break
            hits += [m for m in batch if q in (m.get("text") or "").lower()]
            scanned += len(batch)
            oldest = min(batch, key=_ts_key)
            if len(hits) >= limit:
                break
        hits.sort(key=_ts_key, reverse=True)
        return {"chat_id": chat_id, "scanned": scanned, "matches": hits[:limit]}

    # ── reading ──

    def _box(self, chat_id: str) -> dict | None:
        return next((b for b in self.message_boxes() if b.get("id") == chat_id), None)

    def mark_read(self, chat_id: str, newest_first: list[dict]) -> str | None:
        box = self._box(chat_id) or {}
        last_seen = int(box.get("lastSeenMessageId") or 0)
        target = next((m for m in newest_first
                       if int(m.get("id") or 0) > last_seen and m.get("from") != self.c.mid
                       and (m.get("contentMetadata") or {}).get("SKIP_BADGE_COUNT") != "true"), None)
        if not target:
            return None
        self.c.send_chat_checked(chat_id, target["id"])
        box["unreadCount"] = 0
        box["lastSeenMessageId"] = int(target["id"])
        self.pacer.mark_read(chat_id)
        return target["id"]

    def get_messages(self, chat_id: str, count: int = 20, mark_as_read: bool = True, refresh: bool = False) -> dict:
        with self._lock:
            self.pacer.before_action()
            msgs = self.recent(chat_id, force=refresh)[:max(1, min(count, PAGE))]
            read_up_to = self.mark_read(chat_id, msgs) if mark_as_read else None
            return {"chat_id": chat_id, "messages": msgs, "marked_read_up_to": read_up_to}

    def unread(self, limit: int = 20, messages_per_chat: int = 5, exclude_official: bool = True) -> dict:
        """Unread overview; never marks anything read."""
        with self._lock:
            self.pacer.before_action()
            boxes = [b for b in self.message_boxes() if int(b.get("unreadCount") or 0) > 0]
            users = [b["id"] for b in boxes if b["id"][:1] in "uU"]
            official = {m for m, ct in self.contacts(users).items() if _is_official(ct)} if users else set()
            shown = [b for b in boxes if not (exclude_official and b["id"] in official)][:limit]
            names = self.names([b["id"] for b in shown])
            return {"chats": [{"chat_id": b["id"], "kind": _kind(b["id"]), "name": names.get(b["id"], ""),
                               "unread": int(b.get("unreadCount") or 0), "official": b["id"] in official,
                               "last_messages": (b.get("lastMessages") or [])[:messages_per_chat]} for b in shown],
                    "hidden_official": len([b for b in boxes if b["id"] in official]) if exclude_official else 0}

    def group_members(self, chat_id: str) -> dict:
        with self._lock:
            self.pacer.before_action()
            g = self.groups([chat_id]).get(chat_id) or {}
            extra = (g.get("extra") or {}).get("groupExtra") or {}
            members, invitees = list(extra.get("memberMids") or {}), list(extra.get("inviteeMids") or {})
            names = self.names(members + invitees)
            row = lambda m, inv=False: {"mid": m, "name": names.get(m, ""), "is_me": m == self.c.mid,  # noqa: E731
                                        "invited": inv}
            return {"chat_id": chat_id, "name": g.get("chatName"), "member_count": len(members),
                    "members": [row(m) for m in members] + [row(m, True) for m in invitees]}

    def read_status(self, chat_id: str, message_ids: list[str] | None = None, count: int = 5,
                    mine_only: bool = True, refresh: bool = False) -> dict:
        """Who read / did not read messages (getMessageReadRange); never marks read."""
        with self._lock:
            self.pacer.before_action()
            recent = self.recent(chat_id, force=refresh)
            if message_ids:
                idx = self._index.get(chat_id, {})
                msgs = [idx[i] for i in message_ids if i in idx]
            else:
                msgs = [m for m in recent if not mine_only or m.get("from") == self.c.mid][:max(1, min(count, 20))]
            ranges = self.read_ranges(chat_id, force=refresh)
            if chat_id[:1] in "cC":
                g = self.groups([chat_id]).get(chat_id) or {}
                members = [m for m in (((g.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {})
                           if m != self.c.mid]
            elif chat_id[:1] in "uU":
                members = [chat_id]
            else:
                members = [m for m in ranges if m != self.c.mid]
            names = self.names(members + list(ranges))
            out = []
            for m in sorted(msgs, key=_ts_key):
                sender, mid = m.get("from"), int(m["id"])
                readers = [r for r, rs in ranges.items()
                           if r not in (self.c.mid, sender) and (r in members or not members)
                           and any(int(x.get("startMessageId") or 0) < mid <= int(x.get("endMessageId") or 0) for x in rs or [])]
                out.append({"id": m["id"], "text": m.get("text"), "from": sender,
                            "read_count": len(readers), "read_by": [names.get(r) or r for r in readers],
                            "not_read_by": [names.get(x) or x for x in members if x not in readers and x not in (self.c.mid, sender)]})
            return {"chat_id": chat_id, "member_count": len(members) + 1, "messages": out}

    # ── writing ──

    def send_message(self, chat_id: str, text: str, reply_to: str | None = None,
                     mentions: list[dict] | None = None) -> dict:
        """Send text; `{@<mid>}` / `{@all}` placeholders in text become mentions when `mentions`
        is not given (names looked up)."""
        with self._lock:
            self.pacer.before_action()
            parts: list = []
            for piece in re.split(r"(\{@[^}]+\})", text):
                tag = re.fullmatch(r"\{@([^}]+)\}", piece)
                if not tag:
                    if piece:
                        parts.append(piece)
                    continue
                who = tag.group(1)
                parts.append({"all": True} if who.lower() == "all" else
                             {"mid": who, "name": self.names([who]).get(who) or "Unknown"})
            body, meta = self.c.compose_mentions(parts) if any(isinstance(p, dict) for p in parts) else (text, {})
            self.pacer.before_send(chat_id, body)
            sent = self.c.send_message(chat_id, body, metadata=meta, reply_to=reply_to)
            self._recent.drop(chat_id)
            self._boxes.drop()
            return sent

    def unsend(self, message_id: str, chat_id: str | None = None) -> None:
        with self._lock:
            self.pacer.before_unsend()
            self.c.unsend_message(message_id)
            if chat_id:
                self._recent.drop(chat_id)

    def send_media(self, chat_id: str, file_path: str, quality: str = "original", as_file: bool = False) -> dict:
        with self._lock:
            self.pacer.before_action()
            data = Path(file_path).expanduser().read_bytes()
            self.pacer.before_attach(chat_id)
            res = self.c.send_media(chat_id, data, Path(file_path).name, quality, as_file)
            self._recent.drop(chat_id)
            return res

    def save_media(self, chat_id: str, message_id: str, preview: bool = False) -> Path:
        """Download (decrypt) a media message to ~/Downloads/LINE/<chat name>/."""
        with self._lock:
            self.pacer.before_thumbnail() if preview else self.pacer.before_action()
            msg = self._index.get(chat_id, {}).get(message_id) or next(
                (m for m in self.recent(chat_id) if m.get("id") == message_id), None)
            if not msg:
                raise KeyError(f"message {message_id} not in the latest {PAGE} of {chat_id}")
            got = self.c.download_media(msg, preview)
            folder = DOWNLOAD_DIR / re.sub(r"[/\\:]", "_", self.names([chat_id]).get(chat_id) or chat_id)
            folder.mkdir(parents=True, exist_ok=True)
            meta = msg.get("contentMetadata") or {}
            name = meta.get("FILE_NAME") or f"{message_id}{'_preview' if preview else ''}.jpg"
            path = folder / re.sub(r"[/\\:]", "_", name)
            path.write_bytes(got["data"])
            return path

    def logout(self) -> dict:
        """Server logout + delete local native token / certificate / E2EE keys."""
        from . import config
        server = None
        try:
            server = self.c.logout()
        except Exception as e:
            server = f"failed: {e}"
        removed = []
        for f in (config.TOKENS_FILE, config.E2EE_KEYS_FILE):
            if f.exists():
                if f == config.E2EE_KEYS_FILE:
                    try:
                        data = json.loads(f.read_text())
                        data.pop(self.c.mid, None)
                        f.write_text(json.dumps(data, indent=2))
                    except ValueError:
                        f.unlink()
                else:
                    f.unlink()
                removed.append(str(f))
        return {"server": server, "removed": removed}
