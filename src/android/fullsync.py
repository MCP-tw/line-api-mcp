"""
LINE for Android 26.19.0 full sync (sh2.e, FullSyncExecutor) — evidence: line-api-research
scratchpad/android/AUDIT_FULLSYNC_PUSH.md §5 and §14.

The app runs the categories of sh2.e.j in order, one after the other (sh2.i: the flow stops at the
first failed category), after storing them as pending with next_local_revision / trigger_reasons
(sh2.s). Each synchronizer answers Success / ServiceDegraded / RetryableFailure / CriticalFailure
(th2.c0.a.a: TalkException NOT_AVAILABLE_API 117 → degraded, I/O → retryable, 119 → retryable
with a token refresh, anything else → critical). Success removes the category from the pending
set; when no category failed the local op revision becomes next_local_revision (sh2.e.e) and the
initial / other flags are cleared.

Only categories whose requests were read completely are implemented (IMPLEMENTED). Because the
app stops at the first failed category and only advances the revision when none failed, a
category we cannot run would block completion anyway; so FullSync.run() refuses BEFORE sending
anything when a pending category is not implemented (MISSING says why), instead of sending the
first few categories and stopping.
"""

from __future__ import annotations

import httpx

from ..native.transport import NativeError
from .local_db import FULL_SYNC_CATEGORIES, AndroidLocalDB

SYNC_REASON_FULL_SYNC = 4
LONG_MAX = 2 ** 63 - 1                   # ke8.z.v(null): endMessageId (MAX, MAX)
NOT_AVAILABLE_API, MUST_REFRESH_V3_TOKEN = 117, 119
SUCCESS, DEGRADED, RETRYABLE, CRITICAL = "success", "degraded", "retryable", "critical"

# category → why it is not implemented (requests not fully read from the APK)
MISSING: dict = {}                       # every category is implemented (AUDIT_FULLSYNC_PUSH §16)


RELATION_CHUNK = 100                     # nh5.c1: limit.sync.contacts / contactcalendarevents / targetprofiles
FRIEND_LOCAL = {"FRIEND", "BLOCKED"}                      # friend_type IN (USER, BOT)
RECOMMENDATION_LOCAL = {"RECOMMENDED", "BLOCKED_RECOMMENDED"}
BLOCKED_LOCAL = {"BLOCKED", "BLOCKED_RECOMMENDED"}        # blocked, not deleted from the block list


INVALID_LENGTH = 6                       # jm8.l9
SIZE_KEYS = {"getChats": "limit.sync.groups", "getRoomsV2": "limit.sync.groups",
             "getContactsV3": "limit.sync.contacts",
             "getTargetProfiles": "function.limit.sync.relation.targetprofiles",
             "getContactCalendarEvents": "function.limit.sync.relation.contactcalendarevents"}


def talk_limit(e) -> int:
    """zm3.d.l / impl.d3: TalkException INVALID_LENGTH (6) with parameterMap["LIMIT"] (field 3)."""
    raw = getattr(e, "raw", None)
    if not isinstance(raw, dict) or raw.get(1) != INVALID_LENGTH or not isinstance(raw.get(3), dict):
        return -1
    from ..native.transport import _s
    for k, v in raw[3].items():
        if _s(k) == "LIMIT":
            try:
                return int(str(_s(v)).strip(), 10)
            except ValueError:
                return -1
    return -1


