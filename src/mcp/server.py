"""
LINE MCP server (stdio) on top of `Account` (src/account): the same tools for every platform.

Run:
    .venv/bin/python -m src.mcp.server            # LINE_PLATFORM=chrome (default), mac or android

Login: call the line_login tool; it opens a local page with the QR code (and PIN). The token
and the E2EE keys are stored in ~/.line-client/.

The rules (caching, read receipts, pacing, ...) live in src/account/account.py; this file only
exposes them as tools. All tool calls are serialised, like a single app window.
"""

from __future__ import annotations

import json
import threading
import time

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.utilities.types import Image
from mcp.types import ToolAnnotations

from ..account import Account, LineError, NotLoggedIn, get_platform
from ..common.login_web import LoginSession

PLATFORM = get_platform()          # LINE_PLATFORM, default chrome
INLINE_IMAGE_MAX_PX = 1568         # downscale bigger images before handing them to the model

mcp = MCPServer(
    name="line",
    instructions=(
        f"Access the user's personal LINE account (as {PLATFORM.label}). "
        "If a tool says the user is not logged in or the token expired, call line_login, give the "
        "user the returned URL, then poll line_login_status every few seconds; relay the PIN to the "
        "user immediately if one appears (it is only valid for about a minute). "
        "Use line_search_contacts / line_search_groups / line_list_recent_chats to find a chat id "
        "(U... = 1:1, C... = group, m... = Square/OpenChat chat on the Mac and Android logins), line_get_messages to read it, line_send_message to send. "
        "Sending is a real message from the user's account: confirm the recipient and text with "
        "the user before calling line_send_message. line_unsend_message retracts one of the user's own "
        "messages for everyone (within the server's time limit, 24h by default): confirm first. "
        "line_logout signs this device out and deletes the local token and keys: confirm first. "
        "line_send_media sends a local file from the user's account: confirm recipient and file first. "
        "Media to Square chats (m...) can be sent on the Mac and Android logins (the Mac login does not send to Square threads)."
    ),
)

_lock = threading.RLock()
_login: LoginSession | None = None
_account: Account | None = None


def _reset_session() -> None:
    """Forget the account and every cache (after re-login or token expiry)."""
    global _account
    stop = getattr(_account.b, "stop_events", None) if _account else None
    if callable(stop):
        stop()
    _account = None


def account() -> Account:
    global _account
    if _account is None:
        if _login and _login.active:
            raise NotLoggedIn("Login in progress: check line_login_status")
        _account = Account(PLATFORM.open())
    ensure = getattr(_account.b, "ensure_events", None)      # Android: push stream + full sync
    if callable(ensure):
        ensure()
    return _account


def _err(e: Exception) -> dict:
    e = (_account.translate(e) if _account else PLATFORM.translate(e))
    if isinstance(e, LineError):
        if e.need_login:
            _reset_session()
            msg = str(e)
            return {"error": msg if "line_login" in msg else f"{msg}: call line_login", "login_required": True}
        return {"error": str(e)}
    return {"error": str(e)}


def _call(fn, *args, **kw) -> dict:
    with _lock:
        try:
            return fn(account(), *args, **kw)
        except Exception as e:
            return _err(e)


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

            _login = LoginSession(PLATFORM.login_flow(), on_success=on_success)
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
        if _account:
            _account.pacer.before_action()
            stop = getattr(_account.b, "stop_events", None)
            if callable(stop):
                stop()
        result = PLATFORM.logout(_account.b if _account else None, forget_certificate)
        _reset_session()
        return result


@mcp.tool(annotations=READ_LOCAL)
def line_login_status(include_qr: bool = False, theme: str = "dark") -> dict:
    """Progress of line_login: state starting | waiting_scan (qr_attempt) | waiting_pin (with pin) |
    logging_in | done (with mid, e2ee_keys) | failed. Relay a PIN to the user right away.
    include_qr=true adds the current QR as text (terminal mode) — show it again whenever
    qr_attempt changes, because the previous one has expired.
    Android login: `sync` shows the background push stream and full sync (started by the first tool
    call, e.g. line_whoami); friends, groups and messages are readable once full_sync is "done"."""
    status = getattr(_account.b, "events_status", None) if _account else None
    sync = status() if callable(status) else None
    if not _login:
        out = {"state": "idle", "logged_in": PLATFORM.has_saved_login(),
               "message": "No login started. Call line_login to log in."}
        return {**out, "sync": sync} if sync else out
    out = _login.status()
    if sync:
        out["sync"] = sync
    if include_qr and out["state"] == "waiting_scan":
        out["qr_text"] = _login.qr_text(theme)
    return out


