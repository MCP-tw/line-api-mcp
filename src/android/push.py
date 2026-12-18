"""
LINE for Android 26.19.0: the push stream session, the Talk sync loop inside it and what the app
does with the answers (evidence: line-api-research/scratchpad/android/AUDIT_FULLSYNC_PUSH.md).
Codecs live in push_codec.py, the local state in local_db.py.

On (ENABLED); it opens only in AndroidClient.listen() / iter_messages(), which the MCP server runs in
the background (events.py). Offline tests: tests/test_android_push_offline.py (fake connection).

Session (streaming.h$e / j / k, cb0.*):
  connect   POST https://<legy>/PUSH/1/subs?m=932, HTTP/2 duplex, response headers within 3 s,
            anything but 200 → close; then Status(foreground, ping_cycle 30).
  pings     server Ping ACK_REQUIRED → Ping ACK; no ping activity for ping_cycle s + 15 s → own
            Ping ACK_REQUIRED; no ACK within 15 s → close (cb0.y / cb0.w).
  push      ACK_REQUIRED → Push ACK; service 6 JSON retry-after ≥ 0 → close, reconnect after it.
  reconnect IOException / non-200: 1.5 s (h$e.a(): c.a(1500, z)); normal end: retry-after or 0;
            the app retries without limit, we stop after max_reconnects (ours).

Talk sync loop (gk8.g.f / g / d):
  1. a stored, unfinished full sync (sh2.e.b: pending categories and local < next_local_revision)
     runs before any sync (fullsync.py).
  2. sync(SyncRequest{1 local revision (gk8.a.b()), 2 100, 3 globalRevision, 4 individualRevision,
     5 INITIALIZATION / OTHER only when a sh2.b flag is set, 6 last_result map}); last_result is
     cleared after the call.
  3. operationResponse: every operation with revision > local is processed (jk8.u1.c; older ones
     are INVALID_OPERATION and skipped) and the local revision is set to its revision afterwards,
     also when processing failed (u1.c: aVar.c(db, j, false) after b()); then individualEvents /
     globalEvents lastRevision are stored (gk8.g.d). Next sync immediately.
     fullSyncResponse: sh2.e.d(local, nextRevision, reasons, all 18 categories) — stored, then
     FullSyncRequired. partialFullSyncResponse: sh2.e.d(local, local, {}, its categories) — same.
  4. TalkException 119 (MUST_REFRESH_V3_TOKEN): token refresh, reconnect without delay (gk8.g$b).

Operations: this client covers only what the MCP tools read, so OperationProcessor.HANDLERS keeps
the handlers for messages, chats, contacts, groups, rooms, profile and read state (unsend, chat
removed / hidden, edits, read counts, groups, rooms, contacts, own profile, E2EE_ENABLE via 36,
failed delivery 142, failed send 54 against INFLIGHT_SENDS, lifetime key backup check 153,
reactions 139 / 140, 45, 59; AUDIT_FULLSYNC_PUSH §23–§25, §29). Operations that only feed other
features (announcements 30, recommendation 8, extended profile 82, GSS 118, birthday calendar
134 / 135, channel 53, chat apps 94–98, scheduled messages 163–168, notification settings in 49) are
not handled: no request, the revision still advances. globalEvents / individualEvents are stored
(UniversalEvents) but no job runs. The core three:
  RECEIVE_MESSAGE (26, kk8.c3)   sender contact local-first, missing → getContactsV3(syncReason 3);
                                 decrypt (lh8.k.d → h0.g, keys local-first); chat_history row;
                                 chat.message_count + 1 (ke8.z0 → am3.s1); last message.
  SEND_MESSAGE (25, kk8.e4)      own message from this or another device: chat_history row,
                                 last message, no unread change.
  SEND_CHAT_CHECKED (40, kk8.n3) param1 chat, param2 message id: clearUnreadCount (am3.l0) and
                                 read_up (am3.f0); no request.
"""

from __future__ import annotations

import json
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

from ..native import structs as ST
from . import push_codec as P
from .local_db import FULL_SYNC_CATEGORIES, AndroidLocalDB, chat_id_of

ENABLED = True
OFF_REASON = ("the push stream is switched off (push.ENABLED = False); it opens only when listen() / "
              "iter_messages() is called. See AUDIT_FULLSYNC_PUSH.md.")

OP_SEND_MESSAGE, OP_RECEIVE_MESSAGE, OP_SEND_CHAT_CHECKED = 25, 26, 40
OP_REGISTER_E2EE_PUBLICKEY = 72              # on a tablet: forced logout + data wipe (kk8.g3)
SYNC_REASON_OPERATION = 3                    # jn3.a.TALK_OPERATION → nh.OPERATION
SYNC_REASON_UNKNOWN = 1                      # jn3.a.UNSURE → nh.UNKNOWN
FULL_SYNC_REASON_INITIALIZATION, FULL_SYNC_REASON_OTHER = 1, 0     # jm8.ba (sh2.c)
MUST_REFRESH_V3_TOKEN = 119
OP_RETRY_BASE_MS, OP_RETRY_MAX_MS = 5000, 30000                     # jk8.u1.d: 5000 * 1.5^n, ≤ 30 s
# jm8.da (sh2.s.a.a): fullSyncResponse reasons → trigger_reasons names
TRIGGER_REASONS = {0: "unknown", 1: "revision_gap_client", 2: "revision_gap_server", 3: "operation_expired",
                   4: "revision_hole", 5: "force_triggered"}


# PartialFullSyncResponse map keys (jm8.ke) → full sync categories: gk8.c maps them to sh2.w,
# whose getFullSyncCategorySet() is (jd6 sh2/w.java:12-20); CONFIGURATIONS (3) and EE (6) map to
# nothing (gk8.c cases 4 / 7 → null)
PARTIAL_CATEGORIES = {
    0: set(FULL_SYNC_CATEGORIES),
    1: {"profile", "extended_profile"}, 2: {"settings", "general_storage_settings"}, 3: set(),
    4: {"contact"}, 5: {"group"}, 6: set(), 7: {"message", "announcement", "chat_room_bgm", "read_count"},
    8: {"multi_profile"}, 9: {"message_request_box"}, 10: {"scheduled_message"}}


class FullSyncRequired(RuntimeError):
    def __init__(self, info: dict):
        self.info = info
        super().__init__("the server asked for a full sync (categories: " + ", ".join(info.get("categories") or [])
                         + "), which is not implemented for LINE for Android: the stream stops here. "
                         + "Stored in android_local.db (full_sync).")


class PushError(RuntimeError):
    def __init__(self, message: str, *, io: bool = False, status: int | None = None):
        super().__init__(message)
        self.io, self.status = io, status


class ForcedLogout(RuntimeError):
    """kk8.g3 on a SECONDARY device: cg5.d.b(null) → cg5.e.b → LoginLogoutUtils.maybeForceLogout →
    cg5.b.a(): ActivityManager.clearApplicationUserData() — every local file of the app is
    deleted, no server call (jd13 kk8/g3.java:116-119, jd10 cg5/e.java:34-45, jd13 cg5/b.java)."""


class FullSyncFailed(PushError):
    def __init__(self, results: dict):
        super().__init__(f"full sync failed: {results}")
        self.results = results


# ── connection ──

class H2PushConnection:
    """One HTTP/2 duplex request on its own TLS connection (httpx cannot stream a request body
    while reading the response). Not compared with OkHttp's SETTINGS / header order."""

    def __init__(self, url: str, headers: dict, header_timeout: float = P.RESPONSE_HEADER_TIMEOUT_MS / 1000,
                 sock=None):
        import h2.config
        import h2.connection
        import h2.events
        self._events = h2.events
        u = urlsplit(url)
        host, port = u.hostname, u.port or 443
        if sock is not None:                          # tests: an already connected stand-in
            self.sock = sock
        else:
            ctx = ssl.create_default_context()
            ctx.set_alpn_protocols(["h2"])
            raw = socket.create_connection((host, port), timeout=10)
            self.sock = ctx.wrap_socket(raw, server_hostname=host)
        if self.sock.selected_alpn_protocol() != "h2":
            self.sock.close()
            raise PushError("server did not negotiate HTTP/2", io=True)
        import h2.settings
        from . import okhttp_h2 as OK
        self.conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=True,
                                                                                header_encoding="utf-8"))
        # OkHttp 5.5.1 (okhttp_h2.py): SETTINGS {INITIAL_WINDOW_SIZE: 16777216} only, then a
        # connection WINDOW_UPDATE of 16711681; its HPACK rules for the header block
        self.conn.local_settings = h2.settings.Settings(
            client=True, initial_values={h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: OK.INITIAL_WINDOW_SIZE})
        self.conn.encoder = OK.OkHttpHpackEncoder()
        self.conn.initiate_connection()
        self.conn.data_to_send()                      # h2's own SETTINGS (all defaults) is not sent
        self.conn.increment_flow_control_window(OK.INITIAL_WINDOW_SIZE - OK.DEFAULT_WINDOW)
        window = self.conn.data_to_send()
        assert window == OK.window_update()
        self.sock.sendall(OK.preface_settings() + window)
        self.sid = self.conn.get_next_available_stream_id()
        path = u.path + ("?" + u.query if u.query else "")
        hdrs = request_header_list(host, path, headers)
        self.conn.send_headers(self.sid, hdrs, end_stream=False)
        self._flush()
        self.buf = bytearray()
        self.closed = False
        self.status = None
        deadline = time.monotonic() + header_timeout
        while self.status is None:
            left = deadline - time.monotonic()
            if left <= 0:
                self.close()
                raise PushError("no response headers within 3 s", io=True)
            self._pump(left)
            if self.closed and self.status is None:
                raise PushError("stream closed before the response headers", io=True)

    def _flush(self):
        data = self.conn.data_to_send()
        if data:
            self.sock.sendall(data)

    def _pump(self, timeout: float | None) -> None:
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65535)
        except socket.timeout:
            return
        if not data:
            self.closed = True
            return
        for ev in self.conn.receive_data(data):
            if isinstance(ev, self._events.ResponseReceived) and ev.stream_id == self.sid:
                self.status = int(dict(ev.headers).get(":status", "0"))
            elif isinstance(ev, self._events.DataReceived) and ev.stream_id == self.sid:
                self.buf += ev.data
                self.conn.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
            elif isinstance(ev, (self._events.StreamEnded, self._events.StreamReset,
                                 self._events.ConnectionTerminated)):
                self.closed = True
        self._flush()

    def send(self, data: bytes) -> None:
        self.conn.send_data(self.sid, data, end_stream=False)
        self._flush()

    def recv(self, timeout: float | None) -> bytes | None:
        """Bytes received, b"" at the end of the stream, None when nothing came in time."""
        if not self.buf and not self.closed:
            self._pump(timeout)
        if self.buf:
            out = bytes(self.buf)
            self.buf.clear()
            return out
        return b"" if self.closed else None

    def close(self) -> None:
        self.closed = True
        try:
            self.conn.close_connection()
            self._flush()
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def push_headers(client) -> dict:
    """In the order OkHttp sends them: streaming.h$e sets x-line-access (the token, no auth-mode
    tag); the legy interceptor bb0.h$b (jd4 bb0/h.java:111-150) then adds user-agent (a(): only
    when absent), x-line-application, x-lal, x-lpv (c(): set, appended when absent);
    BridgeInterceptor appends content-type (the body's, application/octet-stream: h.p),
    transfer-encoding / host / connection (dropped on HTTP/2) and accept-encoding gzip. No
    content-length (duplex)."""
    d = client.device.headers()
    return {"x-line-access": client.access_token, "user-agent": d["user-agent"],
            "x-line-application": d["x-line-application"], "x-lal": d["x-lal"], "x-lpv": d["x-lpv"],
            "content-type": P.CONTENT_TYPE, "accept-encoding": "gzip"}


