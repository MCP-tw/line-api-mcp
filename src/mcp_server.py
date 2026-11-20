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
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer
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
        "messages for everyone (within the server's time limit, 24h by default): confirm first."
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
    global _client, _all_contact_ids, _all_chat_mids, _boxes
    _client = None
    _all_contact_ids = _all_chat_mids = _boxes = None
    _msg_index.clear()


def client() -> LineChromeClient:
    global _client
    if _client is None:
        if _login and _login.active:
            raise NotLoggedIn("Login in progress: check line_login_status")
        if not TOKENS_FILE.exists():
            raise NotLoggedIn("Not logged in: call line_login")
        token = json.loads(TOKENS_FILE.read_text())["auth_token"]
        c = LineChromeClient(auth_token=token, signer=signer())
        if not c.mid:
            raise NotLoggedIn("LINE token rejected (expired?): call line_login")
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
    if m.get("relatedMessageId"):
        out["reply_to"] = m["relatedMessageId"]
    return out


def _err(e: Exception) -> dict:
    if isinstance(e, NotLoggedIn):
        return {"error": str(e), "login_required": True}
    if isinstance(e, APIError):
        detail = e.data.get("reason") if isinstance(e.data, dict) else None
        code = e.data.get("code") if isinstance(e.data, dict) else e.code
        need_login = e.code == 10004 or code in (8, 119)  # REQUEST_NEED_LOGIN / AUTHENTICATION_FAILED / refresh required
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
def line_login(open_browser: bool = True) -> dict:
    """Start LINE QR login. Opens a local web page (and returns its URL) showing the QR code.

    The user scans it with the LINE app on their phone; if a PIN appears, they type it on the
    phone. Poll line_login_status until state is "done" (or "failed"). Calling this while a
    login is already in progress returns the existing page.
    """
    global _login
    with _lock:
        try:
            if _login and _login.active:
                return {**_login.status(), "note": "login already in progress"}

            def on_success(_res):
                with _lock:
                    _reset_session()

            _login = LoginSession(signer(), on_success=on_success)
            url = _login.start(open_browser=open_browser)
            return {"url": url, "state": _login.state,
                    "instructions": "Open the URL, scan the QR code with the LINE app on your phone, "
                                    "and enter the PIN on the phone if one is shown."}
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=READ_LOCAL)
def line_login_status() -> dict:
    """Progress of line_login: state starting | waiting_scan | waiting_pin (with pin) | logging_in |
    done (with mid, e2ee_keys) | failed. Relay a PIN to the user right away."""
    if not _login:
        return {"state": "idle", "logged_in": TOKENS_FILE.exists(),
                "message": "No login started. Call line_login to log in."}
    return _login.status()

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
def line_list_recent_chats(limit: int = 20, refresh: bool = True) -> dict:
    """Most recent chats (1:1 and groups) with unread count and last message preview (decrypted).

    One getMessageBoxes page (100 chats, like the extension); refresh=false reuses the last list.
    """
    global _boxes
    with _lock:
        try:
            c = client()
            _pacer.before_action()
            if _boxes is None or refresh:
                _boxes = c.get_message_boxes(count=c._config_limit("function.limit.sync.messageboxes", 100))
            boxes = _boxes[:max(1, limit)]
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
                      mark_as_read: bool = False) -> dict:
    """Read messages of a chat (U... user or C... group), oldest first, E2EE decrypted.

    count is capped at 50 per call (same page size as the extension). For older history,
    pass before_message_id = the oldest id from a previous call. mark_as_read=true also
    sends a read receipt like opening the chat in LINE (the other side sees "Read");
    default false.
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
                msgs = c.get_recent_messages(chat_id, count)
            msgs = (msgs or [])[:max(1, min(count, 50))]
            for m in msgs:
                seen[m["id"]] = m
            names = _names_for([chat_id] + [m.get("from") for m in msgs])
            ordered = sorted(msgs, key=lambda m: int(m.get("deliveredTime") or m.get("createdTime") or 0))
            _pacer.mark_read(chat_id)
            read_receipt = False
            if mark_as_read and ordered and not before_message_id:
                c.send_chat_checked(chat_id, ordered[-1]["id"])
                read_receipt = True
            return {
                "read_receipt_sent": read_receipt,
                "chat_id": chat_id, "chat_name": names.get(chat_id, ""), "kind": _chat_kind(chat_id),
                "messages": [_format_message(m, names, c.mid) for m in ordered],
                "has_more": len(msgs) >= min(count, 50),
            }
        except Exception as e:
            return _err(e)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_message(chat_id: str, text: str, reply_to_message_id: str | None = None) -> dict:
    """Send a text message from the user's LINE account to a user (U...) or group (C...).

    Encrypted automatically for Letter-Sealing chats. This really sends: confirm the
    recipient and text with the user first. Not idempotent — do not retry blindly.
    """
    with _lock:
        try:
            if not text.strip():
                return {"error": "text is empty"}
            c = client()
            _pacer.before_send(chat_id, text)
            res = c.send_message(chat_id, text, reply_to=reply_to_message_id) or {}
            if res.get("id"):  # remember it, so an immediate unsend needs no extra fetch
                _msg_index.setdefault(chat_id, {})[res["id"]] = {
                    **res, "from": c.mid, "createdTime": res.get("createdTime") or str(int(time.time() * 1000))}
            return {"sent": True, "message_id": res.get("id"), "time": _ts(res.get("createdTime")),
                    "encrypted": bool((res.get("contentMetadata") or {}).get("e2eeVersion"))
                    or bool(c.e2ee and c.e2ee.negotiate(chat_id))}
        except Exception as e:
            return _err(e)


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
            seen = _msg_index.setdefault(chat_id, {})
            msg = seen.get(message_id)
            if msg is None:  # same page the extension would already have in its store
                for m in c.get_recent_messages(chat_id) or []:
                    seen[m["id"]] = m
                msg = seen.get(message_id)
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
            return {"unsent": True, "message_id": message_id}
        except Exception as e:
            return _err(e)


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
