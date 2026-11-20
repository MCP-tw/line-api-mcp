"""
LINE MCP server (stdio) on top of LineChromeClient.

Run:
    .venv/bin/python -m src.mcp_server

Login: call the line_login tool — it opens a local page with the QR code (and PIN);
the token and the E2EE keys are stored in ~/.line-client/. scripts/qr_login_standalone.py
works too.

Request pattern follows the LINE Chrome extension 3.7.2:
  - getProfile + getConfigurations once at start-up;
  - contact / group / chat lists are fetched once and kept in memory (the
    extension keeps them in its store); pass refresh=true to re-fetch;
  - batched reads use the server's limit.sync.* page sizes and at most 3
    concurrent requests, no extra sleeps;
  - messages are fetched 50 at most per request (limit.sync.messages).
All tool calls are serialised through one client, like a single extension tab.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.utilities.types import Image
from mcp.types import ToolAnnotations

from .chrome_client import LineChromeClient, APIError
from .hmac import HmacSigner
from .auth.login_web import LoginSession
from .pacing import Pacer

TOKENS_FILE = Path.home() / ".line-client" / "tokens.json"

CONTENT_TYPES = {
    0: "text", 1: "image", 2: "video", 3: "audio", 4: "html", 5: "pdf", 6: "call", 7: "sticker",
    8: "presence", 9: "gift", 10: "groupboard", 11: "applink", 12: "link", 13: "contact", 14: "file",
    15: "location", 16: "post", 17: "rich", 18: "chat_event", 19: "music", 20: "payment",
    21: "ext_image", 22: "flex",
}

mcp = MCPServer(
    name="line",
    instructions=(
        "Access the user's personal LINE account (via the LINE Chrome extension gateway). "
        "If a tool says the user is not logged in or the token expired, call line_login, give the "
        "user the returned URL, then poll line_login_status every few seconds; relay the PIN to the "
        "user immediately if one appears (it is only valid for about a minute). "
        "Use line_search_contacts / line_search_groups / line_list_recent_chats to find a chat id "
        "(U... = 1:1, C... = group), line_get_messages to read it, line_send_message to send. "
        "Sending is a real message from the user's account: confirm the recipient and text with "
        "the user before calling line_send_message. line_unsend_message retracts one of the user's own "
        "messages for everyone (within the server's time limit, 24h by default): confirm first. "
        "line_logout signs this device out and deletes the local token and keys: confirm first. "
        "line_send_media sends a local file from the user's account: confirm recipient and file first."
    ),
)

_lock = threading.RLock()
_pacer = Pacer()  # random human-like delays between actions (LINE_PACING=0 disables)
_signer: HmacSigner | None = None
_login: LoginSession | None = None
_client: LineChromeClient | None = None
_all_contact_ids: list[str] | None = None
_all_chat_mids: list[str] | None = None
_boxes: list[dict] | None = None
_boxes_at = 0.0
_recent: dict[str, tuple[float, list[dict]]] = {}   # chat id -> (fetched at, newest-first page)
_read_ranges: dict[str, tuple[float, dict]] = {}    # chat id -> (fetched at, {mid: [range, ...]})

# The extension loads chat lists / a chat's messages once and then keeps them fresh through its
# SSE operation stream, so re-opening a chat costs no request. We have no SSE, so cached data is
# reused for a short time instead (refresh=true on the tools forces a reload).
CACHE_TTL_BOXES = float(os.environ.get("LINE_CACHE_BOXES_TTL", "30"))
CACHE_TTL_MESSAGES = float(os.environ.get("LINE_CACHE_MESSAGES_TTL", "60"))
_msg_index: dict[str, dict[str, dict]] = {}   # chat id -> message id -> message (for paging)


# ── helpers ──

class NotLoggedIn(RuntimeError):
    pass


def signer() -> HmacSigner:
    """One Node signer/LTSM process shared by the client and the login flow."""
    global _signer
    if _signer is None:
        _signer = HmacSigner(mode="server")
    return _signer


def _reset_session() -> None:
    """Forget the client and every cached list (after re-login or token expiry)."""
    global _client, _all_contact_ids, _all_chat_mids, _boxes, _boxes_at
    _client = None
    _all_contact_ids = _all_chat_mids = _boxes = None
    _boxes_at = 0.0
    _recent.clear()
    _read_ranges.clear()
    _msg_index.clear()


def _get_boxes(force: bool = False) -> list[dict]:
    """Chat list (getMessageBoxes), reused for CACHE_TTL_BOXES seconds."""
    global _boxes, _boxes_at
    if force or _boxes is None or time.monotonic() - _boxes_at > CACHE_TTL_BOXES:
        c = client()
        _boxes = c.get_message_boxes(count=c._config_limit("function.limit.sync.messageboxes", 100))
        _boxes_at = time.monotonic()
    return _boxes


def _get_recent(chat_id: str, force: bool = False) -> list[dict]:
    """Latest page (50, like the extension) of a chat, newest first, reused for CACHE_TTL_MESSAGES s."""
    hit = _recent.get(chat_id)
    if not force and hit and time.monotonic() - hit[0] <= CACHE_TTL_MESSAGES:
        return hit[1]
    msgs = sorted(client().get_recent_messages(chat_id) or [],
                  key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0), reverse=True)
    _recent[chat_id] = (time.monotonic(), msgs)
    seen = _msg_index.setdefault(chat_id, {})
    for m in msgs:
        seen[m["id"]] = m
    return msgs


def _get_read_ranges(chat_id: str, force: bool = False) -> dict:
    """getMessageReadRange for one chat (3.7.2 fetches it when the chat is shown, then keeps it
    live via SSE); reused for CACHE_TTL_BOXES seconds. Returns {member mid: [ranges]}."""
    hit = _read_ranges.get(chat_id)
    if not force and hit and time.monotonic() - hit[0] <= CACHE_TTL_BOXES:
        return hit[1]
    res = client().get_message_read_range([chat_id])
    items = res if isinstance(res, list) else (res or {}).get("messageReadRanges") or [res or {}]
    ranges = {}
    for item in items:
        if isinstance(item, dict) and item.get("chatId", chat_id) == chat_id:
            ranges = item.get("ranges") or {}
    _read_ranges[chat_id] = (time.monotonic(), ranges)
    return ranges


def _readers(message_id: str, ranges: dict) -> list[str]:
    """3.7.2 read count rule: a member read the message if startMessageId < id <= endMessageId."""
    mid = int(message_id)
    out = []
    for member, rs in ranges.items():
        if any(int(r.get("startMessageId") or 0) < mid <= int(r.get("endMessageId") or 0) for r in rs or []):
            out.append(member)
    return out


def _find_message(chat_id: str, message_id: str) -> dict | None:
    msg = _msg_index.get(chat_id, {}).get(message_id)
    if msg is None:
        _get_recent(chat_id)
        msg = _msg_index.get(chat_id, {}).get(message_id)
    return msg


def _box_for(chat_id: str) -> dict | None:
    for b in _get_boxes():
        if b.get("id") == chat_id:
            return b
    res = client().get_message_boxes_by_ids([chat_id]) or {}
    return (res.get("messageBoxesByIds") or {}).get(chat_id)


def _send_read_receipt(chat_id: str, newest_first: list[dict]) -> str | None:
    """3.7.2: mark read only up to the newest message that is newer than lastSeenMessageId,
    not sent by me and not SKIP_BADGE_COUNT; nothing is sent if there is no such message."""
    c = client()
    box = _box_for(chat_id) or {}
    last_seen = int(box.get("lastSeenMessageId") or 0)
    target = next((m for m in newest_first
                   if int(m.get("id") or 0) > last_seen and m.get("from") != c.mid
                   and (m.get("contentMetadata") or {}).get("SKIP_BADGE_COUNT") != "true"), None)
    if not target:
        return None
    c.send_chat_checked(chat_id, target["id"])
    box["unreadCount"] = "0"
    box["lastSeenMessageId"] = target["id"]
    return target["id"]


def client() -> LineChromeClient:
    global _client
    if _client is None:
        if _login and _login.active:
            raise NotLoggedIn("Login in progress: check line_login_status")
        if not TOKENS_FILE.exists():
            raise NotLoggedIn("Not logged in: call line_login")
        from .auth.token_store import load, save_token_v3, save_cookies, is_legacy
        rec = load(TOKENS_FILE)
        if is_legacy(rec):
            # Logged in by an older version: no gateway cookies / full token record were kept,
            # so requests would not look like the extension's. Log that session out and ask
            # for a fresh login (which stores everything).
            info = _logout()
            raise NotLoggedIn("This LINE session was created by an older version of this tool and "
                              f"has been logged out ({'server + local' if info.get('logged_out_on_server') else 'local'}"
                              "). Please log in again: call line_login")
        c = LineChromeClient(auth_token=rec["auth_token"], signer=signer(),
                             refresh_token=rec.get("refresh_token"), token_v3=rec.get("token_v3"),
                             on_token_refresh=lambda v3: save_token_v3(v3, path=TOKENS_FILE),
                             cookies=rec.get("cookies"),
                             on_cookies_update=lambda ck: save_cookies(ck, path=TOKENS_FILE))
        if not c.mid:
            raise NotLoggedIn("LINE session expired and could not be refreshed: call line_login")
        _client = c
    return _client


def _contact_name(c: dict | None) -> str:
    if not c:
        return ""
    return c.get("displayNameOverridden") or c.get("displayName") or ""


def _ts(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return ""


def _chat_kind(chat_id: str) -> str:
    return {"U": "user", "C": "group", "R": "room"}.get(chat_id[:1].upper(), "unknown")


def _names_for(mids: list[str]) -> dict[str, str]:
    c = client()
    mids = [m for m in dict.fromkeys(mids) if m]
    users = [m for m in mids if m.startswith("U") and m != c.mid]
    groups = [m for m in mids if m.startswith("C")]
    out: dict[str, str] = {}
    if users:
        for m, contact in zip(users, c.get_contacts(users)):
            out[m] = _contact_name(contact)
    if groups:
        for m, chat in zip(groups, c.get_groups(groups)):
            out[m] = (chat or {}).get("chatName") or ""
    if c.mid in mids:
        out[c.mid] = (c.profile or {}).get("displayName") or "me"
    return out


def _format_message(m: dict, names: dict[str, str], me: str) -> dict:
    ct = m.get("contentType", 0)
    out = {
        "id": m.get("id"),
        "time": _ts(m.get("deliveredTime") or m.get("createdTime")),
        "from": m.get("from"),
        "from_name": names.get(m.get("from"), ""),
        "is_me": m.get("from") == me,
        "type": CONTENT_TYPES.get(ct, str(ct)),
        "encrypted": bool((m.get("contentMetadata") or {}).get("e2eeVersion")),
    }
    if m.get("_e2eeError"):
        out["error"] = f"decrypt failed: {m['_e2eeError']}"
    if ct == 0 and m.get("text") is not None:
        out["text"] = m["text"]
    elif ct == 7:
        meta = m.get("contentMetadata") or {}
        out["text"] = f"[sticker {meta.get('STKPKGID', '')}/{meta.get('STKID', '')}]"
    elif ct == 14:
        out["text"] = f"[file {(m.get('contentMetadata') or {}).get('FILE_NAME', '')}]"
    elif ct == 15 and m.get("location"):
        loc = m["location"]
        out["text"] = f"[location {loc.get('title') or loc.get('address') or ''}]"
    elif m.get("text"):
        out["text"] = m["text"]
    if ct in (1, 2, 3, 14):
        out["media"] = True  # open with line_get_media(chat_id, id)
    if m.get("relatedMessageId"):
        out["reply_to"] = m["relatedMessageId"]
    mentionees = _mentionees(m)
    if mentionees:
        out["mentions"] = [("@all" if "A" in x else names.get(x.get("M"), x.get("M"))) for x in mentionees]
        out["mentions_me"] = any(("A" in x) or x.get("M") == me for x in mentionees)
    return out


def _mentionees(m: dict) -> list[dict]:
    raw = (m.get("contentMetadata") or {}).get("MENTION")
    try:
        return (json.loads(raw) if isinstance(raw, str) else raw or {}).get("MENTIONEES") or []
    except ValueError:
        return []


def _is_official(contact: dict | None) -> bool:
    """3.7.2 treats contact.type == PROMOTION_BOT (8) as an official account; capableBuddy agrees."""
    return bool(contact) and (contact.get("type") == 8 or bool(contact.get("capableBuddy")))


def _official_set(chat_ids: list[str]) -> set[str]:
    users = [m for m in chat_ids if m.startswith("U")]
    return {m for m, ct in zip(users, client().get_contacts(users) if users else []) if _is_official(ct)}


def _box_time(box: dict) -> int:
    times = [int(m.get("deliveredTime") or m.get("createdTime") or 0) for m in box.get("lastMessages") or []]
    return max(times, default=0)


def _err(e: Exception) -> dict:
    if isinstance(e, NotLoggedIn):
        return {"error": str(e), "login_required": True}
    if isinstance(e, APIError):
        detail = e.data.get("reason") if isinstance(e.data, dict) else None
        code = e.data.get("code") if isinstance(e.data, dict) else e.code
        # REQUEST_NEED_LOGIN, AUTH_INVALID_REQUEST (refresh token dead), NOT_AUTHORIZED_DEVICE,
        # MUST_REFRESH_V3_TOKEN that could not be refreshed
        need_login = e.code in (10004, 10201) or code in (1, 8, 119)
        if need_login:
            _reset_session()
            return {"error": f"LINE session expired ({code}: {detail or e.api_message}): call line_login",
                    "login_required": True}
        return {"error": f"LINE API error {code}: {detail or e.api_message}"}
    return {"error": str(e)}


# ── tools ──

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
READ_LOCAL = ToolAnnotations(read_only_hint=True, open_world_hint=False)

@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=True, open_world_hint=True))
def line_login(mode: str = "web", theme: str = "dark", open_browser: bool = True) -> dict:
    """Start LINE QR login.

    mode "web" (default) opens a local web page with the QR code / PIN and returns its URL;
    mode "terminal" returns the QR as text (`qr_text`) to show the user verbatim inside a code
    block (theme "dark" or "light" = the terminal background); "both" does both.
    The user scans it with the LINE app on their phone; if a PIN appears they type it on the
    phone. Poll line_login_status (include_qr=true in terminal mode: the QR is replaced when it
    expires) until state is "done" or "failed". Calling this during a login returns that login.
    """
    global _login
    with _lock:
        try:
            if mode not in ("web", "terminal", "both"):
                return {"error": 'mode must be "web", "terminal" or "both"'}
            if _login and _login.active:
                out = {**_login.status(), "note": "login already in progress"}
                if mode != "web":
                    out["qr_text"] = _login.qr_text(theme)
                return out

            def on_success(_res):
                with _lock:
                    _reset_session()

            _login = LoginSession(signer(), on_success=on_success)
            url = _login.start(open_browser=open_browser and mode != "terminal")
            out = {"url": url, "state": _login.state}
            if mode == "web":
                out["instructions"] = ("Open the URL, scan the QR code with the LINE app on your phone, "
                                       "and enter the PIN on the phone if one is shown.")
                return out
            for _ in range(100):  # wait (max ~10 s) for the first QR so it can be returned now
                if _login.state != "starting" or not _login.active:
                    break
                time.sleep(0.1)
            out.update(_login.status())
            out["qr_text"] = _login.qr_text(theme)
            out["instructions"] = ("Show qr_text to the user exactly as is, inside a code block. They scan it "
                                   "with the LINE app; then poll line_login_status(include_qr=true).")
            return out
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=True, open_world_hint=True))
def line_logout(forget_certificate: bool = False) -> dict:
    """Log this device out of LINE (like the extension's logout) and delete the local token
    and E2EE keys. The login certificate is kept by default — as the extension does — so the
    next line_login can skip the PIN; forget_certificate=true deletes it too.
    Confirm with the user first: afterwards line_login (QR scan) is needed again."""
    with _lock:
        _pacer.before_action()
        return _logout(forget_certificate)


def _logout(forget_certificate: bool = False) -> dict:
    """logoutV2 (errors ignored like the extension), then always clean up locally."""
    from .e2ee.manager import remove_stored_keys
    if True:
        result = {"logged_out_on_server": False}
        mid = None
        try:
            if TOKENS_FILE.exists():
                rec = json.loads(TOKENS_FILE.read_text())
                mid = rec.get("mid")
                c = _client or LineChromeClient(auth_token=rec.get("auth_token"), signer=signer(), e2ee=False,
                                                cookies=rec.get("cookies"))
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
            cert = TOKENS_FILE.parent / "sqr_cert"
            if forget_certificate and cert.exists():
                cert.unlink()
                removed.append("login_certificate")
            try:
                signer().ltsm("reset")
            except Exception:
                pass
            _reset_session()
            result["removed"] = removed
            result["certificate_kept"] = cert.exists()
        return result


@mcp.tool(annotations=READ_LOCAL)
def line_login_status(include_qr: bool = False, theme: str = "dark") -> dict:
    """Progress of line_login: state starting | waiting_scan (qr_attempt) | waiting_pin (with pin) |
    logging_in | done (with mid, e2ee_keys) | failed. Relay a PIN to the user right away.
    include_qr=true adds the current QR as text (terminal mode) — show it again whenever
    qr_attempt changes, because the previous one has expired."""
    if not _login:
        return {"state": "idle", "logged_in": TOKENS_FILE.exists(),
                "message": "No login started. Call line_login to log in."}
    out = _login.status()
    if include_qr and out["state"] == "waiting_scan":
        out["qr_text"] = _login.qr_text(theme)
    return out

@mcp.tool(annotations=READ)
def line_whoami() -> dict:
    """The logged-in LINE account (mid, display name, region) and whether E2EE keys are loaded."""
    with _lock:
        try:
            c = client()
            p = c.profile or {}
            return {"mid": c.mid, "display_name": p.get("displayName"), "region": p.get("regionCode"),
                    "status_message": p.get("statusMessage"), "e2ee_enabled": bool(c.e2ee)}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_search_contacts(query: str = "", limit: int = 20, refresh: bool = False) -> dict:
    """Search friends by display name or the nickname you set (case-insensitive substring).

    Empty query lists friends. Returns mid (use as chat id), name, nickname, status message.
    The friend list is fetched once per session; refresh=true re-fetches it.
    """
    global _all_contact_ids
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            if _all_contact_ids is None or refresh:
                _all_contact_ids = c.get_all_contact_ids()
            contacts = c.get_contacts(_all_contact_ids, forcibly=refresh)
            q = query.strip().lower()
            hits = []
            for contact in contacts:
                if not contact:
                    continue
                names = [contact.get("displayName") or "", contact.get("displayNameOverridden") or ""]
                if q and not any(q in n.lower() for n in names):
                    continue
                hits.append({"mid": contact["mid"], "display_name": names[0],
                             "nickname": names[1] or None, "status_message": contact.get("statusMessage")})
            return {"total_friends": len(_all_contact_ids), "matches": len(hits), "contacts": hits[:max(1, limit)]}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_search_groups(query: str = "", limit: int = 20, include_invited: bool = False,
                       refresh: bool = False) -> dict:
    """Search groups you are in by name (case-insensitive substring). Empty query lists groups.

    Returns chat id (C...), name, member count. The group list is fetched once per session.
    """
    global _all_chat_mids
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            if _all_chat_mids is None or refresh:
                res = c.get_all_chat_mids() or {}
                _all_chat_mids = list(res.get("memberChatMids") or [])
                if include_invited:
                    _all_chat_mids += list(res.get("invitedChatMids") or [])
            chats = c.get_groups(_all_chat_mids, forcibly=refresh)
            q = query.strip().lower()
            hits = []
            for chat in chats:
                if not chat:
                    continue
                name = chat.get("chatName") or ""
                if q and q not in name.lower():
                    continue
                members = ((chat.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {}
                hits.append({"chat_id": chat["chatMid"], "name": name, "member_count": len(members)})
            return {"total_groups": len(_all_chat_mids), "matches": len(hits), "groups": hits[:max(1, limit)]}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_list_recent_chats(limit: int = 20, refresh: bool = False, exclude_official: bool = False) -> dict:
    """Most recent chats (1:1 and groups) with unread count and last message preview (decrypted).

    Sorted by latest activity. One getMessageBoxes page (100 chats, like the extension),
    reused for 30 s (refresh=true reloads); exclude_official=true hides official accounts.
    """
    global _boxes
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            boxes = sorted(_get_boxes(force=refresh), key=_box_time, reverse=True)
            if exclude_official:
                official = _official_set([b["id"] for b in boxes])
                boxes = [b for b in boxes if b["id"] not in official]
            boxes = boxes[:max(1, limit)]
            last_msgs = [(b.get("lastMessages") or [None])[0] for b in boxes]
            names = _names_for([b["id"] for b in boxes] + [m.get("from") for m in last_msgs if m])
            out = []
            for b, m in zip(boxes, last_msgs):
                item = {"chat_id": b["id"], "kind": _chat_kind(b["id"]), "name": names.get(b["id"], ""),
                        "unread": int(b.get("unreadCount") or 0)}
                if m:
                    item["last_message"] = _format_message(m, names, c.mid)
                out.append(item)
            return {"chats": out}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_get_messages(chat_id: str, count: int = 20, before_message_id: str | None = None,
                      mark_as_read: bool = True, refresh: bool = False) -> dict:
    """Read messages of a chat (U... user or C... group), oldest first, E2EE decrypted.

    Like opening the chat in LINE: the latest 50 are loaded once and reused for 60 s
    (refresh=true reloads), and a read receipt is sent for new incoming messages
    (mark_as_read, default true — the other side sees "Read"; nothing is sent if there is
    nothing new). count is capped at 50. For older history pass before_message_id = the
    oldest id from a previous call (scrolling up; no read receipt).
    """
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            seen = _msg_index.setdefault(chat_id, {})
            if before_message_id:
                anchor = seen.get(before_message_id)
                if not anchor:
                    return {"error": "before_message_id must be a message id returned earlier for this chat"}
                msgs = c.get_previous_messages(chat_id, before_message_id,
                                               anchor.get("deliveredTime") or anchor.get("createdTime"), count)
                msgs = [m for m in msgs if m.get("id") != before_message_id]
            else:
                msgs = _get_recent(chat_id, force=refresh)
            msgs = (msgs or [])[:max(1, min(count, 50))]
            for m in msgs:
                seen[m["id"]] = m
            names = _names_for([chat_id] + [m.get("from") for m in msgs]
                               + [x.get("M") for m in msgs for x in _mentionees(m)])
            ordered = sorted(msgs, key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0))
            formatted = [_format_message(m, names, c.mid) for m in ordered]
            if any(f["is_me"] for f in formatted):
                try:
                    ranges = _get_read_ranges(chat_id, force=refresh)
                    current = None
                    if chat_id.startswith("C"):  # ignore read ranges of members who left
                        chat = c.get_groups([chat_id])[0] or {}
                        current = set((((chat.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {}))
                    for f in formatted:
                        if f["is_me"] and f["id"] and not str(f["id"]).startswith("local-"):
                            f["read_count"] = len([r for r in _readers(f["id"], ranges)
                                                   if r != c.mid and (current is None or r in current)])
                except Exception:
                    pass
            _pacer.mark_read(chat_id)
            read_up_to = None
            if mark_as_read and not before_message_id:
                read_up_to = _send_read_receipt(chat_id, _get_recent(chat_id))
            return {
                "read_receipt_sent": bool(read_up_to),
                "chat_id": chat_id, "chat_name": names.get(chat_id, ""), "kind": _chat_kind(chat_id),
                "messages": formatted,
                "has_more": len(msgs) >= min(count, 50),
            }
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_message(chat_id: str, text: str, reply_to_message_id: str | None = None) -> dict:
    """Send a text message from the user's LINE account to a user (U...) or group (C...).

    - Reply to a specific message: reply_to_message_id = its id (from line_get_messages).
    - Mention in a group: write {@U...} for a member (mid from line_get_group_members) or
      {@all} for everyone; it becomes "@DisplayName " with LINE mention metadata. Max 20.
    Encrypted automatically for Letter-Sealing chats. This really sends: confirm the
    recipient and text with the user first. Not idempotent — do not retry blindly.
    """
    with _lock:
        try:
            if not text.strip():
                return {"error": "text is empty"}
            c = client()
            parts = _parse_mentions(text)
            meta = None
            if any(not isinstance(x, str) for x in parts):
                if not chat_id.startswith(("C", "R")):
                    return {"error": "mentions only work in groups"}
                mids = [x["mid"] for x in parts if isinstance(x, dict) and "mid" in x]
                # 3.7.2 labels a mention with the contact's own displayName (not your nickname)
                for x, contact in zip([x for x in parts if isinstance(x, dict) and "mid" in x],
                                      c.get_contacts(mids) if mids else []):
                    x["name"] = (contact or {}).get("displayName") or "Unknown"
                text, meta = c.compose_mentions(parts)
            _pacer.before_send(chat_id, text)
            res = c.send_message(chat_id, text, content_metadata=meta, reply_to=reply_to_message_id) or {}
            if res.get("id"):  # put it in the local store, so reading / unsending needs no refetch
                sent = {"to": chat_id, "toType": c._get_to_type(chat_id), "contentType": 0, "text": text,
                        "contentMetadata": meta or {}, **res, "from": c.mid,
                        "createdTime": res.get("createdTime") or str(int(time.time() * 1000))}
                if reply_to_message_id:
                    sent["relatedMessageId"] = reply_to_message_id
                _msg_index.setdefault(chat_id, {})[res["id"]] = sent
                if chat_id in _recent:
                    at, page = _recent[chat_id]
                    _recent[chat_id] = (at, [sent] + page)
            return {"sent": True, "message_id": res.get("id"), "time": _ts(res.get("createdTime")),
                    "encrypted": bool((res.get("contentMetadata") or {}).get("e2eeVersion"))
                    or bool(c.e2ee and c.e2ee.negotiate(chat_id))}
        except Exception as e:
            return _err(e)


_MENTION_TOKEN = __import__("re").compile(r"\{@(all|[URC][0-9A-Za-z_\-]{20,})\}", __import__("re").I)


def _parse_mentions(text: str) -> list:
    parts, pos = [], 0
    for m in _MENTION_TOKEN.finditer(text):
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


UNSEND_DEFAULT_LIMIT_MS = 24 * 60 * 60 * 1000  # 3.7.2 fallback when the config key is absent


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                      idempotent_hint=False, open_world_hint=True))
def line_unsend_message(chat_id: str, message_id: str) -> dict:
    """Unsend (retract for everyone) one of the user's own messages in a chat.

    Same rules as the LINE extension 3.7.2: only messages sent by this account, and only
    until createdTime + configurations["function.chatroom.message.unsend.timelimit"]
    (24h by default). message_id comes from line_get_messages / line_send_message.
    Irreversible: confirm with the user first.
    """
    with _lock:
        try:
            c = client()
            msg = _find_message(chat_id, message_id)  # the extension already has it in its store
            if msg is None:
                return {"error": "message not found in the latest messages of this chat; "
                                 "read further back with line_get_messages first"}
            if msg.get("from") != c.mid:
                return {"error": "only your own messages can be unsent"}
            limit = c._config_limit("function.chatroom.message.unsend.timelimit", UNSEND_DEFAULT_LIMIT_MS)
            deadline = int(msg.get("createdTime") or 0) + limit
            now = int(time.time() * 1000)
            if now > deadline:
                return {"error": f"too late to unsend (limit {limit // 60000} min after sending)"}
            _pacer.before_unsend()
            c.unsend_message(message_id)
            msg["_unsent"] = True
            if chat_id in _recent:  # update the local store like the extension (isUnsent)
                at, page = _recent[chat_id]
                _recent[chat_id] = (at, [m for m in page if m.get("id") != message_id])
            return {"unsent": True, "message_id": message_id}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_list_unread(limit: int = 20, messages_per_chat: int = 5, exclude_official: bool = True,
                     refresh: bool = False) -> dict:
    """Chats with unread messages, newest activity first: unread count, whether you were
    @mentioned, and up to 5 latest messages each (decrypted). Does not mark anything read.

    exclude_official (default true) hides LINE official accounts (brands, banks, LINE
    services) so people and groups are not buried; totals for both are still reported.
    The chat list is reused for 30 s like the extension's store; refresh=true reloads it.
    """
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            boxes = _get_boxes(force=refresh)
            all_unread = sorted([b for b in boxes if int(b.get("unreadCount") or 0) > 0],
                                key=_box_time, reverse=True)
            official = _official_set([b["id"] for b in all_unread])
            people = [b for b in all_unread if b["id"] not in official]
            unread = (people if exclude_official else all_unread)[:max(1, limit)]
            per = max(1, min(messages_per_chat, 5))  # getMessageBoxes returns at most 5 per chat
            msgs = {b["id"]: (b.get("lastMessages") or [])[:per] for b in unread}
            names = _names_for([b["id"] for b in unread]
                               + [m.get("from") for ms in msgs.values() for m in ms]
                               + [x.get("M") for ms in msgs.values() for m in ms for x in _mentionees(m)])
            out = []
            for b in unread:
                formatted = [_format_message(m, names, c.mid) for m in msgs[b["id"]]]
                formatted.sort(key=lambda m: m["time"])
                for m in msgs[b["id"]]:
                    _msg_index.setdefault(b["id"], {})[m["id"]] = m
                out.append({"chat_id": b["id"], "kind": _chat_kind(b["id"]), "name": names.get(b["id"], ""),
                            "official": b["id"] in official,
                            "unread": int(b.get("unreadCount") or 0),
                            "mentions_me": any(m.get("mentions_me") for m in formatted),
                            "latest_messages": formatted})
            n = lambda bs: sum(int(b.get("unreadCount") or 0) for b in bs)
            return {"unread_chats": len(all_unread), "unread_messages": n(all_unread),
                    "people_and_groups": {"chats": len(people), "messages": n(people)},
                    "official_accounts": {"chats": len(all_unread) - len(people),
                                          "messages": n(all_unread) - n(people)},
                    "showing": "people and groups only" if exclude_official else "all",
                    "chats": out}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_get_group_members(chat_id: str, include_invitees: bool = False) -> dict:
    """Members of a group (C...): mid, display name, your nickname for them, friend or not.
    Use the mid with {@mid} in line_send_message to @mention someone."""
    with _lock:
        try:
            if not chat_id.startswith("C"):
                return {"error": "not a group chat id (C...)"}
            c = client()
            _pacer.before_action()
            chat = c.get_groups([chat_id])[0]
            if not chat:
                return {"error": "group not found (or you are not a member)"}
            extra = (chat.get("extra") or {}).get("groupExtra") or {}
            members = list((extra.get("memberMids") or {}).keys())
            invitees = list((extra.get("inviteeMids") or {}).keys()) if include_invitees else []
            everyone = members + invitees
            others = [m for m in everyone if m != c.mid]
            contacts = dict(zip(others, c.get_contacts(others) if others else []))
            friends = set(_all_contact_ids or [])

            def row(mid, invited=False):
                if mid == c.mid:
                    return {"mid": mid, "display_name": (c.profile or {}).get("displayName"), "is_me": True}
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
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_search_messages(chat_id: str, query: str, max_pages: int = 4, limit: int = 20) -> dict:
    """Search text messages in one chat (case-insensitive substring), newest first.

    LINE has no server-side search, so this scrolls back through history like a person
    would: 50 messages per page, a short random pause between pages, at most max_pages
    pages (default 4 = 200 messages, hard cap 10). Encrypted messages are decrypted first.
    """
    with _lock:
        try:
            q = query.strip().lower()
            if not q:
                return {"error": "query is empty"}
            c = client()
            _pacer.before_action()
            seen = _msg_index.setdefault(chat_id, {})
            pages = max(1, min(max_pages, 10))
            batch = list(_get_recent(chat_id))
            scanned, hits, oldest = 0, [], None
            for page in range(pages):
                if page:
                    if not oldest:
                        break
                    _pacer.before_scroll()
                    batch = [m for m in (c.get_previous_messages(
                        chat_id, oldest["id"], oldest.get("deliveredTime") or oldest.get("createdTime")) or [])
                        if m.get("id") != oldest["id"]]
                if not batch:
                    break
                for m in batch:
                    seen[m["id"]] = m
                    if q in (m.get("text") or "").lower():
                        hits.append(m)
                scanned += len(batch)
                oldest = min(batch, key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0))
                if len(hits) >= limit:
                    break
            hits.sort(key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0), reverse=True)
            hits = hits[:max(1, limit)]
            names = _names_for([chat_id] + [m.get("from") for m in hits])
            return {"chat_id": chat_id, "chat_name": names.get(chat_id, ""), "query": query,
                    "scanned_messages": scanned,
                    "oldest_scanned": _ts((oldest or {}).get("deliveredTime") or (oldest or {}).get("createdTime")),
                    "matches": [_format_message(m, names, c.mid) for m in hits]}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ)
def line_get_read_status(chat_id: str, message_ids: list[str] | None = None, count: int = 5,
                         mine_only: bool = True, refresh: bool = False) -> dict:
    """Who has read messages in a chat (groups: read / not read per member).

    Uses getMessageReadRange like the extension (which shows "Read N" on your messages);
    the per-member ranges also tell who, for any message. Checks message_ids (anyone's
    messages), or the latest `count` messages — only yours by default, everyone's with
    mine_only=false. The sender and you are left out of the lists. Read data is reused for
    30 s; refresh=true reloads. Does not mark anything read.
    """
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            if message_ids:
                msgs = [m for m in (_find_message(chat_id, i) for i in message_ids) if m]
                missing = [i for i in message_ids if not _find_message(chat_id, i)]
            else:
                recent = _get_recent(chat_id, force=refresh)
                msgs = [m for m in recent if not mine_only or m.get("from") == c.mid][:max(1, min(count, 20))]
                missing = []
            msgs = [m for m in msgs if not str(m.get("id")).startswith("local-")]
            if not msgs:
                return {"chat_id": chat_id, "messages": [], "missing": missing,
                        "note": "no matching messages (only the latest 50 are searched)"}
            ranges = _get_read_ranges(chat_id, force=refresh)
            members: list[str] = []
            if chat_id.startswith("C"):
                chat = c.get_groups([chat_id])[0] or {}
                members = [m for m in (((chat.get("extra") or {}).get("groupExtra") or {}).get("memberMids") or {})
                           if m != c.mid]
            elif chat_id.startswith("U"):
                members = [chat_id]
            else:
                members = [m for m in ranges if m != c.mid]
            names = _names_for(members + list(ranges))
            out = []
            for m in sorted(msgs, key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0)):
                sender = m.get("from")
                # ranges also hold members who already left the group: count current members only.
                # The viewer never appears in ranges (they describe *other* members' reads).
                current = set(members) if chat_id.startswith("C") and members else None
                readers = [r for r in _readers(m["id"], ranges)
                           if r not in (c.mid, sender) and (current is None or r in current)]
                item = _format_message(m, names, c.mid)
                item.update({"read_count": len(readers),
                             "read_by": [names.get(r) or r for r in readers]})
                if members:
                    item["not_read_by"] = [names.get(x) or x for x in members
                                           if x not in readers and x not in (c.mid, sender)]
                out.append(item)
            result = {"chat_id": chat_id, "chat_name": names.get(chat_id) or _names_for([chat_id]).get(chat_id, ""),
                      "member_count": len(members) + 1 if members else None, "messages": out}
            if missing:
                result["missing"] = missing
            return result
        except Exception as e:
            return _err(e)


MAX_SEND_BYTES = 1024 ** 3


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_media(chat_id: str, file_path: str, quality: str = "original", as_file: bool = False) -> dict:
    """Send a local image or file to a user (U...) or group (C...), like attaching it in LINE.

    - Images (jpg/png/gif/bmp, <= 20 MB) are sent as photos; quality "original" (LINE's default:
      untouched file, GPS location removed from JPEG EXIF) or "standard" (re-encoded JPEG,
      ~1280x1280 pixels). as_file=true sends any file as a document.
    - Other files, and video / audio, are sent as files (max 1 GB).
    - Letter-Sealing chats use encrypted media automatically when the server enables it.
    This really sends: confirm the recipient and the file with the user first. Not idempotent.
    """
    with _lock:
        try:
            path = Path(file_path).expanduser()
            if not path.is_file():
                return {"error": f"file not found: {path}"}
            size = path.stat().st_size
            if size == 0:
                return {"error": "file is empty"}
            if size > MAX_SEND_BYTES:
                return {"error": "file is larger than 1 GB"}
            if quality not in ("original", "standard"):
                return {"error": 'quality must be "original" or "standard"'}
            c = client()
            _pacer.before_attach(chat_id)
            res = c.send_media(chat_id, path.read_bytes(), path.name, photo_resolution=quality, as_file=as_file)
            if res.get("id"):
                # cache the decrypted view (server copy has ENC_KM/FILE_NAME inside the E2EE chunks)
                sent = {**res["local_message"], "id": res["id"],
                        "createdTime": res.get("createdTime") or str(int(time.time() * 1000))}
                _msg_index.setdefault(chat_id, {})[res["id"]] = sent
                if chat_id in _recent:
                    at, page = _recent[chat_id]
                    _recent[chat_id] = (at, [sent] + page)
            return {"sent": True, "message_id": res.get("id"), "time": _ts(res.get("createdTime")),
                    "sent_as": "image" if res["content_type"] == 1 else "file", "name": res["name"],
                    "encrypted_media": res["flow"] == 2, "notes": res.get("notes") or []}
        except Exception as e:
            return _err(e)


MEDIA_DIR = Path.home() / "Downloads" / "LINE"
INLINE_IMAGE_MAX_PX = 1568          # downscale bigger images before handing them to the model
TEXT_EXTS = {".txt", ".csv", ".json", ".md", ".log", ".xml", ".yaml", ".yml", ".sql", ".ini", ".tsv"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_EXT_BY_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
                "video/mp4": ".mp4", "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/mpeg": ".mp3",
                "application/pdf": ".pdf"}
_DEFAULT_EXT = {1: ".jpg", 2: ".mp4", 3: ".m4a", 14: ""}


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


def _safe(name: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in " ._-()[]" else "_" for ch in name).strip(" .")
    return keep[:120] or "file"


def _inline_image(data: bytes) -> tuple[Image, dict]:
    """Image content for the model (downscaled JPEG/PNG if large) + its dimensions."""
    import io
    from PIL import Image as PILImage
    im = PILImage.open(io.BytesIO(data))
    w, h = im.size
    fmt = (im.format or "PNG").lower()
    if max(w, h) > INLINE_IMAGE_MAX_PX or len(data) > 3_500_000 or fmt not in ("png", "jpeg", "gif", "webp"):
        im.thumbnail((INLINE_IMAGE_MAX_PX, INLINE_IMAGE_MAX_PX))
        buf = io.BytesIO()
        if im.mode in ("RGBA", "LA", "P"):
            im.save(buf, format="PNG"); fmt = "png"
        else:
            im.convert("RGB").save(buf, format="JPEG", quality=85); fmt = "jpeg"
        data = buf.getvalue()
    return Image(data=data, format=fmt), {"width": w, "height": h}


@mcp.tool(annotations=READ, structured_output=False)
def line_get_media(chat_id: str, message_id: str, original: bool = False, save: bool = False) -> list:
    """Open an image / video / audio / file message (E2EE media is decrypted).

    - image: returns the thumbnail by default (like the chat bubble); original=true fetches
      the full image (like opening the viewer). save=true also writes it to ~/Downloads/LINE/.
    - file / video / audio: downloaded like clicking "save" (object_info check first) and
      written to ~/Downloads/LINE/<chat>/; small text files are returned inline, image files
      are shown. For video, original=false returns only the poster frame.
    message_id comes from line_get_messages / line_list_unread / line_search_messages.
    """
    with _lock:
        try:
            c = client()
            # pause first (thumbnail scrolls into view / click to open), then look the message up
            peek = _msg_index.get(chat_id, {}).get(message_id) or {}
            thumb = not original and peek.get("contentType") in (1, 2)
            (_pacer.before_thumbnail if thumb else _pacer.before_action)()
            msg = _find_message(chat_id, message_id)
            if msg is None:
                return [json.dumps({"error": "message not found in the latest messages; read it first with "
                                              "line_get_messages / line_search_messages"})]
            ct = msg.get("contentType")
            kind = CONTENT_TYPES.get(ct, str(ct))
            if ct not in (1, 2, 3, 14):
                return [json.dumps({"error": f"message is not media (type {kind})"})]
            meta = msg.get("contentMetadata") or {}
            preview = (ct in (1, 2)) and not original

            info = {"message_id": message_id, "type": kind, "preview": preview,
                    "encrypted": bool(meta.get("ENC_KM")), "size": meta.get("FILE_SIZE")}
            name = meta.get("FILE_NAME")
            if not preview and ct != 1:  # saving a file: 3.7.2 checks object_info.obs first
                oi = c.media_object_info(msg)
                if oi.get("status") == "notexist":
                    return [json.dumps({**info, "error": "file no longer available on the server"})]
                if oi.get("encodeStatus") == "ing":
                    return [json.dumps({**info, "error": "still being processed on the server; try later"})]
                name = name or oi.get("name")
            res = c.download_media(msg, preview=preview)
            data = res["data"]
            info["bytes"] = len(data)

            ext = Path(name).suffix.lower() if name else ""
            if not ext:
                ext = (_sniff_ext(data) or _EXT_BY_MIME.get((res.get("mime") or "").split(";")[0])
                       or _DEFAULT_EXT.get(ct, ""))
            filename = _safe(Path(name).stem if name else message_id) + ext
            if name:
                info["file_name"] = name

            out: list = []
            must_save = (ct != 1 and not preview) or save
            if must_save:
                chat_name = _names_for([chat_id]).get(chat_id) or chat_id
                folder = MEDIA_DIR / _safe(chat_name)
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / filename
                if preview:
                    target = target.with_name(target.stem + "_preview" + target.suffix)
                target.write_bytes(data)
                info["saved_to"] = str(target)

            if ct == 1 or (ct == 2 and preview) or ext in IMAGE_EXTS:
                try:
                    img, dims = _inline_image(data)
                    info.update(dims)
                    out.append(img)
                except Exception as e:
                    info["note"] = f"could not render image inline: {e}"
            elif ext in TEXT_EXTS and len(data) <= 200_000:
                info["text"] = data.decode("utf-8", errors="replace")
            return [json.dumps(info, ensure_ascii=False)] + out
        except Exception as e:
            return [json.dumps(_err(e), ensure_ascii=False)]


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