@mcp.tool(annotations=READ)
def line_whoami() -> dict:
    """The logged-in LINE account (mid, display name, region) and whether E2EE keys are loaded."""
    return _call(Account.whoami)


@mcp.tool(annotations=READ)
def line_search_contacts(query: str = "", limit: int = 20, refresh: bool = False) -> dict:
    """Search friends by display name or the nickname you set (case-insensitive substring).

    Empty query lists friends. Returns mid (use as chat id), name, nickname, status message.
    The friend list is fetched once per session; refresh=true re-fetches it.
    """
    return _call(Account.search_contacts, query, limit, refresh)


@mcp.tool(annotations=READ)
def line_search_groups(query: str = "", limit: int = 20, include_invited: bool = False,
                       refresh: bool = False) -> dict:
    """Search groups you are in by name (case-insensitive substring). Empty query lists groups.

    Returns chat id (C...), name, member count. The group list is fetched once per session.
    Legacy multi-person rooms (R...) are not listed on LINE for Mac: the app keeps them in a
    local room table, and its full sync sends getRoomsV2 only for room ids already in that table
    (this client keeps no room table, so nothing to list or name).
    """
    return _call(Account.search_groups, query, limit, include_invited, refresh)


@mcp.tool(annotations=READ)
def line_list_recent_chats(limit: int = 20, refresh: bool = False, exclude_official: bool = False) -> dict:
    """Most recent chats (1:1 and groups) with unread count and last message preview (decrypted).

    Sorted by latest activity. One getMessageBoxes page (100 chats, like the extension),
    reused for 30 s (refresh=true reloads); exclude_official=true hides official accounts.
    """
    return _call(Account.list_recent_chats, limit, refresh, exclude_official)


@mcp.tool(annotations=READ)
def line_get_messages(chat_id: str, count: int = 20, before_message_id: str | None = None,
                      mark_as_read: bool = True, refresh: bool = False) -> dict:
    """Read messages of a chat (U... user, C... group, or m... Square/OpenChat chat on Mac/Android), oldest first, E2EE decrypted.

    Like opening the chat in LINE: the latest 50 are loaded once and reused for 60 s
    (refresh=true reloads), and a read receipt is sent for new incoming messages
    (mark_as_read, default true — the other side sees "Read"; nothing is sent if there is
    nothing new). count is capped at 50. For older history pass before_message_id = the
    oldest id from a previous call (scrolling up; no read receipt). Square chats on Mac page back
    only from messages fetched by line_get_messages (ids from line_list_unread /
    line_list_recent_chats / your own sends are found by opening the chat first, or refused).
    """
    return _call(Account.get_messages, chat_id, count, before_message_id, mark_as_read, refresh)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_message(chat_id: str, text: str, reply_to_message_id: str | None = None) -> dict:
    """Send a text message from the user's LINE account to a user (U...), group (C...), or Square/OpenChat chat (m..., Mac/Android logins).

    - Reply to a specific message: reply_to_message_id = its id (from line_get_messages).
    - Mention in a group: write {@U...} for a member (mid from line_get_group_members) or
      {@all} for everyone; it becomes "@DisplayName " with LINE mention metadata. Max 20.
    - Square chats (m...) on the Mac login: replies work; mention a member with {@p...} (their
      Square member id from line_get_group_members; labelled with their Square display name).
      LINE mids ({@U...}) and {@all} are refused in Square chats (LINE for Mac allows @All only
      when the Square's authority.sendAllMention covers your member role, data this client does
      not receive); other logins refuse Square mentions.
    Encrypted automatically for Letter-Sealing chats. This really sends: confirm the
    recipient and text with the user first. Not idempotent — do not retry blindly.
    """
    return _call(Account.send_message, chat_id, text, reply_to_message_id)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                      idempotent_hint=False, open_world_hint=True))