def request_header_list(host: str, path: str, headers: dict) -> list[tuple[str, str]]:
    """OkHttp Http2ExchangeCodec: :method, :path, :authority, :scheme, then the headers lower-cased."""
    return ([(":method", "POST"), (":path", path), (":authority", host), (":scheme", "https")]
            + [(k.lower(), v) for k, v in headers.items()])


def push_url(client) -> str:
    return client.device.host.rstrip("/") + P.PUSH_PATH + "?" + urlencode(P.push_query())


# ── operations ──

_BG = None


def _background(fn):
    """jp.naver.line.android.util.x BASEACTIVITY executor: one background worker."""
    global _BG
    if _BG is None:
        from concurrent.futures import ThreadPoolExecutor
        _BG = ThreadPoolExecutor(1)
    return _BG.submit(fn)


def background_negotiation(client, message: dict):
    """lh8.h0.r(nd) (jd13 lh8/h0.java:735-757), for every received / own message before it is
    decrypted: nothing for ORGCONTP / E2EE_INDICATOR_EXEMPT metadata; the chat's stored E2EE state
    (default off) is compared with the message (e2eeVersion 1 / 2): a plain message (not image /
    video / audio / file) in an enabled chat turns the state off locally; an encrypted message in a
    disabled chat starts the negotiation (c0: 1:1 negotiateE2EEPublicKey, group
    getLastE2EEGroupSharedKey / registration) in the background; the message is not held."""
    e2ee = getattr(client, "e2ee", None)
    meta = message.get("contentMetadata") or {}
    if e2ee is None or "ORGCONTP" in meta or "E2EE_INDICATOR_EXEMPT" in meta or not client.mid:
        return None
    chat = message.get("to") if message.get("from") == client.mid else chat_id_of(message, client.mid)
    if not chat:
        return None
    st = e2ee._negotiation.get(chat)
    enabled = bool(st)
    ct = int(message.get("contentType") or 0)
    if enabled and ct not in (st.get("allowedTypes") or []):
        return None
    is_e2ee = str(meta.get("e2eeVersion")) in ("1", "2")
    if (is_e2ee or ct not in (1, 2, 3, 14)) and enabled != is_e2ee:
        if not is_e2ee:
            e2ee.mark_plain(chat)
            return None

        def run():
            if e2ee._negotiation.get(chat):              # c0.run: already enabled
                return
            try:
                e2ee.negotiate(chat, force=True)
            except Exception:                            # noqa: BLE001 — swallowed by c0
                pass
        return _background(run)
    return None


def counts_as_unread(message: dict) -> bool:
    """ke8.z (jd13 ke8/z.java:1190-1240): a received message adds to the chat's count unless it is a
    call (contentType 6) whose RESULT (or voipResult) is NORMAL, or INFO with a GC_EVT_TYPE (or
    voipGcEventType) other than I / S. (The app also skips calls while its call tab is shown,
    ce8.d.c(); there is no tab here. Messages with UNSENT metadata and groups the account is only
    invited to are left out before this.)"""
    if int(message.get("contentType") or 0) != 6:
        return True
    meta = message.get("contentMetadata") or {}
    result = meta.get("RESULT", meta.get("voipResult"))
    if result != "INFO":
        return result != "NORMAL"
    return meta.get("GC_EVT_TYPE", meta.get("voipGcEventType")) in ("I", "S")


# ── the other handlers (jk8.s registry → kk8.*; AUDIT_FULLSYNC_PUSH §23–§26) ──

SEP = "\x1e"                                  # ik8.d: mid lists in param2 / param3
UNSENT_KINDS = ("UNSENT_SILENT", "UNSENT", "UNSENT_NO_MARK")     # ne8.c 38 / 27 / 28


def _mids(value) -> list[str]:
    return [m for m in str(value or "").split(SEP) if m]


def _int(value):
    try:
        return int(str(value).strip(), 10)
    except (TypeError, ValueError):
        return None