def relation_max_size(e) -> int:
    """pm3.b0.a.a: ExcessiveRequestItemException (result field 4, p97.s1 {1 max_size, 2 hint})."""
    raw = getattr(e, "raw", None)
    if getattr(e, "result_field", None) == 4 and isinstance(raw, dict):
        try:
            return int(raw.get(1) or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def bulk_one_retry(client, method: str, items: list, call, new_size) -> None:
    """wn3.j callBulkApiInFlowWithOneRetry / impl.d3: chunks one after the other at the client's
    cached size (in memory, -1 at first → the configuration value, default 100); when the FIRST
    chunk fails and the error carries a positive new size, that size is kept on the client and
    the whole list is sent again from the start, once. A later chunk's failure is final."""
    items = list(items)
    if not items:
        return
    cache = getattr(client, "_bulk_sizes", None)
    if cache is None:
        cache = client._bulk_sizes = {}
    size = cache.get(method, -1)
    if size <= 0:
        try:
            size = int(str(client.state.current.get(SIZE_KEYS[method], RELATION_CHUNK)).strip())
        except (AttributeError, ValueError):
            size = RELATION_CHUNK

    def run(sz):
        for i in range(0, len(items), sz):
            try:
                call(items[i:i + sz])
            except Exception as e:                        # noqa: BLE001
                if i == 0:
                    return e
                raise
        return None
    err = run(size)
    if err is None:
        return
    n = new_size(err)
    if n is None or n <= 0:
        raise err
    cache[method] = n
    err = run(n)
    if err is not None:
        raise err


def store_contacts(local, requested, entries: dict) -> None:
    """jm3.f: every answered mid is inserted / updated (with its pn3.e.d status); a requested mid
    missing from the answer is deleted from contacts and kept in unregistered_contacts
    (lm3.e0.e0 / f0)."""
    from .client import contact_from_v3
    got = {m: contact_from_v3(e) for m, e in entries.items()}
    if got:
        local.put_many("contacts", got)
    unreg = local.section("unregistered")
    for m in got:
        if m in unreg:
            local.put("unregistered", m, None)
    for m in requested:
        if m not in got:
            if m in local.section("contacts"):
                local.put("contacts", m, None)
            local.put("unregistered", m, True)


def sync_contacts(client, mids, sync_reason: int) -> None:
    """contact.c.z / c$j: getContactsV3 ({1 [{1 mid}], 2 reason, 3 false}) on /RE4, 100 per call,
    one after the other, the client's own mid left out (it is built from the local profile)."""
    mids = [m for m in dict.fromkeys(mids) if m and m != client.mid]
    bulk_one_retry(client, "getContactsV3", mids,
                   lambda chunk: store_contacts(client.local, chunk, client.get_contacts_v3(chunk, sync_reason=sync_reason)),
                   relation_max_size)


def relation_ids(client, method: str, field2: int) -> list:
    """wn3.k requestAllPagesInFlow: {1: {1 pageToken (absent first), 2 blockStatus / deleteFilter}};
    answer {1 set<mid>, 2 next token}; until the token is absent."""
    out, token = {}, None
    while True:
        req = ([[11, 1, token]] if token is not None else []) + [[8, 2, field2]]
        res = client.relation(method, req) or {}
        from ..native.transport import _s
        out.update(dict.fromkeys(_s(m) for m in (res.get(1) or [])))
        token = res.get(2)
        if token is None:
            return list(out)
        token = _s(token)


def contacts_for_members(client, mids, sync_reason: int) -> None:
    """contact.c.D(mids, reason): the mids not stored → getContactsV3; then getTargetProfiles
    {1: {1 [{1 mid}], 2 reason}} on /RE4 (100 per call) for the mids that WERE stored (minus self);
    answered profiles update the stored contacts, missing mids become unregistered (lm3.e0.f0)."""
    from ..native.transport import _s
    local = client.local
    stored = local.section("contacts")
    mids = [m for m in dict.fromkeys(mids) if m]
    known = [m for m in mids if m in stored]
    missing = [m for m in mids if m not in stored]
    if missing:
        sync_contacts(client, missing, sync_reason)
    known = [m for m in known if m != client.mid]
    bulk_one_retry(client, "getTargetProfiles", known, lambda chunk: _target_profiles(client, chunk, sync_reason),
                   relation_max_size)


def _target_profiles(client, chunk, sync_reason):
    from ..native.transport import _s
    local = client.local
    res = client.relation("getTargetProfiles", [[15, 1, [12, [[[11, 1, m]] for m in chunk]]],
                                                [8, 2, sync_reason]]) or {}
    got = {}
    for e in res.get(1) or []:
        if isinstance(e, dict) and e.get(1):
            got[_s(e[1])] = e
    current = local.section("contacts")
    upd = {}
    for m in chunk:
        if m in got:
            prof = got[m].get(3) if isinstance(got[m].get(3), dict) else {}
            st = prof.get(4)
            st = _s(st.get(1)) if isinstance(st, dict) else _s(st)
            c = dict(current.get(m) or {"mid": m})
            c.update({k: v for k, v in {"displayName": _s(prof.get(2)), "picturePath": _s(prof.get(3)),
                                        "statusMessage": st}.items() if v is not None})
            upd[m] = c
        else:
            local.put("contacts", m, None)
            local.put("unregistered", m, True)
    if upd:
        local.put_many("contacts", upd)


def sync_groups(client, mids, sync_reason: int) -> None:
    """xm3.d$i: getChats {1 {1 mids, 2 true, 3 true}, 2 reason} 100 per call, one after the other;
    per returned chat with groupExtra (m1.a.a): contacts_for_members(members ∪ invitees), then
    stored when the account is a member or invitee, else deleted (xm3.d.y); afterwards the
    requested groups the server did not return are deleted locally (xm3.t0)."""
    from ..native import structs as ST
    local = client.local
    mids = [m for m in dict.fromkeys(mids) if m]
    returned = set()
    bulk_one_retry(client, "getChats", mids, lambda chunk: _get_chats(client, chunk, sync_reason, returned), talk_limit)
    for m in mids:
        if m not in returned and m in local.section("groups"):
            local.put("groups", m, None)


def _get_chats(client, chunk, sync_reason, returned):
    from ..native import structs as ST
    local = client.local
    res = client.call("getChats", [[12, 1, [[15, 1, [11, chunk]], [2, 2, True], [2, 3, True]]],
                                   [8, 2, sync_reason]])
    for chat in (ST.struct(res, "GetChatsResponse") or {}).get("chats") or []:
        extra = ((chat.get("extra") or {}).get("groupExtra"))
        if not isinstance(extra, dict):
            continue
        gid = chat.get("chatMid")
        returned.add(gid)
        members = list((extra.get("memberMids") or {}).keys())
        invitees = list((extra.get("inviteeMids") or {}).keys())
        contacts_for_members(client, members + invitees, sync_reason)
        if client.mid in members or client.mid in invitees:
            local.put("groups", gid, {**chat, "_membership": "MEMBER" if client.mid in members else "INVITED"})
        else:
            local.put("groups", gid, None)


INVALID_MID, NOT_A_MEMBER = 9, 10       # jm8.l9


def missing_contacts(client, mids, sync_reason: int) -> None:
    """contact.c.C(mids, reason): getContactsV3 for the mids not stored locally (sync_contacts)."""
    stored = client.local.section("contacts")
    need = [m for m in dict.fromkeys(mids) if m and m not in stored]
    if need:
        sync_contacts(client, need, sync_reason)


def sync_group_op(client, chat_mid: str, sync_reason: int, inviter: str | None = None) -> str:
    """syncGroup as the operation handlers run it (xm3.v0, fallback; yl3.f$c.g / xm3.d.n):
    getChats {1 {1 [chat], 2 true, 3 true}, 2 reason} (zm3.d.i); a chat without groupExtra is
    a failure; INVALID_MID / NOT_A_MEMBER, or the account neither member nor invitee → the group
    is deleted locally (groups + membership only, the chat row stays) → "deleted"; otherwise
    contact.c.C(members ∪ invitees ∪ {inviter}) (missing contacts only), then the whole group
    (xm3.d.w: name, picture, members, invitees, favorite, notificationDisabled → the
    chat_notification row) is written, the inviter as creator → "stored"."""
    from ..native import structs as ST
    local = client.local
    try:
        res = client.call("getChats", [[12, 1, [[15, 1, [11, [chat_mid]]], [2, 2, True], [2, 3, True]]],
                                       [8, 2, sync_reason]])
    except NativeError as e:
        if getattr(e, "code", None) in (INVALID_MID, NOT_A_MEMBER):
            local.put("groups", chat_mid, None)
            return "deleted"
        raise
    chat = None
    for c in (ST.struct(res, "GetChatsResponse") or {}).get("chats") or []:
        if c.get("chatMid") == chat_mid:
            chat = c
    extra = ((chat or {}).get("extra") or {}).get("groupExtra")
    if not isinstance(extra, dict):
        raise NativeError("getChats", message=f"{chat_mid}: no groupExtra in the answer (xm3.v0: failure)")
    members = list((extra.get("memberMids") or {}).keys())
    invitees = list((extra.get("inviteeMids") or {}).keys())
    if client.mid not in members and client.mid not in invitees:
        local.put("groups", chat_mid, None)
        return "deleted"
    missing_contacts(client, members + invitees + ([inviter] if inviter else []), sync_reason)
    rec = {**chat, "_membership": "MEMBER" if client.mid in members else "INVITED"}
    if inviter:
        rec["_creator"] = inviter
    local.put("groups", chat_mid, rec)
    return "stored"


def get_room(client, room_mid: str) -> dict | None:
    """CREATE_ROOM (kk8.l receive): getRoomsV2 {2 [room]} (LegacyTalkServiceClientImpl.h2, no
    syncReason); None for INVALID_MID / NOT_A_MEMBER."""
    from ..native.transport import _s
    try:
        res = client.call("getRoomsV2", [[15, 2, [11, [room_mid]]]]) or []
    except NativeError as e:
        if getattr(e, "code", None) in (INVALID_MID, NOT_A_MEMBER):
            return None
        raise
    for r in res:
        if isinstance(r, dict) and _s(r.get(1)) == room_mid:
            return r
    return None


def sync_rooms(client, db, room_ids, sync_reason: int) -> None:
    """am3.c0 (syncRooms): getRoomsV2 {2 roomIds} on /S4, no syncReason, 100 per call
    (TalkServiceClientImpl.z2); then the members' missing contacts (contact.c.C, reason);
    requested rooms not returned are removed; each room's chat row and member list stored."""
    from ..native.transport import _s
    ids = [r for r in dict.fromkeys(room_ids) if r]
    if not ids:
        return
    rooms = []
    bulk_one_retry(client, "getRoomsV2", ids,
                   lambda chunk: rooms.extend(r for r in (client.call("getRoomsV2", [[15, 2, [11, chunk]]]) or [])
                                              if isinstance(r, dict)), talk_limit)
    members = []
    for r in rooms:
        members += [_s(m) for m in (r.get(40) or [])]
    missing = [m for m in dict.fromkeys(members) if m not in client.local.section("contacts")]
    if missing:
        sync_contacts(client, missing, sync_reason)
    returned = {_s(r.get(1)) for r in rooms}
    for rid in ids:
        if rid not in returned:
            client.local.put("rooms", rid, None)
    for r in rooms:
        rid = _s(r.get(1))
        client.local.put("rooms", rid, {"mid": rid, "memberMids": [_s(m) for m in (r.get(40) or [])],
                                        "notificationDisabled": bool(r.get(31))})
        if db is not None:
            db.ensure_chat(rid)


# sh2.e.f: Integer.MAX_VALUE retries for switch cases 1-4 while initial_full_sync_prepared
UNLIMITED_WHEN_INITIAL = {"profile", "multi_profile", "extended_profile", "settings"}
RETRY_LIMIT_KEY, RETRY_LIMIT_DEFAULT = "function.sync.category_sync_max_retry_count", 10   # nh5.h0 / p2


class FullSyncNotImplemented(RuntimeError):
    def __init__(self, missing: dict):
        self.missing = missing
        super().__init__("full sync not run (no request sent): " + "; ".join(f"{k}: {v}" for k, v in missing.items()))


def classify(e: Exception) -> str:
    """th2.c0.a.a(Throwable)."""
    code = getattr(e, "code", None)
    if isinstance(e, NativeError) and code == NOT_AVAILABLE_API:
        return DEGRADED
    if isinstance(e, (httpx.TransportError, OSError)):
        return RETRYABLE
    if isinstance(e, NativeError) and code == MUST_REFRESH_V3_TOKEN:
        return RETRYABLE
    return CRITICAL


class FullSync:
    def __init__(self, client, db: AndroidLocalDB):
        self.client, self.db = client, db

    # ── categories (all 確認, see the audit) ──

    def profile(self):
        """th2.r → dw3.b.d(FULL_SYNC) → fw3.a / ew3.l: getProfile {1: 4}; stored as the local profile."""
        p = self.client.get_profile(SYNC_REASON_FULL_SYNC)
        if p:
            self.client.local.save_profile(p)

    # Categories only other features read (no MCP tool does): extended_profile (getExtendedProfile),
    # general_storage_settings (bulkGetSetting), announcement (getChatRoomAnnouncementsBulk),
    # chat_room_bgm (getChatRoomBGMs), message_request_box (getMessageRequestBoxList). They send
    # nothing and count as Success, so the executor's state machine is unchanged (NOT_SYNCED).

    def settings(self):
        """th2.a0 → rh5.n.c(FULL_SYNC) → rh5.q: getSettings {1: 4} (impl.b3)."""
        self.client.get_settings(SYNC_REASON_FULL_SYNC)

    def contact(self):
        """th2.e → contact.q: FRIEND, RECOMMENDATION, BLOCKED one after the other (contact.c.B):
        ids from the server (FRIEND: getUserFriendIds + getBotFriendIds in parallel, blockStatus 0;
        RECOMMENDATION: getUserRecommendIds; BLOCKED: getUserBlockIds + getBotBlockIds, deleteFilter
        2), ∪ the local mids of that category, getContactsV3 (4) for all of them but self. (The app's
        FRIEND step then sends getContactCalendarEvents for birthdays: not sent here.)"""
        from concurrent.futures import ThreadPoolExecutor
        local = self.client.local

        def both(m1, m2, f2):
            with ThreadPoolExecutor(2) as ex:
                a, b = ex.submit(relation_ids, self.client, m1, f2), ex.submit(relation_ids, self.client, m2, f2)
                return list(dict.fromkeys(a.result() + b.result()))   # user first, as the fold
        steps = (("FRIEND", lambda: both("getUserFriendIds", "getBotFriendIds", 0), FRIEND_LOCAL),
                 ("RECOMMENDATION", lambda: relation_ids(self.client, "getUserRecommendIds", 0), RECOMMENDATION_LOCAL),
                 ("BLOCKED", lambda: both("getUserBlockIds", "getBotBlockIds", 2), BLOCKED_LOCAL))
        for name, fetch, local_status in steps:
            server = fetch()
            mine = {m for m, c in local.section("contacts").items()
                    if isinstance(c, dict) and c.get("contactStatus") in local_status}
            targets = list(dict.fromkeys(list(server) + sorted(mine)))      # server ∪ local (c.java:1151)
            sync_contacts(self.client, targets, SYNC_REASON_FULL_SYNC)

    def group(self):
        """th2.h → xm3.u0 / c1: Joined then Invited; getAllChatMids {1 {1 joined, 2 invited}, 2 4},
        ∪ the local groups of that membership, then sync_groups (getChats …)."""
        local = self.client.local
        for joined in (True, False):
            res = self.client.call("getAllChatMids", [[12, 1, [[2, 1, joined], [2, 2, not joined]]],
                                                      [8, 2, SYNC_REASON_FULL_SYNC]]) or {}
            from ..native.transport import _s
            server = [_s(m) for m in (res.get(1) if joined else res.get(2)) or []]
            want = "MEMBER" if joined else "INVITED"
            mine = [m for m, g in local.section("groups").items()
                    if isinstance(g, dict) and g.get("_membership", "MEMBER") == want]
            sync_groups(self.client, list(dict.fromkeys(server + mine)), SYNC_REASON_FULL_SYNC)

    # ── message (th2.l → am3.i / am3.t / am3.r) ──

    def _chat_messages(self, box) -> set:
        """ke8.b1: getPreviousMessagesV2WithRequest {2 {1 chat, 2 {1 deliveredTime, 2 id}, 3 100,
        6 lastOpRevision}, 3 4}, anchor (MAX, MAX) then (last deliveredTime, last id − 1), until a
        page comes back empty; every message goes through h0.r and is decrypted (lh8.k.d / b, keys
        local first) and stored. Returns the senders."""
        from ..native import structs as ST
        from .push import background_negotiation
        rev = self.db.sync_state()["local_revision"]
        anchor = (LONG_MAX, LONG_MAX)
        senders = set()
        while True:
            res = self.client.call("getPreviousMessagesV2WithRequest", [
                [12, 2, [[11, 1, box["id"]], [12, 2, [[10, 1, anchor[0]], [10, 2, anchor[1]]]], [8, 3, 100],
                         [10, 6, rev]]], [8, 3, SYNC_REASON_FULL_SYNC]])
            page = [ST.struct(m, "Message") for m in res or []]
            if not page:
                return senders
            for m in page:
                background_negotiation(self.client, m)
                e2ee = getattr(self.client, "e2ee", None)
                if m.get("chunks") and e2ee is not None:
                    try:
                        m = e2ee.decrypt_message(m)
                    except Exception as e:                 # noqa: BLE001 — stored undecrypted
                        m = {**m, "_e2eeError": str(e)}
                self.db.add_message(box["id"], m, count_unread=False)
                if m.get("from"):
                    senders.add(m["from"])
            last = page[-1]
            anchor = (int(last.get("deliveredTime") or 0), int(last.get("id") or 0) - 1)

    def _messages_of(self, boxes) -> None:
        """ke8.d1: each chat its own job, at most 2 at a time (ke8.z.V = Semaphore(2)); at the end of a
        chat the senders' missing contacts (yl3.f.b1 → contact.c.C; errors only logged)."""
        from concurrent.futures import ThreadPoolExecutor

        def one(box):
            senders = self._chat_messages(box)
            try:
                missing = [m for m in senders if m not in self.client.local.section("contacts")]
                if missing:
                    sync_contacts(self.client, missing, SYNC_REASON_FULL_SYNC)
            except Exception:                              # noqa: BLE001
                pass
        with ThreadPoolExecutor(2) as ex:
            for f in [ex.submit(one, b) for b in boxes]:
                f.result()

    def _supplementary(self, boxes) -> None:
        """am3.s: rooms (getRoomsV2 {2 ids}, then the members' missing contacts), the 1:1 peers'
        missing contacts, the groups that are not stored (sync_groups) — three jobs in parallel."""
        from concurrent.futures import ThreadPoolExecutor
        users = [b["id"] for b in boxes if b["type"] == 1]
        rooms = [b["id"] for b in boxes if b["type"] == 2]
        groups = [b["id"] for b in boxes if b["type"] == 3 and b["id"] not in self.client.local.section("groups")]

        def do_users():
            missing = [m for m in users if m not in self.client.local.section("contacts")]
            if missing:
                sync_contacts(self.client, missing, SYNC_REASON_FULL_SYNC)
        with ThreadPoolExecutor(3) as ex:
            jobs = [ex.submit(sync_rooms, self.client, self.db, rooms, SYNC_REASON_FULL_SYNC), ex.submit(do_users)]
            if groups:
                jobs.append(ex.submit(sync_groups, self.client, groups, SYNC_REASON_FULL_SYNC))
            errors = []
            for j in jobs:
                try:
                    j.result()
                except Exception as e:                     # noqa: BLE001
                    errors.append(e)
            if errors:
                raise errors[0]

    def message(self):
        """am3.i: getMessageBoxes {2 {1 minChatId (from the 2nd page), 3 true, 4 100, 5 false, 6 0,
        8 lastOpRevision}, 3 4} page by page (next minChatId = the last box while hasNext); boxes of
        USER / ROOM / GROUP in groups of 10 (am3.b.p); per group messages and supplementary data in
        parallel (am3.r), then the chat rows (am3.b.f / g)."""
        from concurrent.futures import ThreadPoolExecutor
        from ..native import structs as ST
        kinds = {0: 1, 1: 2, 2: 3}                           # kd USER / ROOM / GROUP → gm3.d.a
        # th2.l / sh2.e.g: a resumed message category starts at the last synchronized chat
        # (InProgress(lastSynchronizedChatId), stored by sh2.e after every group of 10)
        min_chat = self.client.local.section("fullSyncProgress").get("message")
        while True:
            rev = self.db.sync_state()["local_revision"]
            req = ([[11, 1, min_chat]] if min_chat is not None else []) + [
                [2, 3, True], [8, 4, 100], [2, 5, False], [8, 6, 0], [10, 8, rev]]
            res = self.client.call("getMessageBoxes", [[12, 2, req], [8, 3, SYNC_REASON_FULL_SYNC]]) or {}
            raw = res.get(1) or []
            boxes = []
            for r in raw:
                b = ST.struct(r, "MessageBox") or {}
                t = kinds.get(b.get("midType"))
                if t is None or not b.get("id"):
                    continue
                last = b.get("lastDeliveredMessageId") or {}
                boxes.append({"id": b["id"], "type": t, "lastSeen": int(b.get("lastSeenMessageId") or 0),
                              "delivered": last.get("deliveredTime"), "hidden": isinstance(r, dict) and 10 in r})
            for i in range(0, len(boxes), 10):
                group = boxes[i:i + 10]
                with ThreadPoolExecutor(2) as ex:
                    a, b = ex.submit(self._messages_of, group), ex.submit(self._supplementary, group)
                    a.result(), b.result()
                for box in group:
                    self.db.write_synced_chat(box["id"], box["type"], box["lastSeen"], box["delivered"], box["hidden"])
                self.client.local.put("fullSyncProgress", "message", group[-1]["id"])
            if not res.get(2) or not raw:
                self.client.local.put("fullSyncProgress", "message", None)
                return
            from ..native.transport import _s
            last_raw = raw[-1] if isinstance(raw[-1], dict) else {}
            min_chat = _s(last_raw.get(1))

    def read_count(self):
        """ij8.d → ij8.e.b: getMessageReadRange {2 ids (10 per call, all local chats), 3 4}; stored
        only when every call succeeded."""
        from ..native import structs as ST
        chats = self.db.chat_ids()
        got = []
        for i in range(0, len(chats), 10):
            res = self.client.call("getMessageReadRange", [[15, 2, [11, chats[i:i + 10]]],
                                                           [8, 3, SYNC_REASON_FULL_SYNC]])
            got += [ST.struct(r, "TMessageReadRange") for r in res or []]
        for item in got:
            if item and item.get("chatId"):
                self.client.local.save_read_ranges(item["chatId"], item.get("ranges") or {})

    def lyp_premium_user_status(self):
        """th2.j: the LINE Premium status (getPremiumStatus / getLinePremiumStatus, getDataRetention),
        ServiceDegraded in the app without function.premium.common.service. No MCP tool reads it:
        always ServiceDegraded here, no request."""
        return DEGRADED

    def multi_profile(self):
        """th2.o: sub-profiles (getProfiles / getUsersMappedByProfile on /PFS4), ServiceDegraded in
        the app without a premium subscription. No MCP tool reads it: always ServiceDegraded here,
        no request."""
        return DEGRADED

    def gcs(self):
        """th2.g → ui2.c.b (invalidatePages): marks every cached GCS page due locally; no request."""

    def ai_assistant_subscription_status(self):
        """th2.a: aibilling.g.a() only enqueues a WorkManager job and returns Success; the worker's
        REST call is not part of the full sync (not done here)."""

    def ai_subscription_status(self):
        """th2.b: same as above (cp0.g.a(), AiSubscriptionStatusSyncWorker)."""

    def premium_backup_status(self):
        """th2.q: vw4.d.I() needs qa0.e0.g() == PRIMARY; a tablet gets ServiceDegraded, no request."""
        return DEGRADED

    def scheduled_message(self):
        """th2.t:124-125: not PRIMARY → ServiceDegraded, no request."""
        return DEGRADED

    NOT_SYNCED = ("extended_profile", "general_storage_settings", "announcement", "chat_room_bgm",
                  "message_request_box")
    IMPLEMENTED = ("profile", "settings", "contact", "group", "message", "read_count",
                   "lyp_premium_user_status", "multi_profile", "gcs",
                   "ai_assistant_subscription_status", "ai_subscription_status", "premium_backup_status",
                   "scheduled_message")

    def _retry_limit(self) -> int:
        """r2.a().A().b(): FullSyncConfiguration.syncMaxRetryCount (configuration
        function.sync.category_sync_max_retry_count, default 10); a category runs while its
        retry_count is not above it."""
        try:
            return int(str(self.client.state.current.get(RETRY_LIMIT_KEY, RETRY_LIMIT_DEFAULT)).strip())
        except (AttributeError, ValueError):
            return RETRY_LIMIT_DEFAULT

    # ── executor (sh2.e.b / e / f) ──

    def run(self) -> dict:
        pending = self.db.full_sync()
        if not pending or not pending["categories"]:
            return {"ran": [], "result": "nothing pending"}
        cats = [c for c in FULL_SYNC_CATEGORIES if c in pending["categories"]]
        missing = {c: MISSING.get(c, "not traced") for c in cats
                   if c not in self.IMPLEMENTED and c not in self.NOT_SYNCED}
        if missing:
            raise FullSyncNotImplemented(missing)
        progress = {c: dict(v) for c, v in (pending.get("progress") or {}).items()}
        initial = self.db.sync_state()["initial_full_sync_prepared"]
        limit = self._retry_limit()
        results, left = {}, list(pending["categories"])

        def save():
            self.db.save_full_sync(pending["next_local_revision"], pending["trigger_reasons"], left, progress)
        for c in cats:
            st = progress.setdefault(c, {"retry": 0, "api": True})
            cap = 2 ** 31 - 1 if initial and c in UNLIMITED_WHEN_INITIAL else limit
            if st["retry"] > cap or not st["api"]:        # sh2.e.f: skipped (null), not a failure
                results[c] = "skipped"
                continue
            try:
                r = SUCCESS if c in self.NOT_SYNCED else (getattr(self, c)() or SUCCESS)
            except Exception as e:                       # noqa: BLE001 — mapped like th2.c0.a.a
                r = classify(e)
                if r == RETRYABLE and getattr(e, "code", None) == MUST_REFRESH_V3_TOKEN:
                    try:
                        self.client._forced_refresh()
                    except Exception:
                        pass
            results[c] = r
            if r == SUCCESS:
                left.remove(c)
                progress.pop(c, None)
                # ours: when each category last completed, so the read paths know the local
                # contact / group tables were filled (the app always reads them, filled or not)
                try:
                    import time as _t
                    self.client.local.put("fullSyncDone", c, int(_t.time() * 1000))
                except Exception:                        # noqa: BLE001
                    pass
            elif r == DEGRADED:                          # sh2.e.i: is_api_available false
                st["api"] = False
            elif r == CRITICAL:                          # sh2.e.i: retry_count + 1
                st["retry"] += 1
            if r in (RETRYABLE, CRITICAL):               # sh2.i: the flow stops here
                save()
                return {"ran": list(results), "results": results, "result": "failure"}
        save()
        self.db.update_sync_state(local_revision=pending["next_local_revision"],
                                  initial_full_sync_prepared=False, other_full_sync_requested=False)
        return {"ran": list(results), "results": results, "result": "success"}