def line_unsend_message(chat_id: str, message_id: str) -> dict:
    """Unsend (retract for everyone) one of the user's own messages in a chat.

    Same rules as the LINE extension 3.7.2: only messages sent by this account, and only
    until createdTime + configurations["function.chatroom.message.unsend.timelimit"]
    (24h by default; LINE for Mac checks the same key, and for Square chats
    "function.square.chatroom.message.unsend.timelimit", from its stored getConfigurations
    answer). message_id comes from line_get_messages / line_send_message.
    Irreversible: confirm with the user first.
    """
    return _call(Account.unsend_message, chat_id, message_id)


@mcp.tool(annotations=READ)
def line_list_unread(limit: int = 20, messages_per_chat: int = 5, exclude_official: bool = True,
                     refresh: bool = False) -> dict:
    """Chats with unread messages, newest activity first: unread count, whether you were
    @mentioned, and up to 5 latest messages each (decrypted). Does not mark anything read.

    exclude_official (default true) hides LINE official accounts (brands, banks, LINE
    services) so people and groups are not buried; totals for both are still reported.
    The chat list is reused for 30 s like the extension's store; refresh=true reloads it.
    LINE for Mac: counts are the app's local counters (kept from received operations, seeded
    by the last full sync); "unread_is_minimum" marks a count that is a lower bound.
    """
    return _call(Account.list_unread, limit, messages_per_chat, exclude_official, refresh)


@mcp.tool(annotations=READ)
def line_get_group_members(chat_id: str, include_invitees: bool = False) -> dict:
    """Members of a group (C...): mid, display name, your nickname for them, friend or not.
    Use the mid with {@mid} in line_send_message to @mention someone (Square chats on the Mac
    login: the p... member id). Legacy rooms (R...) are
    refused on LINE for Mac (no room data, see line_search_groups)."""
    return _call(Account.get_group_members, chat_id, include_invitees)


@mcp.tool(annotations=READ)
def line_search_messages(chat_id: str, query: str, max_pages: int = 4, limit: int = 20) -> dict:
    """Search text messages in one chat (case-insensitive substring), newest first.

    LINE has no server-side search, so this scrolls back through history like a person
    would: 50 messages per page, a short random pause between pages, at most max_pages
    pages (default 4 = 200 messages, hard cap 10). Encrypted messages are decrypted first.
    """
    return _call(Account.search_messages, chat_id, query, max_pages, limit)