class _Handlers:
    """Mixed into OperationProcessor. Each method is one kk8 handler; it returns an event dict for
    listen() or None, and raises for the app's Failure (retried by apply)."""

    # ---- messages ----

    def h_destroy_message(self, op):
        """kk8.c1 / kk8.r (64, 65): param2 server message id, param3 > 0 → SILENT; else the
        configuration isUnsendMessageMarkEnabled (nh5.r.M(), function.unsend.mark…) → UNSENT or
        UNSENT_NO_MARK. Local only (no request)."""
        sid = op.get("param2") or ""
        silent = (_int(op.get("param3")) or 0) > 0
        if silent:
            kind = "UNSENT_SILENT"
        else:
            kind = "UNSENT" if self._unsend_mark_enabled() else "UNSENT_NO_MARK"
        old = self.db.unsend_message(sid, kind) if sid else None
        if old is None:
            return None
        return {"type": "unsend", "chat_id": chat_id_of(old, self.client.mid), "message_id": sid, "kind": kind}

    def _unsend_mark_enabled(self) -> bool:
        """nh5.r.M() (field d) = configuration "function.chatroom.message.unsend.mark" == "Y",
        default false (nh5.p2:71, oh5.a.a, nh5.r(int) defaults); c1 reads it when the handler is
        built (jk8.s at start-up), so it is the configuration of that moment."""
        st = getattr(self.client, "state", None)
        try:
            return bool(st.flag("function.chatroom.message.unsend.mark")) if st is not None else False
        except AttributeError:
            return False

    def h_chat_removed(self, op):
        """kk8.r3 (41): param1 chat. A stored chat that is not a room → am3.e: history and chat row
        deleted; otherwise (room, or no row) → ke8.z.i: history deleted, the row zeroed. No request."""
        chat = op.get("param1")
        if not chat:
            return None
        row = self.db.chat(chat)
        if row is not None and chat[:1].lower() != "r":
            self.db.delete_chat(chat)
        else:
            self.db.clear_chat_history(chat)
        return {"type": "chat_removed", "chat_id": chat}

    def h_remove_all_messages(self, op):
        """kk8.j3 (46) → ke8.z.f: every message deleted, every chat zeroed. No request."""
        self.db.remove_all_messages()
        return {"type": "all_messages_removed"}

    def h_notified_read(self, op):
        """kk8.b2 (55): param1 chat, param2 reader, param3 message id → queued READ entry
        (ij8.b.c), written by flush_read_counts after the handler."""
        chat, member, mid_id = op.get("param1"), op.get("param2"), _int(op.get("param3"))
        if not chat or not member or mid_id is None:
            return None
        self.read_queue.append((2, int(op.get("createdTime") or 0), chat, member, mid_id))
        return {"type": "read_by", "chat_id": chat, "member": member, "message_id": str(mid_id)}

    def h_chat_hidden(self, op):
        """kk8.o3 → p3 (137): param1 chat, param2 message id, param3 "0" / "1". Nothing when a newer
        message is stored (o3.a.a); else is_archived = flag (am3.o1, only on change). The app's
        setChatHiddenStatus is not called for a received op (ke8.i1, z2 = false)."""
        chat, flag, msg = op.get("param1"), op.get("param3"), _int(op.get("param2"))
        if not chat or flag not in ("0", "1") or msg is None:
            return None
        if self.db.latest_server_id(chat) > msg:
            return None
        if self.db.set_archived(chat, flag == "1"):
            return {"type": "chat_hidden", "chat_id": chat, "hidden": flag == "1"}
        return None

    def _edit(self, msg: dict):
        """ae2.i / ae2.g: the stored row by server id; skipped when the new UPDATED_TIME is older
        than the stored one; decrypted (lh8.k.b / d); text replaced, metadata = stored ∪
        {IS_EDITED_MESSAGE, UPDATED_TIME}; the chat's last message recomputed (ae2.a.b)."""
        sid = str(msg.get("id") or "")
        old = self.db.message(sid) if sid else None
        if old is None:
            return None
        meta_new = msg.get("contentMetadata") or {}
        meta_old = old.get("contentMetadata") or {}
        if (_int(meta_new.get("UPDATED_TIME")) or 0) < (_int(meta_old.get("UPDATED_TIME")) or 0):
            return None
        dec = self._decrypt(msg)
        merged = dict(meta_old)
        for k in ("IS_EDITED_MESSAGE", "UPDATED_TIME"):
            if k in meta_new:
                merged[k] = meta_new[k]
        new = {**old, "text": dec.get("text"), "contentMetadata": merged}
        if dec.get("_e2eeError"):
            new["_e2eeError"] = dec["_e2eeError"]
        self.db.replace_message(sid, new, recompute_last=True)
        return {"type": "edit", "chat_id": chat_id_of(new, self.client.mid), "message_id": sid, "message": new}

    def h_edit_message(self, op):
        """kk8.v (158): only the account's own messages."""
        msg = op.get("message") or {}
        return self._edit(msg) if msg.get("from") == self.client.mid else None

    def h_notified_edit_message(self, op):
        """kk8.i1 (159): skipped when 1:1 and not addressed to the account."""
        msg = op.get("message") or {}
        if int(msg.get("toType") or 0) == 0 and msg.get("to") != self.client.mid:
            return None
        return self._edit(msg)

    def h_update_message(self, op):
        """kk8.t2 (99): the stored parameter merged with the message's contentMetadata (r2.e)."""
        msg = op.get("message") or {}
        sid = str(msg.get("id") or "")
        old = self.db.message(sid) if sid else None
        if old is None:
            return None
        meta = {**(old.get("contentMetadata") or {}), **(msg.get("contentMetadata") or {})}
        self.db.replace_message(sid, {**old, "contentMetadata": meta})
        return {"type": "message_updated", "message_id": sid}

    def h_chat_meta_sync_all(self, op):
        """kk8.i → xm3.w0 (138): getChats {1 {1 every stored group, 2 false, 3 false}, 2 3} in chunks
        of limit.sync.groups (adaptive, zm3.b → bulk_one_retry); per returned chat ym3.i.A(c.e):
        groups.invitation_enabled = (Chat.type == GROUP), is_auto_name = GroupExtra.autoName (8),
        is_penalized = GroupExtra.penalized (9) (jd7 xm3/w0.java:107-129, ym3/i.java:570-572)."""
        from ..native.transport import _s
        from .fullsync import bulk_one_retry, talk_limit
        local = self.client.local
        groups = [g for g, v in local.section("groups").items() if v]

        def chunk_call(chunk):
            res = self.client.call("getChats", [[12, 1, [[15, 1, [11, chunk]], [2, 2, False], [2, 3, False]]],
                                                [8, 2, SYNC_REASON_OPERATION]]) or {}
            for raw in res.get(1) or []:
                if not isinstance(raw, dict):
                    continue
                gid = _s(raw.get(2))
                g = local.section("groups").get(gid)
                if not isinstance(g, dict):
                    continue                     # ym3.i.A updates existing rows only
                ex = ((raw.get(8) or {}).get(1) or {}) if isinstance(raw.get(8), dict) else {}
                local.put("groups", gid, {**g, "_invitationEnabled": raw.get(1, 0) == 0,
                                          "_autoName": bool(ex.get(8)), "_penalized": bool(ex.get(9))})
        bulk_one_retry(self.client, "getChats", groups, chunk_call, talk_limit)
        return None

    def h_chat_bgm(self, op):
        """kk8.s4 (100) / kk8.o2 (101): the chat made to exist first — user → yl3.e.i0 (local 1:1
        chat), room → syncUnknownRoom (getRoomsV2 when not stored), group → createChatIfNotExists;
        the BGM itself is stored by ke8.x2 (not kept here: no feature reads it)."""
        chat = op.get("param1")
        if not chat:
            return None
        if chat[:1].lower() == "r":
            from .fullsync import sync_rooms
            if self.db.chat(chat) is None:
                sync_rooms(self.client, self.db, [chat], SYNC_REASON_OPERATION)
        else:
            self.db.create_chat_if_missing(chat, int(op.get("createdTime") or 0))
        return None

    # ---- groups (chat ops 120–133; the legacy 9–19 / 31–35 have no handler) ----

    def _group(self, chat):
        g = self.client.local.section("groups").get(chat)
        return g if isinstance(g, dict) else None

    def _delete_group(self, chat, related: bool):
        """xm3.k (groups + membership); related: deleteGroupRelatedData = ke8.z.h deleteChat."""
        self.client.local.put("groups", chat, None)
        if related:
            self.db.delete_chat(chat)

    def _remove_members(self, chat, mids, related: bool) -> bool:
        """yl3.f$c.c → xm3.l: self among them → the group is deleted (and its chat when related);
        otherwise their membership rows (members and invitees) are deleted."""
        if self.client.mid in mids:
            self._delete_group(chat, related)
            return True
        g = self._group(chat)
        if g is not None:
            g = json.loads(json.dumps(g))
            ex = ((g.get("extra") or {}).get("groupExtra") or {})
            for key in ("memberMids", "inviteeMids"):
                if isinstance(ex.get(key), dict):
                    for m in mids:
                        ex[key].pop(m, None)
            self.client.local.put("groups", chat, g)
        return False

    def _add_members(self, chat, mids, is_member: bool, created: int):
        """yl3.f$c.i → xm3.h1: contact.c.C(mids, TALK_OPERATION) first (a failure is the handler's
        failure), then membership rows — only when the group is stored."""
        from .fullsync import missing_contacts
        missing_contacts(self.client, mids, SYNC_REASON_OPERATION)
        g = self._group(chat)
        if g is None:
            return
        g = json.loads(json.dumps(g))
        ex = g.setdefault("extra", {}).setdefault("groupExtra", {})
        dst = ex.setdefault("memberMids" if is_member else "inviteeMids", {})
        for m in mids:
            dst.setdefault(m, created)
            if is_member and isinstance(ex.get("inviteeMids"), dict):
                ex["inviteeMids"].pop(m, None)
        if is_member and self.client.mid in mids:
            g["_membership"] = "MEMBER"
        self.client.local.put("groups", chat, g)

    def _mrb_remove(self, chat):
        """yl3.f$c.a → am3.o0: DELETE FROM message_request_box WHERE chat_id = ?."""
        box = self.client.local.section("messageRequestBox").get("chatIds") or []
        if chat in box:
            self.client.local.put("messageRequestBox", "chatIds", [c for c in box if c != chat])

    def _sync_group(self, chat, inviter=None) -> str:
        from .fullsync import sync_group_op
        return sync_group_op(self.client, chat, SYNC_REASON_OPERATION, inviter)

    def h_group_sync(self, op):
        """kk8.j (120), kk8.r4 (121), kk8.n2 (122): param1 chat only (the changed-attribute param is
        not read): syncGroup — getChats {[chat], true, true} (3), missing member contacts, the whole
        group rewritten (name, picture, members, invitees, favorite, notificationDisabled)."""
        chat = op.get("param1")
        if not chat:
            return None
        r = self._sync_group(chat)
        return {"type": "group", "chat_id": chat, "result": r}

    def h_invite_into_chat(self, op):
        """kk8.z (123): param1 chat, param2 invitees → contacts, invitee rows."""
        chat, mids = op.get("param1"), _mids(op.get("param2"))
        if not chat or not mids:
            return None
        self._add_members(chat, mids, False, int(op.get("createdTime") or 0))
        return {"type": "group_invite", "chat_id": chat, "mids": mids}

    def h_notified_invite_into_chat(self, op):
        """kk8.r1 (124): param1 chat, param2 inviter, param3 invitees. syncGroup (with the inviter as
        creator when the account is invited); stored → createChatIfNotExists(chat, createdTime);
        invited → the inviter's contact local-first (J0, getContactsV3 3 when missing). The
        localized system message and the notification are not reproduced."""
        chat, inviter, mids = op.get("param1"), op.get("param2"), _mids(op.get("param3"))
        if not chat or not inviter or not mids:
            return None
        me_invited = self.client.mid in mids
        r = self._sync_group(chat, inviter if me_invited else None)
        if r == "deleted":
            return None
        self.db.create_chat_if_missing(chat, int(op.get("createdTime") or 0))
        g = self._group(chat)
        if g is not None and g.get("_membership") == "INVITED":
            from .fullsync import missing_contacts
            missing_contacts(self.client, [inviter], SYNC_REASON_OPERATION)
        return {"type": "group_invited" if me_invited else "group_invite", "chat_id": chat, "inviter": inviter,
                "mids": mids}

    def h_cancel_chat_invitation(self, op):
        """kk8.g (125): param1 chat, param2 mids → c(chat, mids, true). No request."""
        chat, mids = op.get("param1"), _mids(op.get("param2"))
        if not chat or not mids:
            return None
        self._remove_members(chat, mids, True)
        return {"type": "group_invitation_cancelled", "chat_id": chat, "mids": mids}

    def h_notified_cancel_chat_invitation(self, op):
        """kk8.q0 (126): param1 chat, param3 mids; the chat data goes too only when the chat has no
        stored message (r1.g(chat).h == -1)."""
        chat, mids = op.get("param1"), _mids(op.get("param3"))
        if not chat or not mids:
            return None
        self._remove_members(chat, mids, not self.db.messages(chat, limit=1))
        return {"type": "group_invitation_cancelled", "chat_id": chat, "mids": mids}

    def h_delete_self_from_chat(self, op):
        """kk8.q (127) / kk8.i3 (131): the group and its chat deleted, the message request box row too."""
        chat = op.get("param1")
        if not chat:
            return None
        self._delete_group(chat, True)
        self._mrb_remove(chat)
        return {"type": "group_left", "chat_id": chat}

    def h_notified_delete_self_from_chat(self, op):
        """kk8.b1 (128): param1 chat, param2 the member who left → c(chat, {mid}, true)."""
        chat, mid = op.get("param1"), op.get("param2")
        if not chat or not mid:
            return None
        self._remove_members(chat, [mid], True)
        return {"type": "group_member_left", "chat_id": chat, "mid": mid}

    def h_accept_chat_invitation(self, op):
        """kk8.a (129): syncGroup; then, as a member, createChatIfNotExists(chat, group createdTime)."""
        chat = op.get("param1")
        if not chat:
            return None
        if self._sync_group(chat) == "deleted":
            return None
        g = self._group(chat)
        if g is None:
            return None
        if g.get("_membership") == "MEMBER":
            self.db.create_chat_if_missing(chat, int(g.get("createdTime") or 0))
        return {"type": "group_joined", "chat_id": chat}

    def h_notified_accept_chat_invitation(self, op):
        """kk8.p0 (130): param2 the member who accepted → contacts + member row (the result is ignored);
        account a member of the stored group → createChatIfNotExists(chat, createdTime)."""
        chat, mid = op.get("param1"), op.get("param2")
        if not chat or not mid:
            return None
        try:
            self._add_members(chat, [mid], True, int(op.get("createdTime") or 0))
        except Exception:                                  # noqa: BLE001 — p0 ignores the result
            pass
        g = self._group(chat)
        if g is not None and g.get("_membership") == "MEMBER":
            self.db.create_chat_if_missing(chat, int(op.get("createdTime") or 0))
        return {"type": "group_member_joined", "chat_id": chat, "mid": mid}

    def h_delete_other_from_chat(self, op, field="param2"):
        """kk8.n (132: param2) / kk8.a1 (133: param3): c(chat, mids, false) — the chat stays."""
        chat, mids = op.get("param1"), _mids(op.get(field))
        if not chat or not mids:
            return None
        self._remove_members(chat, mids, False)
        return {"type": "group_member_removed", "chat_id": chat, "mids": mids}

    def h_notified_delete_other_from_chat(self, op):
        return self.h_delete_other_from_chat(op, "param3")

    def h_notified_join_chat(self, op):
        """kk8.t1 (60): param1 chat, param2 member, param3 join time: the chat's media flow cache
        (ObsFlowCache, y41.a) deleted, a JOIN read-count entry queued (ij8.b.b)."""
        chat, mid, at = op.get("param1"), op.get("param2"), _int(op.get("param3"))
        if not chat or not mid or at is None:
            return None
        self._drop_flow(chat)
        self.read_queue.append((1, int(op.get("createdTime") or 0), chat, mid, at))
        return None

    def h_notified_leave_chat(self, op):
        """kk8.u1 (61): the chat's media flow cache deleted."""
        chat = op.get("param1")
        if chat:
            self._drop_flow(chat)
        return None

    def _drop_flow(self, chat):
        st = getattr(self.client, "state", None)
        if st is not None and hasattr(st, "delete_media_flow"):
            st.delete_media_flow(chat)

    # ---- rooms ----

    def _store_room(self, room: dict, created=None):
        from ..native.transport import _s
        rid = _s(room.get(1))
        self.client.local.put("rooms", rid, {"mid": rid, "memberMids": [_s(m) for m in (room.get(40) or [])],
                                             "notificationDisabled": bool(room.get(31))})
        self.db.create_chat_if_missing(rid, created)

    def h_create_room(self, op):
        """kk8.l (20): getRoomsV2 {2 [room]} (no syncReason); INVALID_MID / NOT_A_MEMBER → nothing;
        the room's chat row and members stored (dm3.y). No contact request."""
        from .fullsync import get_room
        room = op.get("param1")
        if not room:
            return None
        r = get_room(self.client, room)
        if r is not None:
            self._store_room(r, int(op.get("createdTime") or 0))
        return None

    def h_invite_into_room(self, op):
        """kk8.a0 (21): param2 invitees → J0 (local-first contacts, getContactsV3 3), members added."""
        from .fullsync import missing_contacts
        room, mids = op.get("param1"), _mids(op.get("param2"))
        if not room or not mids:
            return None
        missing_contacts(self.client, mids, SYNC_REASON_OPERATION)
        rec = self.client.local.section("rooms").get(room)
        if isinstance(rec, dict):
            rec = {**rec, "memberMids": list(dict.fromkeys((rec.get("memberMids") or []) + mids))}
            self.client.local.put("rooms", room, rec)
        return None

    def h_room_sync(self, op):
        """kk8.s1 (22): syncRooms (am3.c0: getRoomsV2, the members' missing contacts) with
        syncReason 3."""
        from .fullsync import sync_rooms
        room = op.get("param1")
        if not room or not op.get("param2") or not op.get("param3"):
            return None
        sync_rooms(self.client, self.db, [room], SYNC_REASON_OPERATION)
        return None

    def h_leave_room(self, op):
        """kk8.b0 (23, received): the room's chat and history deleted (ke8.z.h). No request."""
        room = op.get("param1")
        if room:
            self.db.delete_chat(room)
            self.client.local.put("rooms", room, None)
        return None

    def h_notified_leave_room(self, op):
        """kk8.v1 (24): param2 the member → contact.c.C (missing contact), media flow cache dropped,
        the member removed (am3.p0)."""
        from .fullsync import missing_contacts
        room, mid = op.get("param1"), op.get("param2")
        if not room or not mid:
            return None
        missing_contacts(self.client, [mid], SYNC_REASON_OPERATION)
        self._drop_flow(room)
        rec = self.client.local.section("rooms").get(room)
        if isinstance(rec, dict):
            self.client.local.put("rooms", room, {**rec, "memberMids": [m for m in rec.get("memberMids") or []
                                                                         if m != mid]})
        return None

    def h_update_room(self, op):
        """kk8.f5 (80): param2 attribute bits; only NOTIFICATION_SETTING (1) → syncRooms (3)."""
        from .fullsync import sync_rooms
        room, bits = op.get("param1"), _int(op.get("param2"))
        if not room or bits is None or not bits & 1:
            return None
        sync_rooms(self.client, self.db, [room], SYNC_REASON_OPERATION)
        return None

    # ---- message request box ----

    def h_message_request_box(self, op):
        """kk8.y4 (155) / kk8.u2 (156): int(param2) > 0 → message_request_box row for param1
        (am3.f1), else removed (am3.o0). No request."""
        chat, n = op.get("param1"), _int(op.get("param2"))
        if not chat:
            return None
        box = list(self.client.local.section("messageRequestBox").get("chatIds") or [])
        if n is not None and n > 0:
            if chat not in box:
                box.append(chat)
            self.client.local.put("messageRequestBox", "chatIds", box)
        else:
            self._mrb_remove(chat)
        return None

    # ---- SEND_REACTION 139 (kk8.n4) / NOTIFIED_SEND_REACTION 140 (kk8.l2) ----

    def _reaction(self, op, reactor: str | None):
        """ok8.b.a.a(createdTime, param2 JSON, reactor) (jd13 ok8/b.java): param2 empty or not JSON,
        or no "chatMid" (getString) → null; "curr".predefinedReactionType 2..7 (jm8.se → ke8.i3 →
        on3.f$b$a) → a predefined reaction; else "curr" present → paid, its org.json toString();
        no "curr" → removal (g == null). param1 → toLongOrNull. Every null throws (hs8.i.a →
        IllegalArgumentException), so the operation fails. Then yl3.f.c.j → ke8.y2: nothing when
        the message id is -1 or 0 (ne8.b$a.a); on3.a.b → me8.a1.a INSERT OR REPLACE (server
        message id, reactor, chatMid, createdTime, type); on3.a.a → DELETE (server message id,
        reactor). No request."""
        raw = op.get("param2")
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        chat = data.get("chatMid") if isinstance(data, dict) else None
        if not isinstance(chat, str):
            raise ValueError("This should not be null by server protocol.")   # ok8.b → null
        try:
            sid = int(str(op.get("param1")))
        except (TypeError, ValueError):
            raise ValueError("This should not be null by server protocol.")
        if sid in (-1, 0):
            return None
        curr = data.get("curr")
        if not isinstance(curr, dict):
            self.db.delete_reaction(sid, reactor)
            return {"type": "reaction", "chat_id": chat, "message_id": str(sid), "member": reactor,
                    "removed": True}
        from .local_db import PREDEFINED_REACTION
        kind = PREDEFINED_REACTION.get(org_json_opt_int(curr, "predefinedReactionType"))
        custom = None if kind is not None else org_json(curr)
        self.db.put_reaction(sid, reactor, chat, kind or "", custom, int(op.get("createdTime") or 0))
        return {"type": "reaction", "chat_id": chat, "message_id": str(sid), "member": reactor,
                "reaction": kind or "custom", **({"custom": custom} if custom else {})}

    def h_send_reaction(self, op):
        """kk8.n4 (139): the reactor is my profile mid (dw3.b.getProfile().b; none → c(true), no
        change). After the write, be7.a records the reaction as recently used for the reaction
        picker (a UI list; not kept here)."""
        if not self.client.mid:
            return None
        return self._reaction(op, self.client.mid)

    def h_notified_send_reaction(self, op):
        """kk8.l2 (140): the reactor is param3 (null → throws)."""
        reactor = op.get("param3")
        if reactor is None:
            raise ValueError("This should not be null by server protocol.")
        return self._reaction(op, reactor)

    # ---- FAILED_DELIVERY_MESSAGE (kk8.w, jd13 kk8/w.java; bytecode: jadx -m fallback) ----

    def _failed_target_chat_ok(self, chat: str) -> bool:
        """kk8.w @0xe4-0x122 on ChatData = yl3.e.y1(chat) (am3.g0.a): no chat row (null) → go on;
        Single → x() (contactStatus != UNREGISTERED) and not B (contact kind BUDDY: ContactEntryV3
        userType BOT, contact/w.java:214-223); Room → x() (member list not empty); Group → x()
        (memberStatus MEMBER); any other kind → go on."""
        if self.db.chat(chat) is None:
            return True
        local = self.client.local
        p = chat[:1].lower()
        if p == "u":
            if local.section("unregistered").get(chat):
                return False
            c = local.section("contacts").get(chat)
            return not (isinstance(c, dict) and (c.get("capableBuddy") or c.get("contactStatus") == "UNREGISTERED"))
        if p == "r":
            room = local.section("rooms").get(chat)
            return bool(isinstance(room, dict) and room.get("memberMids"))
        if p == "c":
            g = local.section("groups").get(chat)
            return isinstance(g, dict) and g.get("_membership") == "MEMBER"
        return True

    def h_failed_delivery_message(self, op):
        """kk8.w (142). ok8.a(createdTime, param1 chatId, param2 serverMessageId, param3 resendable):
        param1 / param2 blank, createdTime < 0 or param3 not an int → c(false); resendable not "1"
        / "2" → c(false). The stored message r1.j(k.b(param2)) (by server id only); skipped when
        it is not stored (ne8.b.C), when ne8.b.d(myMid) — isNormalMessage and a sender that is
        neither "" nor me, i.e. someone else's message — or when its content data is
        ne8.g.s.h0 (type UNSENT). Content type: resendable "2" and CALL, or one of nk8.f.c (NONE,
        AUDIO, IMAGE, STICKER, VIDEO, FILE, MUSIC, CONTACT, LOCATION, FLEX), else skipped. Then the
        chat check (_failed_target_chat_ok), then nk8.g in one transaction: the message deleted
        (ke8.z.n) and a FAILED copy inserted whose parameters add FAILED_MESSAGE_ID = server id,
        FAILED_MESSAGE_RESENDABLE = param3, FAILED_MESSAGE_CREATED_TIME_MILLIS = the message's
        created time, and for Image / Video / Audio / File content OBSCOPY_ID = server id and
        OBSCOPY_FROM = "LINE"; created time new Date(2999, 12, 31) (ke8.z.a0). The OBS file-cache
        row copy that follows (q41 / s41.g$b) is the app's media cache; we have none. No request."""
        chat_p, sid, p3 = str(op.get("param1") or ""), str(op.get("param2") or ""), str(op.get("param3") or "")
        if not chat_p.strip() or not sid.strip() or int(op.get("createdTime") or 0) < 0:
            return None
        if _int(p3) is None or p3 not in ("1", "2"):
            return None
        row = self.db.row(sid)
        if row is None:
            return None
        kind, ct = row.get("kind"), int(row.get("type") or 0)
        msg = self.db.message(sid) or {}
        try:
            params = json.loads(row.get("parameter") or "null") or {}
        except ValueError:
            params = {}
        sender = row.get("from_mid") or ""
        if sender and sender != self.client.mid and _normal_message(kind, ct, params):
            return None                                   # bVarJ.d(myMid)
        if kind == "UNSENT":                              # ne8.g.s.h0 (me8.u switch case 32)
            return None
        if not ((p3 == "2" and ct == CT_CALL) or ct in FAILED_RESEND_CONTENT_TYPES):
            return None
        if not self._failed_target_chat_ok(row["chat_id"]):
            return None
        params = dict(params)
        params["FAILED_MESSAGE_ID"] = sid
        params["FAILED_MESSAGE_RESENDABLE"] = p3
        params["FAILED_MESSAGE_CREATED_TIME_MILLIS"] = str(int(row.get("created_time") or 0))
        if ct in OBS_CONTENT_TYPES and kind != "UNSENT_SILENT":     # ne8.g.c(): i / v / a / e
            params["OBSCOPY_ID"] = sid
            params["OBSCOPY_FROM"] = "LINE"
        copy = {**msg, "id": None, "from": self.client.mid, "createdTime": FAILED_COPY_CREATED_MS,
                "contentMetadata": params, "_status": "FAILED", "_failedMessageId": sid}
        if not self.db.replace_with_failed(sid, f"failed:{sid}", copy, params, FAILED_COPY_CREATED_MS):
            return None
        return {"type": "message_failed", "chat_id": row["chat_id"], "message_id": sid, "resendable": p3 == "2"}


