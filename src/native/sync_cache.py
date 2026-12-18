"""
Local cache of what LINE for Mac's full sync fetched (the app keeps it in its local database:
`contact`, `groupChat`, `buddyDetail`, `chat` tables and the settings keys
lastRequestedSyncType / syncCompletedMessageWrapupList / lastLineContactsSyncDateV2, see
AUDIT_MAC_FULLSYNC §3). Here: one JSON file per account next to the platform's tokens file,
<state dir>/native_cache_<mid>.json (0600), written by src/native/fullsync.py and read by
NativeBackend (platform "mac") for friends, groups, the chat list and names.

Friends, groups and members are replaced when a full sync runs (the server asks for one with
fullSyncResponse); between full syncs the contact / group operations of every sync answer update
them as the app's ContactMergeTask / GroupMergeTask do (src/native/ops_cache.py). Two more
sections follow later answers: "settings" / "configurations" (every getSettings /
getConfigurations answer is stored, like the app's lineSettings and configuration rows) and
"unread" (per-chat unread counters kept from operations, see apply_unread_ops below).

bytes (E2EE chunks of the boxes' last messages) are stored as {"$b": base64} and restored on load.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path

VERSION = 1
_lock = threading.Lock()


def cache_file(device, mid: str) -> Path:
    """<state dir>/native_cache_<mid>.json (same directory as the device's tokens file)."""
    return Path(device.tokens_file).with_name(f"native_cache_{mid}.json")


def to_json(v):
    """Thrift-decoded / converted values → JSON-safe values (bytes → {"$b": b64}, keys → str)."""
    if isinstance(v, (bytes, bytearray)):
        return {"$b": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, dict):
        return {str(k.decode("utf-8", "replace") if isinstance(k, (bytes, bytearray)) else k): to_json(x)
                for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [to_json(x) for x in v]
    return v


def from_json(v):
    if isinstance(v, dict):
        if len(v) == 1 and "$b" in v and isinstance(v["$b"], str):
            return base64.b64decode(v["$b"])
        return {k: from_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [from_json(x) for x in v]
    return v


from ..common.filelock import atomic_replace


def load(path: Path) -> dict:
    """The cached data ({} when there is none or it cannot be read)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return {}
    return data


def save(path: Path, data: dict) -> None:
    path = Path(path)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        out = dict(data)
        out["version"] = VERSION
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(to_json(out), ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        atomic_replace(tmp, path)


def remove(path: Path) -> bool:
    path = Path(path)
    if path.exists():
        path.unlink()
        return True
    return False


# ── unread counts (LINE for Mac chat table "unreadCount", AUDIT_MAC_UNREAD_SWITCH §A) ──
#
# The app keeps one counter per chat in its local database and changes it only from operations
# (ChatServiceImpl ChatMergeTask, updateChatOnAsyncThread 0x101f38010), never by asking the
# server: getMessageBoxes of the full sync is sent with withUnreadCount false, and its answer
# writes unreadCount only when the request asked for it (0x1023a4cfc → 0x1023a5b24, legacy sync
# only). Section "unread" of the cache file: {chat id: state}, state =
#   count                  the counter
#   exact                  False when the count is a lower bound (seeded from a full sync chat
#                          list, see seed_unread); operations keep the flag, a reset sets True
#   checkedId              the last SEND_CHAT_CHECKED id (or the box's lastSeenMessageId)
#   lastReceivedOpRev      revision of the last counted RECEIVE_MESSAGE (0x101f386dc)
#   lastMessageId / lastMessageCreatedTime   the chat's last message (old-message checks)
#   lastMessage            that message (JSON form), for chats the cached chat list lacks
#   ids                    message ids of this chat seen in operations (the app's "message in
#                          the database" check for DESTROY_MESSAGE), newest last, capped
#
# Operations (mergeOneOperation 0x101f3ac14, dispatch 0x101f3b708):
#   full sync              SyncType 8 recounts every chat exactly (MacFullSync._step_8); seed_unread
#                          is only the fallback for chats it did not get
#   26 RECEIVE_MESSAGE      mergeRecvMessage 0x101f3c0e8: +1 (0x101f3ccf4; the first one sets 1,
#                           0x101f3ccbc) unless the message is not counted (count_message), is
#                           old (revision <= lastReceivedOpRev, createdTime < last, id <= last
#                           message id: 0x101f3c660 / 0x101f3c80c / 0x101f3c914) or was
#                           already counted (0x101f43038)
#   25 SEND_MESSAGE         last message only (no count change)
#   40 SEND_CHAT_CHECKED    mergeSendChatChecked 0x101f3f1a4: id = param2 (0x102e40b6c); an id
#                           older than checkedId is ignored (0x101f3f2f0); else reset to 0
#                           (resetFlag, counters 0: 0x101f3f490–0x101f3f4b0)
#   64 / 65 DESTROY_MESSAGE / NOTIFIED_DESTROY_MESSAGE   mergeDestroyMessageOpType 0x101f3f764:
#                           message id = param2; -1 when id > checkedId and the message is known
#                           (0x101f3fa80 / 0x101f3fb20 / 0x101f3fbe4), not for an op marked
#                           "_handled" (0x102e40d24, internal: never set here)
#   23, 41, 126, 127, 131   (LEAVE_ROOM, SEND_CHAT_REMOVED, NOTIFIED_CANCEL_CHAT_INVITATION,
#                           DELETE_SELF_FROM_CHAT, REJECT_CHAT_INVITATION) processSaveEventMessage
#                           0x101f409f4: resetFlag → 0
# The chat of an operation: a message's chat (to, or from for a 1:1 message), else param1 (how
# the app groups non-message operations by chat was not traced: 部分確認).

UNREAD_IDS_MAX = 500
UNREAD_RESET_OPS = (23, 41, 126, 127, 131)


def _int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _sv(v) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return "" if v is None else str(v)


def count_message(m: dict, my_mid: str) -> bool:
    """Whether a message counts as unread (MessageSyncRequest 0x1024c58a4–0x1024c5978, the same
    checks in mergeRecvMessage): not mine (0x101d18060), not unsent (contentMetadata "UNSENT",
    0x101ce6fbc), not contentType 18 CHATEVENT (0x101ce5960), not a call message (contentType 6)
    whose GC_EVT_TYPE is "E", or that has no GC_EVT_TYPE and RESULT "NORMAL" (0x101d270a4).
    mergeRecvMessage's internal checks need nothing here: "type" is 1 for every message made
    from a Thrift Message (setter 0x101d1fd88; 3 only for the app's unsent placeholder, 4–6 for
    local items) and "syncType" is set only by MessageSyncRequest on fetched messages
    (0x101d273b0, sole caller 0x1024c58e8), never on an operation's message."""
    if not m or _sv(m.get("from")) == my_mid:
        return False
    meta = {_sv(k): _sv(v) for k, v in (m.get("contentMetadata") or {}).items()}
    if meta.get("UNSENT", "").strip().lower() in ("true", "1"):
        return False
    ct = _int(m.get("contentType"))
    if ct == 18:
        return False
    if ct == 6:
        gc = meta.get("GC_EVT_TYPE", "")
        if (gc == "E") if gc else (meta.get("RESULT", "") == "NORMAL"):
            return False
    return True


def message_chat(m: dict) -> str:
    """The chat of a message: `to` for a group / room (toType 1, 2), else `from` (1:1); for a
    message of mine to a user, `to`."""
    to, frm = _sv(m.get("to")), _sv(m.get("from"))
    if _int(m.get("toType")) in (1, 2) or to[:1] in ("c", "C", "r", "R"):
        return to
    return frm or to


def _newer(a, b) -> bool:
    """Message id a > b (numeric ids; a missing b counts as older)."""
    if b in (None, ""):
        return True
    return _int(a, -1) > _int(b, -1)


def apply_unread_ops(data: dict, ops: list[dict], my_mid: str) -> bool:
    """Apply operations to data["unread"] as ChatMergeTask does; returns whether it changed."""
    unread = data.setdefault("unread", {})
    changed = False
    for op in ops or []:
        t = _int(op.get("type"))
        m = op.get("message") or None
        if t in (25, 26) and m:
            chat = message_chat(m) if _sv(m.get("from")) != my_mid else _sv(m.get("to"))
            if not chat:
                continue
            st = unread.setdefault(chat, {"count": 0, "exact": True})
            mid_, created = _sv(m.get("id")), _int(m.get("createdTime"))
            ids = st.setdefault("ids", [])
            if t == 26:
                rev = _int(op.get("revision"))
                old = (rev and rev <= _int(st.get("lastReceivedOpRev"))) \
                    or (created and created < _int(st.get("lastMessageCreatedTime"))) \
                    or not _newer(mid_, st.get("lastMessageId")) or mid_ in ids
                if old:
                    continue
                if count_message(m, my_mid):
                    st["count"] = _int(st.get("count")) + 1
                if rev:
                    st["lastReceivedOpRev"] = rev
            elif not _newer(mid_, st.get("lastMessageId")):
                continue
            if mid_ and mid_ not in ids:
                ids.append(mid_)
                del ids[:-UNREAD_IDS_MAX]
            st["lastMessageId"], st["lastMessageCreatedTime"] = mid_, created
            st["lastMessage"] = to_json(m)
            changed = True
        elif t == 40:
            chat, checked = _sv(op.get("param1")), _sv(op.get("param2"))
            if not chat:
                continue
            st = unread.setdefault(chat, {"count": 0, "exact": True})
            if checked and st.get("checkedId") and not _newer(checked, st["checkedId"]) \
                    and checked != st["checkedId"]:
                continue                                  # already checked (0x101f3f2f0)
            st.update(count=0, exact=True)
            if checked:
                st["checkedId"] = checked
            changed = True
        elif t in (64, 65):
            chat, msg_id = _sv(op.get("param1")), _sv(op.get("param2"))
            st = unread.get(chat)
            if not st or not msg_id or not st.get("checkedId"):
                continue                                  # empty id / checked id: not counted
            if not _newer(st["checkedId"], msg_id) and msg_id in (st.get("ids") or []) \
                    and _int(st.get("count")) > 0:
                st["count"] = _int(st.get("count")) - 1
                changed = True
        elif t in UNREAD_RESET_OPS:
            chat = _sv(op.get("param1"))
            if chat:
                unread.setdefault(chat, {})
                unread[chat].update(count=0, exact=True)
                changed = True
    return changed


def seed_unread(data: dict, boxes: list[dict], my_mid: str) -> None:
    """After a full sync chat list (getMessageBoxes, one last message per chat, no unread counts):
    keep a chat's counter when operations already saw its last message or a newer one (the app
    leaves unreadCount of an existing chat as it is, 0x1023a58f0 "update old chat"); else apply
    MessageSyncRequest's rule (a counted message newer than lastSeenMessageId, 0x1024c5994) to
    the one last message there is: newest message read → 0 (exact); a counted message newer
    than lastSeenMessageId → at least 1 (exact False: the app's SyncType 8 fetches the earlier
    ones with getPreviousMessages, which is not sent here); otherwise 0, not exact. No
    lastSeenMessageId in the box → counter left as it is (unknown)."""
    unread = data.setdefault("unread", {})
    for b in boxes or []:
        chat = _sv(b.get("id"))
        if not chat:
            continue
        last = (b.get("lastMessages") or [None])[0] or None
        seen = b.get("lastSeenMessageId")
        st = unread.get(chat) or {}
        last_id = _sv((last or {}).get("id"))
        if st and last_id and st.get("lastMessageId") and not _newer(last_id, st["lastMessageId"]):
            continue                                      # operations saw this message (or newer)
        if seen in (None, ""):
            continue
        seen = _sv(seen)
        new = {"checkedId": seen, "ids": list(st.get("ids") or [])}
        if last:
            new.update(lastMessageId=last_id, lastMessageCreatedTime=_int(last.get("createdTime")))
            new["lastReceivedOpRev"] = _int(st.get("lastReceivedOpRev"))
        if not last or not _newer(last_id, seen):
            new.update(count=0, exact=True)
        elif count_message(last, my_mid):
            new.update(count=1, exact=False)
        else:
            new.update(count=0, exact=False)
        unread[chat] = new