@mcp.tool(annotations=READ)
def line_get_read_status(chat_id: str, message_ids: list[str] | None = None, count: int = 5,
                         mine_only: bool = True, refresh: bool = False) -> dict:
    """Who has read messages in a chat (groups: read / not read per member).

    Uses getMessageReadRange like the extension (which shows "Read N" on your messages);
    the per-member ranges also tell who, for any message. Checks message_ids (anyone's
    messages), or the latest `count` messages — only yours by default, everyone's with
    mine_only=false. The sender and you are left out of the lists. Read data is reused for
    30 s; refresh=true reloads. Does not mark anything read. Square chats (m..., Mac login):
    there is no Square getMessageReadRange; like LINE for Mac, counts come from the members'
    read marks (notifiedMarkAsRead) in the chat's fetched events, so only reads that appear in
    the latest events count, and there is no not_read_by list.
    """
    return _call(Account.get_read_status, chat_id, message_ids, count, mine_only, refresh)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_media(chat_id: str, file_path: str, quality: str = "original", as_file: bool = False) -> dict:
    """Send a local image or file to a user (U...), group (C...) or Square chat (m..., Mac/Android logins), like attaching it in LINE.

    Square chats (m...): on the LINE for Mac login they always use the legacy upload (to the
    Square media service), like the Mac app; image groups there follow the server's Square
    grouping setting; the Mac login does not send to Square threads.

    On the LINE for Mac login the file is classified and sent the way the Mac app does it: photos,
    video and audio, and other files, through the legacy or the encrypted upload as the server
    chooses. MP4 / MOV / M4A are read directly; other containers the Mac app plays (MP3, AAC, WAV,
    AIFF, CAF, FLAC, AMR, AC3, Ogg, MPEG-PS / TS, ...) need ffmpeg / ffprobe, and AVI / FLV / MKV /
    WebM / WMV / WMA go as files, as in the app. A video on the encrypted upload also needs ffmpeg
    (its thumbnail frame); audio on the encrypted upload is sent only when the server turns
    transcoding on, re-encoded with ffmpeg to the app's small mono AAC (.m4a) unless it already is
    one. Some cases raise an error and nothing is sent: audio needing the encrypted upload while
    transcoding is off (the app itself would send a broken message), video the server wants
    transcoded with its default profile (the app's own export throws; with profile base / main /
    high it is re-encoded with ffmpeg like the app, as l<UUID>.mp4), quality "standard", as_file
    for media, and video / audio when ffmpeg is missing.

    On the LINE for Android login: photos, MP4 / M4A audio (voice message), as_file documents, and
    videos (MP4 / MOV). A video is re-encoded with ffmpeg to LINE for Android's transcoding targets
    (default 960x540, 1.2 Mbps, 30 fps) and sent through the legacy upload, or through the
    encrypted upload (with a preview frame) when the chat needs it and LINE_ANDROID_DENSITY_DPI is
    set; it is refused when ffmpeg / ffprobe are missing, when the result is over 200 MB, or when
    the chat needs the encrypted upload and LINE_ANDROID_DENSITY_DPI is not set. Send a video with
    as_file=true to keep it unchanged.

    - Images (jpg/png/gif/bmp, <= 20 MB) are sent as photos; quality "original" (LINE's default:
      untouched file, GPS location removed from JPEG EXIF) or "standard" (re-encoded JPEG,
      ~1280x1280 pixels). as_file=true sends any file as a document.
    - Other files, and video / audio, are sent as files (max 1 GB).
    - Letter-Sealing chats use encrypted media automatically when the server enables it.
    This really sends: confirm the recipient and the file with the user first. Not idempotent.
    """
    return _call(Account.send_media, chat_id, file_path, quality, as_file)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
def line_send_images(chat_id: str, file_paths: list[str], quality: str = "original") -> dict:
    """Send 2 or more local images to a chat as one image group, like picking several photos at
    once in LINE (they show as one grouped album bubble).

    Available on the LINE for Android (tablet) and LINE for Mac logins, which send groups like
    their apps (one upload after the other with a shared group id, or per image an encrypted upload
    plus a message). On Mac, groups are made only when the server turns grouping on, and only from
    2..10 consecutive still images; GIFs and other files in the list go as their own messages. On
    the encrypted upload the group id comes from the first image's sendMessage reply; without one
    only the first image is sent and an error is raised. Square
    chats (m...) work on both logins (Mac: legacy upload, the server's Square grouping setting). Other logins return an error; send
    the images one by one with line_send_media instead.

    - quality "original" (EXIF date / GPS cleared) or "standard" (max 1280x1280, JPEG).
    - Images sent before a failure stay sent; the error lists what was sent.
    This really sends: confirm the recipient and the files with the user first. Not idempotent.
    """
    return _call(Account.send_images, chat_id, file_paths, quality)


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
    - file / video / audio: downloaded like clicking "save" (object_info check first on the
      Chrome login; LINE for Mac does not make that request) and written to
      ~/Downloads/LINE/<chat>/; small text files are returned inline, image files are shown.
      For video, original=false returns only the poster frame on the Chrome login; LINE for Mac
      has no video thumbnail download (it is refused there: use original=true).
    message_id comes from line_get_messages / line_list_unread / line_search_messages.
    """
    info = _call(Account.get_media, chat_id, message_id, original, save)
    data = info.pop("data", None)
    inline = info.pop("inline_image", False)
    out: list = []
    if data is not None and inline:
        try:
            img, dims = _inline_image(data)
            info.update(dims)
            out.append(img)
        except Exception as e:
            info["note"] = f"could not render image inline: {e}"
    return [json.dumps(info, ensure_ascii=False)] + out


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