# nk8.f.c: content types a FAILED copy is made for (p7 values NONE 0, IMAGE 1, VIDEO 2, AUDIO 3,
# STICKER 7, CONTACT 13, FILE 14, LOCATION 15, MUSIC 19, FLEX 22); CALL 6 only when resendable "2"
FAILED_RESEND_CONTENT_TYPES = {0, 1, 2, 3, 7, 13, 14, 15, 19, 22}
CT_CALL = 6
OBS_CONTENT_TYPES = {1, 2, 3, 14}                 # ne8.g.i / v / a / e carry fi1.a (g.c() true)
# ke8.z.a0 = new Date(2999, 12, 31): 4900-01-31 00:00 in the device's time zone
def _failed_copy_created_ms() -> int:
    try:
        return int(datetime(4900, 1, 31).timestamp() * 1000)
    except OSError:                                   # Windows CRT mktime() rejects years > 3000
        offset = datetime.now().astimezone().utcoffset()
        tz = timezone(offset) if offset is not None else timezone.utc
        return int(datetime(4900, 1, 31, tzinfo=tz).timestamp() * 1000)


FAILED_COPY_CREATED_MS = _failed_copy_created_ms()


def _normal_message(kind, content_type: int, params: dict) -> bool:
    """ne8.b.k isNormalMessage (me8.u.b @0x0-0x45): type VOIP → call state (eh8.b.D(): GC_EVT_TYPE,
    else voipGcEventType) != "E" (ENDED); otherwise type in NORMAL_MESSAGE_TYPES (MESSAGE, VOIP,
    STICKER, POSTNOTIFICATION, E2EE_UNDECRYPTED). The type of a stored message comes from its
    content type (ke8.j / ae2.g: CALL → VOIP, STICKER → STICKER, CHATEVENT → CHATEVENT,
    GROUPBOARD / POSTNOTIFICATION → POSTNOTIFICATION, the rest MESSAGE); UNSENT* are not normal."""
    if kind:
        return False
    if content_type == CT_CALL:
        return params.get("GC_EVT_TYPE", params.get("voipGcEventType")) != "E"
    return content_type != 18                     # CHATEVENT


def org_json_opt_int(obj: dict, key: str) -> int:
    """Android org.json JSONObject.optInt: a Number → intValue(); a String → its double value
    (JSON.toInteger); anything else → 0."""
    v = obj.get(key)
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        try:
            return int(float(v))
        except ValueError:
            return 0
    return 0


def _org_json_str(s: str) -> str:
    out = ['"']
    for ch in s:
        if ch in ('"', "\\", "/"):
            out.append("\\" + ch)
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\f":
            out.append("\\f")
        elif ord(ch) <= 0x1F or ch in (" ", " "):
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def org_json(v) -> str:
    """Android org.json toString() (JSONStringer): keys in insertion order, no spaces; strings
    escape " \\ / and control characters (\\uXXXX, U+2028 / U+2029 too); a double that is a whole
    number prints as a long (JSONObject.numberToString)."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    if isinstance(v, str):
        return _org_json_str(v)
    if isinstance(v, dict):
        return "{" + ",".join(_org_json_str(str(k)) + ":" + org_json(x) for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(org_json(x) for x in v) + "]"
    return _org_json_str(str(v))


# ── globalEvents / individualEvents: UniversalEventNotification (dk8.g, dk8.c, hk8.*) ──

# jm8.ob → persistentKey of the 35 global jobs (dk8/a.java:44, hk8.*: dk8.f.a(key, ob))
UEN_GLOBAL = {26: "AGREEMENTS", 42: "HOME_SEASONAL_EFFECT", 55: "AI_FRIENDS", 41: "HOME_SAFETYCHECK",
              37: "HOME_SERVICE_LIST", 27: "INSTANT_NEWS", 10: "CALLRATE", 6: "LEGY_CONNECTION_INFO",
              4: "CHANNEL_INFO_REFRESH", 1: "NOTICE", 57: "PREMIUM_PRODUCT_DEFINITION", 25: "CHAT_APP_SYNC",
              7: "OFFICIAL_ACCOUNT_NEW", 44: "CHATROOM_CONTENT_METADATA_TAG_DRIVEN_EFFECT", 51: "NEWS_ROW_TAB",
              31: "CHATROOM_CONTINUOUS_EFFECT", 23: "NEWSTAB_NEW_INFO", 32: "CHATROOM_KEYWORD_DRIVEN_EFFECT",
              33: "CLEAR_SEARCH_INDEX", 35: "PAY_RULE_UPDATED", 54: "CMS_POPUPMETAS_UPDATED", 36: "SMART_CH",
              56: "COMMERCE_TW_TAB", 11: "CONFIGURATION", 43: "OPENCHAT_MAIN", 58: "DATAMODE", 12: "STICON",
              24: "SUGGEST_DICTIONARIES_V2", 21: "EXTENDED_PROFILE", 47: "FONTMETAS_UPDATED", 15: "USER_SETTINGS",
              59: "GCS_CONSUMABLE_BADGE", 53: "GCS_REFRESH_ALL", 39: "WALLET_TAB_REFRESH", 52: "GCS_REFRESH"}
# jm8.xd bit → persistentKey (= the xd name) of the 7 individual jobs
UEN_INDIVIDUAL = {131072: "HOME_NOTIFICATION_ITEM_EXIST", 16777216: "AI_FRIENDS_EVENT_EXIST",
                  33554432: "CALENDAR_ITEM_EXIST", 128: "OTOGROUP_ITEM_EXIST", 32768: "SMARTCH_UPDATED",
                  67108864: "WALLET_NOTIFICATION_ITEM_EXIST", 256: "GROUPHOME_NEW_ITEM_EXIST"}
def uen_execution_time(event: dict, now_ms: int, rand=None) -> int:
    """gk8.g.d (jd13 gk8/g.java:395-418): min / max from the minutes; maxDelayHardLimit → max =
    max(0, createTimeMillis + max − now); min < max → uniform in [min, max) (kotlin Random
    nextLong); otherwise max. Returns now + delay."""
    import random
    mn = int(event.get("minDelayInMinutes") or 0) * 60000
    mx = int(event.get("maxDelayInMinutes") or 0) * 60000
    if event.get("maxDelayHardLimit"):
        mx = max(0, int(event.get("createTimeMillis") or 0) + mx - now_ms)
    if mn < mx:
        mx = (rand or random.randrange)(mn, mx)
    return now_ms + mx


class UniversalEvents:
    """dk8.g: the sync answer's globalEvents / individualEvents are stored as pending jobs (table
    uen_job) and their revisions advanced, so the next sync request carries them (gk8.g.d). The
    app then runs every job (feature-module refreshes: configuration, settings, home tab, wallet,
    effects, …); this client covers only what the MCP tools use and runs none of them."""

    def __init__(self, client, db, *, clock_ms=None, rand=None):
        self.client, self.db, self.rand = client, db, rand
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    def store(self, raw_response: dict) -> None:
        """gk8.g.d: individualEvents first (revision; listed keys → 0), then globalEvents
        (revision; per known type the execution time)."""
        ind, glob = raw_response.get(4), raw_response.get(3)
        upd = {}
        if isinstance(ind, dict):
            upd["individual_revision"] = int(ind.get(2) or 0)
            for bit in ind.get(1) or []:
                key = UEN_INDIVIDUAL.get(int(bit))
                if key:
                    self.db.put_uen_job(key, 0)
        if isinstance(glob, dict):
            upd["global_revision"] = int(glob.get(2) or 0)
            for t, ev in (glob.get(1) or {}).items():
                key = UEN_GLOBAL.get(int(t))
                if key is None:
                    continue
                ev = ST.struct(ev, "GlobalEvent") or {}
                self.db.put_uen_job(key, uen_execution_time(ev, self.clock_ms(), self.rand))
        if upd:
            self.db.update_sync_state(**upd)


# ── contacts / profile / settings (kk8.b e q4 w4 m2 g2 z4 v2 h3 n5 j1) ──

CONTACT_RETRY_DELAY_S, CONTACT_RETRY_BACKOFF_S = 30, 60      # jm3.j: initial 30 s, EXPONENTIAL 60 s
WORK_MAX_BACKOFF_S = 5 * 3600                                 # WorkManager MAX_BACKOFF_MILLIS
CONTACT_RETRY_KEY, CONTACT_RETRY_DEFAULT = "function.client_internal.contact_sync_retry_count", 10
SETTINGS_SEP = "\x1e"
E2EE_ENABLE_ATTR = 33                                         # jm8.ah E2EE_ENABLE


class ContactRetryWorker:
    """jm3.j: ContactSyncRetryWorker_<mid>, policy REPLACE, initial delay 30 s, network
    CONNECTED, backoff EXPONENTIAL 60 s; the worker (ContactSyncRetryWorker.a) stops when
    runAttemptCount >= function.client_internal.contact_sync_retry_count (o2.t(), default 10;
    negative = no limit) and otherwise runs contact.c.w({mid}, UNSURE): getContactsV3 with
    syncReason 1; success ends it, a failure retries (Result.retry)."""

    def __init__(self, client, sleep=time.sleep, spawn=None):
        self.client, self.sleep = client, sleep
        self.spawn = spawn or self._thread
        self.generation: dict = {}

    @staticmethod
    def _thread(fn):
        import threading
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        return t

    def _cap(self) -> int:
        st = getattr(self.client, "state", None)
        try:
            return int(str(st.current.get(CONTACT_RETRY_KEY, CONTACT_RETRY_DEFAULT)).strip())
        except (AttributeError, ValueError):
            return CONTACT_RETRY_DEFAULT

    def enqueue(self, mid: str) -> None:
        gen = self.generation[mid] = self.generation.get(mid, 0) + 1          # REPLACE

        def run():
            from .fullsync import sync_contacts
            self.sleep(CONTACT_RETRY_DELAY_S)
            attempt = 0
            while self.generation.get(mid) == gen:
                cap = self._cap()
                if cap >= 0 and attempt >= cap:
                    return
                try:
                    sync_contacts(self.client, [mid], SYNC_REASON_UNKNOWN)
                    return
                except Exception:                    # noqa: BLE001 — Result.retry()
                    attempt += 1
                    self.sleep(min(CONTACT_RETRY_BACKOFF_S * 2 ** (attempt - 1), WORK_MAX_BACKOFF_S))
        return self.spawn(run)


class _ContactHandlers:
    def _force_contact(self, mid: str) -> None:
        """yl3.f$c.f → contact.c.v: getContactsV3 {1 [{1 mid}], 2 3, 3 false} (forced; the answer is
        stored, a missing mid becomes unregistered); a failure enqueues ContactSyncRetryWorker and is
        the handler's failure."""
        from .fullsync import sync_contacts
        try:
            sync_contacts(self.client, [mid], SYNC_REASON_OPERATION)
        except Exception:
            self.contact_retry.enqueue(mid)
            raise

    def _contact_detail(self, mid: str, method: str, store) -> None:
        """contact.c.x (cc_fb:5513-5650): own mid refused; a mid not stored → contact.c.v; stored →
        RelationService `method` {1 [{1 mid}], 2 3} on /RE4: failure → retry worker + failure; no
        answer → the contact row deleted (lm3.e0.e0); else `store(answer)`."""
        if mid == self.client.mid:
            raise ValueError("My MID isn't supported")
        local = self.client.local
        if not local.section("contacts").get(mid):
            self._force_contact(mid)
            return
        try:
            res = self.client.relation(method, [[15, 1, [12, [[[11, 1, mid]]]]], [8, 2, SYNC_REASON_OPERATION]]) or {}
        except Exception:
            self.contact_retry.enqueue(mid)
            raise
        from ..native.transport import _s
        found = None
        got = res.get(1)
        if isinstance(got, dict):
            for k, v in got.items():
                if _s(k) == mid:
                    found = v
        elif isinstance(got, list):
            for v in got:
                if isinstance(v, dict) and _s(v.get(1)) == mid:
                    found = v
        if found is None:
            local.put("contacts", mid, None)
            return
        store(found)

    def h_add_contact(self, op):
        """kk8.b (4): param1 mid → contact.c.v. (The 1:1 chat / notification only while the app is in
        the background, which a listening client is not.)"""
        mid = op.get("param1")
        if not mid:
            return None
        self._force_contact(mid)
        return {"type": "contact", "mid": mid, "op": "add"}

    def h_block_contact(self, op):
        """kk8.e (6) / kk8.q4 (7): param1 mid → contact.c.v; the rest is local (new-mark, chat BGM)."""
        mid = op.get("param1")
        if not mid:
            return None
        self._force_contact(mid)
        return {"type": "contact", "mid": mid, "op": "block" if op.get("type") == 6 else "unblock"}

    def h_update_contact(self, op):
        """kk8.w4 (49): param1 mid, param2 the m7 bits (NOTIFICATION_DISABLE 1, DISPLAY_NAME_OVERRIDE 2,
        CONTACT_HIDE 4, FAVORITE 8, DELETE 16, RINGTONE 32, RINGBACK 64):
          exactly {1}            → getNotificationSettings in the app (am3.b0): not sent here,
                                   no MCP tool reads notification settings
          ⊆ {2, 8, 32, 64}, not ∅ → contact.c.x with getFriendDetails (jm3.w0 stores the detail)
          otherwise              → contact.c.v (getContactsV3 3)."""
        mid, bits = op.get("param1"), _int(op.get("param2"))
        if not mid:
            return None
        flags = {b for b in (1, 2, 4, 8, 16, 32, 64) if bits and bits & b}
        if flags == {1}:
            pass
        elif flags and flags <= {2, 8, 32, 64}:
            def store(detail):
                c = dict(self.client.local.section("contacts").get(mid) or {"mid": mid})
                c["friendDetail"] = detail
                self.client.local.put("contacts", mid, c)
            self._contact_detail(mid, "getFriendDetails", store)
        else:
            self._force_contact(mid)
        return {"type": "contact", "mid": mid, "op": "update"}

    def h_unregister_user(self, op):
        """kk8.m2 (33): the contact deleted and kept as unregistered (jm3.j0 → lm3.e0.e0); no request."""
        mid = op.get("param1")
        if not mid:
            return None
        self.client.local.put("contacts", mid, None)
        self.client.local.put("unregistered", mid, True)
        return {"type": "contact", "mid": mid, "op": "unregistered"}

    # ---- profile ----

    def _multi_profile(self) -> bool:
        """ut3.c.b(): the multi-profile access status (premium + subprofile flag + subscription)."""
        st = getattr(self.client, "state", None)
        sub = self.client.local.section("subscription").get("active")
        try:
            return bool(st.flag("function.premium.common.service")
                        and st.flag("function.premium.common.subprofile.enabled") and sub)
        except AttributeError:
            return False

    def h_update_profile(self, op):
        """kk8.z4 (1), single profile: param2 set and not the own profileId → ignored; reqSeq of a
        change made here (fw3.a.g) → nothing; else getProfile {1: 3} stored, then always
        getContactsV3 {[own mid], 3, false} (ew3.c.a). Multi-profile (getProfile on /PFS4) is
        refused like the full sync's multi_profile category (no subscription is stored here)."""
        if self._multi_profile():
            raise NotImplementedError("UPDATE_PROFILE with multi-profile")
        p2 = op.get("param2")
        prof = self.client.local.profile() or {}
        if p2 and p2 != prof.get("profileId"):
            return None
        p = self.client.get_profile(SYNC_REASON_OPERATION)
        if p:
            self.client.local.save_profile(p)
        self.client.get_contacts_v3([self.client.mid], sync_reason=SYNC_REASON_OPERATION)
        return {"type": "profile"}

    def h_notified_update_profile(self, op):
        """kk8.v2 (2): param1 mid, param2 xe bits; BUDDY_STATUS (128) alone → local only; otherwise
        contact.c.x with getTargetProfiles {1 {1 [{1 mid}], 2 3}} (jm3.f1 stores the profile)."""
        from .fullsync import _target_profiles
        mid, bits = op.get("param1"), _int(op.get("param2"))
        if not mid or bits == 128:
            return None
        if mid == self.client.mid:
            raise ValueError("My MID isn't supported")
        if not self.client.local.section("contacts").get(mid):
            self._force_contact(mid)
        else:
            try:
                _target_profiles(self.client, [mid], SYNC_REASON_OPERATION)
            except Exception:
                self.contact_retry.enqueue(mid)
                raise
        return {"type": "contact", "mid": mid, "op": "profile"}

    def h_register_userid(self, op):
        """kk8.h3 (3): getProfile {1: 3}; the user id stored with the profile."""
        p = self.client.get_profile(SYNC_REASON_OPERATION)
        if p:
            self.client.local.save_profile(p)
        return {"type": "profile"}

    # ---- settings ----

    def h_update_settings(self, op):
        """kk8.n5 (36): param3 = ah values joined by 0x1E; getSettingsAttributes2 {2 set<i32>} (no
        syncReason, rh5.t); applied (rh5.n.j: E2EE_ENABLE = Settings field 61); E2EE_ENABLE in the
        set → the media flow cache cleared (y41.a.c.a()). Only E2EE_ENABLE is read by this client
        (the send path), so the request is sent only when the set contains it."""
        attrs = [a for a in (_int(x) for x in str(op.get("param3") or "").split(SETTINGS_SEP)) if a is not None]
        if E2EE_ENABLE_ATTR not in attrs:
            return None
        res = self.client.call("getSettingsAttributes2", [[14, 2, [8, list(dict.fromkeys(attrs))]]])
        res = res if isinstance(res, dict) else {}
        st = getattr(self.client, "state", None)
        if E2EE_ENABLE_ATTR in attrs and st is not None:
            st.set_e2ee_enable(bool(res.get(61)))
            if hasattr(st, "clear_media_flows"):
                st.clear_media_flows()
        return {"type": "settings", "attributes": attrs}

# ── kk8.p4: sends of this process in flight, keyed by reqSeq (op 54 FAILED_SEND_MESSAGE) ──

class _SendEntry:
    """kk8.p4.a (jd13 kk8/p4.java): g = taken by an op (c()), d = the response path started
    (kk8.e4.y(…, true)); `decision` is what kk8.x decided for it."""

    def __init__(self, seq: int, to: str):
        import threading
        self.seq, self.to = seq, to
        self.lock = threading.Lock()
        self.g = self.d = False
        self.decided = threading.Event()             # p4.a.h: counted down by a()
        self.decision = None

    def claim(self) -> bool:
        """p4.a.c(): True only for the first caller."""
        with self.lock:
            if self.g:
                return False
            self.g = self.d = True
            return True


class SendRegistry:
    """kk8.p4: SparseArray<WeakReference<p4.a>> keyed by the send's reqSeq (= the local message id,
    kk8.e4 constructor `p4VarB.a.put((int) iVar.a, …)`; an entry already there is finished first
    (b(), a()) and replaced). The app's entry is weak: once the finished kk8.e4 is collected the
    entry is gone; here it is dropped when the attempt ends."""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._entries: dict = {}

    def register(self, mid: str, seq: int, to: str) -> _SendEntry:
        e = _SendEntry(int(seq), to)
        with self._lock:
            old = self._entries.get((mid, int(seq)))
            self._entries[(mid, int(seq))] = e
        if old is not None:
            old.decided.set()
        return e

    def get(self, mid: str, seq) -> _SendEntry | None:
        with self._lock:
            return self._entries.get((mid, int(seq or 0)))

    def drop(self, mid: str, seq: int, entry: _SendEntry) -> None:
        with self._lock:
            if self._entries.get((mid, int(seq))) is entry:
                del self._entries[(mid, int(seq))]

    def respond(self, mid: str, seq: int, entry: _SendEntry, wait_s: float = 20):
        """kk8.e4.y(aVar, nd, iVar, true) when the answer arrived: when no op took the entry the
        answer is used (None). When an op took it first (c() set d), e4 does not handle the answer
        (m() is skipped); the op's outcome counts: ("resend", force, code) or ("failed", None,
        code); an op 25 echo that took it: None. Waits for that op up to 20 s (the app's latch)."""
        with entry.lock:
            taken = entry.g
            entry.d = True
        if taken:
            entry.decided.wait(wait_s)
        self.drop(mid, seq, entry)
        return entry.decision if taken else None


INFLIGHT_SENDS = SendRegistry()
# lh8.c.c(code): the E2EE codes kk8.x hands to lh8.k.c (jd13 lh8/c.java:16-18; jm8.l9 values)
LH8_E2EE_CODES = {81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 98, 99, 100, 122}


class _SendHandlers:
    def h_failed_send_message(self, op):
        """kk8.x (54, jd13 kk8/x.java): param1 must equal "ANDROID" ignoring case, else c(false).
        p4.b().a(reqSeq): no send of this process in flight with that reqSeq → c(true), nothing.
        p4.a.c() false (an op already took it) → wait for that op (h, 20 s), nothing else.
        Otherwise (wait for e, the answer path, 20 s; here the answer path never blocks an op):
        code = Integer.parseInt(param2); z = lh8.c.c(code) && lh8.k.c(code, message, 0, …) —
        AndroidClient._handle_e2ee_error (lh8.k.c: E2EE state changes, then the resend of the same
        local message, lh8.k.e → a new kk8.e4) — → status SENDING (f3.b) and the resend, else
        FAILED (f3.a). USER_NOT_STICKER_OWNER without z: the sticker shop dialog (UI only)."""
        if str(op.get("param1") or "").upper() != "ANDROID":
            return None
        entry = INFLIGHT_SENDS.get(self.client.mid, op.get("reqSeq"))
        if entry is None:
            return None
        if not entry.claim():
            return None
        try:
            code = int(str(op.get("param2")).strip(), 10)       # Integer.parseInt: else the op fails
            handled = None
            if code in LH8_E2EE_CODES:
                handled = self.client._handle_e2ee_error(code, entry.to)
            entry.decision = ("resend", handled, code) if handled is not None else ("failed", None, code)
        finally:
            entry.decided.set()                                  # p4.a.a()
        return {"type": "send_failed", "chat_id": entry.to, "seq": entry.seq, "code": code,
                "resend": handled is not None}

    # ---- FORCE_KEY_BACKUP_HEADER_VALIDATION (kk8.y → qm3.o0.F) ----

    def h_force_key_backup_header_validation(self, op):
        """kk8.y (153): launches qm3.o0.F in the background and returns c(false) at once."""
        client = self.client

        def work():
            try:
                validate_lifetime_key_backup(client)
            except Exception:                         # noqa: BLE001 — the coroutine's failure is dropped
                pass
        self.background(work)
        return None


LIFETIME_KEY_BACKUP_PATH = "/LKBS4"       # qm3.o0 (jd7 qm3/o0.java:379): sm3.b0(context, "/LKBS4", oc, TCompact)
LKB_NO_RETRY_CODES = {4: "has_no_backup_error", 9: "has_master_key_conflict",
                      10: "has_key_backup_header_mismatch"}   # jm8.q8 NO_BACKUP / MASTER_KEY_CONFLICT / KEY_BACKUP_HEADER_MISMATCH
LKB_STORE = "lifetimeE2eeKeyStore"        # qm3.m2 SharedPreferences


def lifetime_key_backup_request(client) -> list:
    """qm3.o0.F @0x0-0x157 (fallback qm3.o0.java:584-794). masterKeyTimestamp: s() = m2 loadMasterKey
    (master_key_byte_array + master_key_timestamp, qm3.a2) → its timestamp, none → −1.
    blobHeaderHash: m2 loadBackupBlobHeader (backup_blob_header_byte_array, qm3.x1) → lh8.d.f(blob);
    none → not set. metadataList: J() (fallback :1372-1489): vm3.c.h() = MainChatDataExternalImpl
    getMyE2eeKeys (vm3.m: h0.k(), keys with public and private key) → one bd{1 e2ee f9{1
    e2EEPublicKeyId = keyId}} per key; y() = m2 loadInitialBackupKey (initial_backup_key_byte_array,
    qm3.y1) non-null adds bd{2 singleValue dh{1 type INITIAL_BACKUP_ENCRYPTION_KEY 0}}.
    The three preferences are written only by the lifetime key backup flows (storeMasterKey qm3.k2
    via qm3.o0.t, …), which this client never runs; a value found here is not one we can hash."""
    store = client.local.section(LKB_STORE)
    if store.get("backup_blob_header_byte_array") or store.get("initial_backup_key_byte_array"):
        raise RuntimeError("lifetime key backup data present, but no flow of this client writes it")
    ts = int(store["master_key_timestamp"]) if store.get("master_key_byte_array") else -1
    e2ee = getattr(client, "e2ee", None)
    keys = [] if e2ee is None or getattr(e2ee, "own_key_dropped", False) else list(getattr(e2ee, "_my_keys", {}) or {})
    meta = [[[12, 1, [[10, 1, int(k)]]]] for k in keys]
    return [[12, 2, [[10, 1, ts], [15, 3, [12, meta]]]]]


def validate_lifetime_key_backup(client, sleep=time.sleep) -> str:
    """qm3.o0.F for the state of this client (no master key, no blob, no initial backup key):
    validateLifetimeKeyBackup {2 request sq} on /LKBS4 through sm3.b0.K(…, 3) (fallback sm3.b0):
    an E2EEKeyBackupException (jm8.r8, the method's only declared exception) with code 4 / 9 / 10
    (qm3.f.b → qn3.d f / d / c, the set b0.g) ends at once; any other failure waits 1 s, 2 s, 4 s
    (1 << i seconds) and tries again, then a fourth call whose failure is final. A failure with
    9 → m2 markMasterKeyConflictOccurring (has_master_key_conflict true), 10 → has_key_backup_
    header_mismatch true, 4 → has_no_backup_error true. Success → markAllKeyErrorFlagResolved
    (qm3.b2: the three flags false, last_master_key_conflict_ignored_timestamp −1), then the
    master key is null → n() = markMasterKeyConflictOccurring and "master key is null but
    reached here unexpectedly." (the answer's missingMetadataList is not looked at)."""
    from ..native.transport import NativeError
    req = lifetime_key_backup_request(client)
    err = None
    for i in range(4):
        try:
            client.call("validateLifetimeKeyBackup", req, path=LIFETIME_KEY_BACKUP_PATH)
            err = None
            break
        except NativeError as e:
            err = e
            if (getattr(e, "declared", False) and e.code in LKB_NO_RETRY_CODES) or i == 3:
                break
            sleep(1 << i)
    if err is not None:
        flag = LKB_NO_RETRY_CODES.get(err.code) if getattr(err, "declared", False) else None
        if flag:
            client.local.put(LKB_STORE, flag, True)
        return "validate lifetime key backup failed"
    for k in ("has_master_key_conflict", "has_key_backup_header_mismatch", "has_no_backup_error"):
        client.local.put(LKB_STORE, k, False)
    client.local.put(LKB_STORE, "last_master_key_conflict_ignored_timestamp", -1)
    if not client.local.section(LKB_STORE).get("master_key_byte_array"):
        client.local.put(LKB_STORE, "has_master_key_conflict", True)
        return "master key is null but reached here unexpectedly."
    raise RuntimeError("a stored master key: not reachable for this client")


# ── feature-module operations (AUDIT_FULLSYNC_PUSH §29) ──

class _FeatureHandlers:
    def h_video_thumbnail_revision(self, op):
        """kk8.s2 (45): the message param3 (server id); a VIDEO (2) message gets the local parameter
        video_thumbnail_server_operation_revision = the op revision (read only by the Glide cache
        key); a locally cached thumbnail would be downloaded again from OBS — this client keeps
        none. Anything else: nothing. Returns at once (c(true)), no failure path."""
        sid = op.get("param3")
        row = self.db.row(sid) if sid else None
        if row is not None and int(row.get("type") or 0) == 2:
            self.db.set_parameter(sid, "video_thumbnail_server_operation_revision", str(op.get("revision")))
        return None

    def h_notified_noti_center(self, op):
        """kk8.a2 (59): status ALERT_DISABLED (1) → nothing; param1 not JSON → nothing; else
        yl3.e.O(optString("from"), TALK_OPERATION) = yl3.f.J0 local-first contact (getContactsV3
        syncReason 3 when missing); the rest is a notification."""
        from .fullsync import missing_contacts
        if int(op.get("status") or 0) == 1:
            return None
        try:
            js = json.loads(op.get("param1") or "")
        except ValueError:
            return None
        if not isinstance(js, dict):
            return None
        frm = js.get("from")
        frm = frm if isinstance(frm, str) else ""
        missing_contacts(self.client, [frm], SYNC_REASON_OPERATION)
        return None

class OperationProcessor(_Handlers, _ContactHandlers, _SendHandlers, _FeatureHandlers):
    """jk8.u1 for the operation types listed in the module doc."""

    def __init__(self, client, db: AndroidLocalDB, sleep=time.sleep, background=None, contact_retry=None):
        self.client, self.db, self.sleep = client, db, sleep
        self.read_queue: list = []
        self.background = background or _background
        self.contact_retry = contact_retry or ContactRetryWorker(client)

    def _sender_contact(self, mid: str, to_type: int) -> None:
        """kk8.c3 (c3:680-731): yl3.f.O(from, TALK_OPERATION) = local contact, else getContactsV3
        (syncReason 3); then, when there is still no contact, or the chat is 1:1 and the sender's
        status is BLOCKED / BLOCKED_RECOMMENDED / UNREGISTERED (c3.w), contact.c.v syncs the sender
        once more (one getContactsV3 {1 [mid], 2 3, 3 false}). Missing mids become unregistered."""
        from .fullsync import sync_contacts
        if not mid or mid == self.client.mid or mid[:1] not in ("u", "U"):
            return
        local = self.client.local
        if not local.section("contacts").get(mid):
            sync_contacts(self.client, [mid], SYNC_REASON_OPERATION)
        c = local.section("contacts").get(mid)
        status = c.get("contactStatus") if isinstance(c, dict) else None
        if not c or (to_type == 0 and status in ("BLOCKED", "BLOCKED_RECOMMENDED", "UNREGISTERED")):
            sync_contacts(self.client, [mid], SYNC_REASON_OPERATION)

    def _unknown_room(self, room: str) -> None:
        """kk8.c3 → yl3.o0 → am3.d0 (syncUnknownRoom): when the room has no local chat row,
        getRoomsV2 {2 [room]} and the members' missing contacts with syncReason 3."""
        from .fullsync import sync_rooms
        if self.db.chat(room) is None:
            sync_rooms(self.client, self.db, [room], SYNC_REASON_OPERATION)

    def _decrypt(self, message: dict) -> dict:
        if not message.get("chunks"):
            return message
        e2ee = getattr(self.client, "e2ee", None)
        if e2ee is None:
            return {**message, "_e2eeError": "no E2EE keys loaded"}
        try:
            return e2ee.decrypt_message(message)
        except Exception as e:                        # the app keeps the undecryptable message too
            return {**message, "_e2eeError": str(e)}

    def handle(self, op: dict) -> dict | None:
        t = op.get("type")
        if t == OP_REGISTER_E2EE_PUBLICKEY:
            raise ForcedLogout("REGISTER_E2EE_PUBLICKEY on a secondary device: the app wipes its data")
        if t in (OP_RECEIVE_MESSAGE, OP_SEND_MESSAGE):
            msg = op.get("message")
            if not isinstance(msg, dict) or not msg.get("id"):
                return None
            chat = chat_id_of(msg, self.client.mid)
            if not chat:
                return None
            if t == OP_RECEIVE_MESSAGE:
                self._sender_contact(msg.get("from"), int(msg.get("toType") or 0))
                if str(chat)[:1] in ("r", "R"):
                    self._unknown_room(chat)
            if t == OP_SEND_MESSAGE:
                # jk8.u1.e → the in-process kk8.e4 of this reqSeq: e4.p → y(p4 entry, nd, …, false)
                # takes the entry (p4.a.c(), jd13 kk8/e4.java:2153-2160), so a later op 54 for it
                # finds it taken
                entry = INFLIGHT_SENDS.get(self.client.mid, op.get("reqSeq"))
                if entry is not None and entry.claim():
                    entry.decided.set()
            background_negotiation(self.client, msg)
            msg = self._decrypt(msg)
            received = t == OP_RECEIVE_MESSAGE and msg.get("from") != self.client.mid
            unsent = "UNSENT" in (msg.get("contentMetadata") or {})
            new = self.db.add_message(chat, msg, count_unread=received and not unsent and counts_as_unread(msg),
                                      update_last=not unsent)
            return {"type": "message", "chat_id": chat, "message": msg,
                    "received": t == OP_RECEIVE_MESSAGE} if new else None
        if t == OP_SEND_CHAT_CHECKED:
            chat, mid_id = op.get("param1"), op.get("param2")
            if not chat or mid_id is None:              # kk8.n3: nothing to do
                return None
            self.db.clear_unread(chat, mid_id)
            return {"type": "read", "chat_id": chat, "message_id": mid_id}
        fn = self.HANDLERS.get(t)
        return fn(self, op) if fn else None

    def apply(self, ops: list[dict]) -> list[dict]:
        events = []
        for op in ops or []:
            rev = int(op.get("revision") or 0)
            if rev <= self.db.sync_state()["local_revision"]:
                continue                                 # INVALID_OPERATION (u1.c)
            errors = 0
            while True:
                try:
                    ev = self.handle(op)
                    if ev:
                        events.append(ev)
                    break
                except ForcedLogout:
                    raise
                except Exception:
                    # u1.d: retried after 5000 * 1.5^n ms (≤ 30 s) until one error class
                    # (server / network / other) happened twice; we count them together
                    errors += 1
                    if errors > 1:
                        break
                    self.sleep(min(OP_RETRY_BASE_MS * 1.5 ** errors, OP_RETRY_MAX_MS) / 1000)
            # u1.c: ij8.b.a() (the queued read-count entries) and then the revision, in one
            # try; a failure of either (a getMessageReadRange error) skips saving this revision
            try:
                self.flush_read_counts()
            except Exception:                            # noqa: BLE001 — SAVE_REVISION_ERROR
                continue
            self.db.update_sync_state(local_revision=rev)
        return events

    # ── read counts: ij8.b (queue) / ij8.e (first sync of a chat) / lj8.f (read_message_range) ──

    def flush_read_counts(self) -> None:
        """ij8.b.a(): the queue is taken and cleared; for every entry ij8.e.a(chat, reason): a
        non-Square chat whose read ranges were never synced (lj8 synchronized_time <= 0) gets
        getMessageReadRange {2 [chat], 3 3} first (an error is thrown, the rest of the queue is
        lost); then every entry is written (b.d):
          JOIN (1)  no range or (last.to <= joinTime and last.opTime < createdTime) → a new range
                    from = to = joinTime
          READ (2)  no range → [0, msgId]; (last.to <= msgId and last.opTime < createdTime) →
                    last.to = msgId."""
        queue, self.read_queue = self.read_queue, []
        if not queue:
            return
        from ..native import structs as ST
        local = self.client.local
        for kind, created, chat, member, value in queue:
            if chat[:1].lower() in ("u", "c", "r") and local.read_ranges(chat) is None:
                res = self.client.call("getMessageReadRange", [[15, 2, [11, [chat]]], [8, 3, SYNC_REASON_OPERATION]])
                ranges = {}
                for r in res or []:
                    r = ST.struct(r, "TMessageReadRange") or {}
                    if r.get("chatId", chat) == chat:
                        ranges = r.get("ranges") or {}
                local.save_read_ranges(chat, ranges)
        for kind, created, chat, member, value in queue:
            row = local.read_ranges(chat)
            ranges = dict((row or {}).get("ranges") or {})
            lst = [dict(x) for x in ranges.get(member) or []]
            last = lst[-1] if lst else None
            ok = last is None or (int(last.get("endMessageId") or 0) <= value
                                  and int(last.get("_opTime") or 0) < created)
            if not ok:
                continue
            if kind == 1:
                lst.append({"startMessageId": value, "endMessageId": value, "_opTime": created})
            elif last is None:
                lst.append({"startMessageId": 0, "endMessageId": value, "_opTime": created})
            else:
                last.update({"endMessageId": value, "_opTime": created})
            ranges[member] = lst
            local.put("readRanges", chat, {"syncedAt": (row or {}).get("syncedAt") or int(time.time() * 1000),
                                           "ranges": ranges})


OperationProcessor.HANDLERS = {
    64: _Handlers.h_destroy_message, 65: _Handlers.h_destroy_message, 41: _Handlers.h_chat_removed,
    46: _Handlers.h_remove_all_messages, 55: _Handlers.h_notified_read, 137: _Handlers.h_chat_hidden,
    158: _Handlers.h_edit_message, 159: _Handlers.h_notified_edit_message, 99: _Handlers.h_update_message,
    138: _Handlers.h_chat_meta_sync_all,
    120: _Handlers.h_group_sync, 121: _Handlers.h_group_sync, 122: _Handlers.h_group_sync,
    123: _Handlers.h_invite_into_chat, 124: _Handlers.h_notified_invite_into_chat,
    125: _Handlers.h_cancel_chat_invitation, 126: _Handlers.h_notified_cancel_chat_invitation,
    127: _Handlers.h_delete_self_from_chat, 131: _Handlers.h_delete_self_from_chat,
    128: _Handlers.h_notified_delete_self_from_chat, 129: _Handlers.h_accept_chat_invitation,
    130: _Handlers.h_notified_accept_chat_invitation, 132: _Handlers.h_delete_other_from_chat,
    133: _Handlers.h_notified_delete_other_from_chat, 60: _Handlers.h_notified_join_chat,
    61: _Handlers.h_notified_leave_chat,
    20: _Handlers.h_create_room, 21: _Handlers.h_invite_into_room, 22: _Handlers.h_room_sync,
    23: _Handlers.h_leave_room, 24: _Handlers.h_notified_leave_room, 80: _Handlers.h_update_room,
    155: _Handlers.h_message_request_box, 156: _Handlers.h_message_request_box,
    100: _Handlers.h_chat_bgm, 101: _Handlers.h_chat_bgm,
    4: _ContactHandlers.h_add_contact, 6: _ContactHandlers.h_block_contact, 7: _ContactHandlers.h_block_contact,
    49: _ContactHandlers.h_update_contact,
    33: _ContactHandlers.h_unregister_user, 1: _ContactHandlers.h_update_profile,
    2: _ContactHandlers.h_notified_update_profile,
    3: _ContactHandlers.h_register_userid, 36: _ContactHandlers.h_update_settings,
    142: _Handlers.h_failed_delivery_message, 153: _SendHandlers.h_force_key_backup_header_validation,
    54: _SendHandlers.h_failed_send_message,
    139: _Handlers.h_send_reaction, 140: _Handlers.h_notified_send_reaction,
    45: _FeatureHandlers.h_video_thumbnail_revision, 59: _FeatureHandlers.h_notified_noti_center,
}


# ── the session ──

class PushListener:
    def __init__(self, client, db: AndroidLocalDB, connect=None, *, sleep=time.sleep, clock=time.monotonic,
                 ping_cycle: int = P.PING_CYCLE_DEFAULT, recv_slice: float = 1.0, check=None):
        self.client, self.db = client, db
        self.check = check or (lambda: None)         # events.py: raises to end the stream
        self.connect = connect or self._shared_connect
        self.sleep, self.clock = sleep, clock
        self.ping_cycle, self.recv_slice = ping_cycle, recv_slice
        self.ops = OperationProcessor(client, db, sleep=sleep)
        self.uen = UniversalEvents(client, db)
        self.sent_syncs = 0

    def _shared_connect(self, url, headers):
        """The push stream on the transport's shared HTTP/2 connection (h2pool), as the app sends
        it through its one OkHttpClient; a separate connection only for other transports."""
        client = getattr(getattr(self.client, "t", None), "client", None)
        if not hasattr(client, "open_duplex"):
            raise NotImplementedError("the push stream needs the transport's shared HTTP/2 connection "
                                      "(AndroidTransport / h2pool.OkHttpH2Client); this transport has none")
        return client.open_duplex(url, headers, P.RESPONSE_HEADER_TIMEOUT_MS / 1000)

    # gk8.g.f: request fields from the stored state
    def sync_payload(self) -> bytes:
        pending = self.db.full_sync()
        st = self.db.sync_state()
        if pending and pending["categories"] and st["local_revision"] < pending["next_local_revision"]:
            self.run_full_sync()                         # sh2.e.b resumes it before the sync
            st = self.db.sync_state()
        reason = (FULL_SYNC_REASON_INITIALIZATION if st["initial_full_sync_prepared"]
                  else FULL_SYNC_REASON_OTHER if st["other_full_sync_requested"] else None)
        payload = P.sync_request(st["local_revision"], st["global_revision"], st["individual_revision"],
                                 reason, st["last_partial_full_syncs"])
        if st["last_partial_full_syncs"]:
            self.db.update_sync_state(last_partial_full_syncs={})
        return payload

    def run_full_sync(self) -> dict:
        """sh2.e.e over the stored categories (fullsync.py). It refuses before any request when a
        category is not implemented, and a failed category ends the session like the app's
        exception (gk8.g.f rethrows it); both stop the stream with FullSyncRequired."""
        from .fullsync import FullSync, FullSyncNotImplemented
        try:
            out = FullSync(self.client, self.db).run()
        except FullSyncNotImplemented as e:
            info = dict(self.db.full_sync() or {})
            info["not_implemented"] = e.missing
            raise FullSyncRequired(info) from None
        if out.get("result") == "failure":
            # gk8.g.f rethrows the failure: the session ends and is started again (cb0.a0:
            # 10 s), then sh2.e.b resumes the remaining categories before the next sync
            raise FullSyncFailed(out["results"])
        return out

    def handle_sync(self, data: bytes) -> list[dict]:
        raw = P.decode_sync_result(data)                 # SyncError for TalkException etc.
        res = ST.struct(raw, "SyncResponse") or {}
        local = self.db.sync_state()["local_revision"]
        if res.get("operationResponse") is not None:
            od = res["operationResponse"]
            events = self.ops.apply(od.get("operations") or [])
            self.uen.store(raw.get(1) or {})             # gk8.g.d: revisions + pending jobs
            return events
        if res.get("fullSyncResponse") is not None:
            fs = res["fullSyncResponse"]
            reasons = [TRIGGER_REASONS.get(int(r), "unknown") for r in fs.get("reasons") or []]
            self.db.save_full_sync(int(fs.get("nextRevision") or 0), reasons, FULL_SYNC_CATEGORIES)
            self.run_full_sync()
            return []
        part = raw.get(3)
        if isinstance(part, dict):
            # PartialFullSyncResponse {1 map<jm8.ke, i64>} → sh2.e.d(local, local, ∅, categories)
            wanted = set()
            for k in (part.get(1) or {}):
                wanted |= PARTIAL_CATEGORIES.get(int(k), set())
            names = [c for c in FULL_SYNC_CATEGORIES if c in wanted]
            if not names:
                return []                 # nothing to sync: sh2.e.e runs no category, revision unchanged
            self.db.save_full_sync(local, [], names)
            self.run_full_sync()
            return []
        raise P.SyncError("unknown result", message="SyncResponse has none of its three answers")

    def run_session(self, on_event) -> float:
        """One connection. Returns the delay before reconnecting (retry-after or 0)."""
        conn = self.connect(push_url(self.client), push_headers(self.client))
        try:
            if getattr(conn, "status", 200) != 200:
                raise PushError(f"push stream answered HTTP {conn.status}", status=conn.status)
            state = P.SessionState()
            conn.send(P.status(True, self.ping_cycle))
            last_activity, ping_sent_at = self.clock(), None
            rid, frame = state.request(P.SERVICE_TALK, self.sync_payload())
            conn.send(frame)
            self.sent_syncs += 1
            reader = P.FrameReader()
            while True:
                self.check()
                data = conn.recv(self.recv_slice)
                now = self.clock()
                if data == b"":
                    return 0.0
                if data:
                    for ptype, payload in reader.feed(data):
                        out, events = state.handle(ptype, payload)
                        for f in out:
                            conn.send(f)
                        if ptype == P.T_PING:
                            last_activity = now
                        for ev in events:
                            if ev[0] == "ping_ack":
                                ping_sent_at = None
                            elif ev[0] == "retry_after":
                                return float(ev[1])
                            elif ev[0] == "sign_on" and ev[1] == rid:
                                for e in self.handle_sync(ev[2]):
                                    on_event(e)
                                rid, frame = state.request(P.SERVICE_TALK, self.sync_payload())
                                conn.send(frame)
                                self.sent_syncs += 1
                if ping_sent_at is not None and now - ping_sent_at > P.PING_ACK_TIMEOUT_MS / 1000:
                    raise PushError("no ping ACK within 15 s", io=True)
                if ping_sent_at is None and now - last_activity > self.ping_cycle + 15:
                    _, frame = state.client_ping()
                    conn.send(frame)
                    ping_sent_at = last_activity = now
        finally:
            conn.close()

    def run(self, on_event, max_reconnects: int = 3) -> None:
        """Reconnects as the app (module doc), but at most max_reconnects times in a row after a
        failure (ours: the app keeps trying every 1.5 s)."""
        failures, cause = 0, None
        while True:
            self.check()
            try:
                delay = self.run_session(on_event)
                failures = 0
            except P.SyncError as e:
                if e.kind == "TalkException" and e.code == MUST_REFRESH_V3_TOKEN:
                    self.client._forced_refresh()          # gk8.g$b: refresh, reconnect at once
                    delay, failures = 0.0, failures + 1
                else:
                    raise
            except FullSyncFailed as e:
                cause = e
                delay, failures = P.SESSION_ERROR_DELAY_MS / 1000, failures + 1
            except (PushError, OSError) as e:
                cause = e
                delay, failures = P.CONNECT_RETRY_MS / 1000, failures + 1
            if failures > max_reconnects:
                raise PushError(f"push stream: gave up after {max_reconnects} reconnects ({cause})", io=True) from cause
            if delay:
                self.sleep(delay)


def run_listener(client, on_event, *, connect=None, max_reconnects: int = 3, **kw) -> None:
    if not ENABLED:
        raise NotImplementedError(OFF_REASON)
    from .local_db import db_file
    db = AndroidLocalDB(db_file(client.device.tokens_file), client.mid)
    PushListener(client, db, connect, **kw).run(on_event, max_reconnects=max_reconnects)


def dump(ev: dict) -> str:
    return json.dumps(ev, ensure_ascii=False, default=str)
