"""
LINE for Mac: keeping the local friends / groups cache current from received operations
(AUDIT_MAC_OPS_CACHE.md). The app keeps contacts and groups in its local database; between full
syncs it changes them only from the operations of /S4 and /SYNC4 sync answers, through two merge
tasks fed by the session's operation dispatch (ISessionEvent slot 0x30, onSessionOperationsReceived):

ContactService (op handler 0x101ffa6b4, ISessionEvent thunk 0x101ffaaa4) → ContactMergeTask
  accepted op types (0x101fe2f70): 2 NOTIFIED_UPDATE_PROFILE, 4 ADD_CONTACT, 6 BLOCK_CONTACT,
  7 UNBLOCK_CONTACT, 8 NOTIFIED_RECOMMEND_CONTACT, 33 NOTIFIED_UNREGISTER_USER, 49 UPDATE_CONTACT
  (and the internal 1000, below). The mid is param1 (0x101ffa8a0 → 0x102e40b08); type 2 for the
  own mid is dropped (ProfileService isMyMid, 0x101ffa7a4 → 0x102390964).
  mergeOperation (0x101fe37d4): 33 only marks the contact unregistered (status 3, 0x101fe3c34), no
  request; 7 asks the server only when the local contact is blocked (isBlockStatus 2/4/6,
  0x101fe2b1c); every other type queues the mid (addSyncContactQueue 0x101fe4bd0, once per mid
  and task: syncDone / waitingSync, 0x101fe4bfc–0x101fe4c14) under syncReason 3 OPERATION
  (7 for the internal op 1000, 0x101fe4d84–0x101fe4d90).
  The queue (map syncReason → mids, 0x101fe3ecc) goes to ContactManager::requestGetContacts
  (0x101fd70a4): RelationService getContactsV3 on /RE4, batches of limit.sync.contacts (default
  100, 0x101fd7b04), pargs {1: {1 list<{1 targetUserMid}>, 2 syncReason, 3 checkUserStatusStrictly
  = reason in (5, 6)}} (0x101fd73e4–0x101fd742c); "use_getcontacts_v3" == "N" takes the legacy
  path (0x101fd4138 → 0x101fd76f0), not done here.
  processGetContactsResponse (0x101fe73a4): every returned entry replaces the contact
  (0x101fe21d8); a requested mid the answer lacks is stored as unregisteredContact
  (0x101fe783c–0x101fe78f4).

GroupService (op handler 0x102038a78, thunk 0x102038ecc) → GroupMergeTask
  accepted (0x102038c74): 33, 120–133, 138 (and internal 1024 / 1025). Operation copy
  (0x10205f8ec): +0x10 param1 (chat mid), +0x28 param2, +0x40 param3, +0x58 createdTime; mid
  lists in param2 / param3 are split on "\\x1e" (0x1027b82d4).
  Dispatch (0x10212c2a0), after getting the group (0x10212d968; a group not in the local
  database is fetched, 0x102132d6c → syncGroup):
    33                  every local group: remove param1 from members and invitees (0x10212d2a8 →
                        mergeLeaveFromUnregisterUser 0x10212f6d4)
    138 CHAT_META_SYNC_ALL  getChats for every live, not already syncing group, batches of
                        limit.sync.groups (default 10) (doChatMetaSyncAll 0x10212d398)
    120 CREATE_CHAT     alive (0x10212dfdc) + syncGroup
    121 / 122 UPDATE_CHAT / NOTIFIED_UPDATE_CHAT   syncGroup (+ mergeUpdate 0x10212e150)
    123 / 124 INVITE_INTO_CHAT / NOTIFIED_…   mergeInvite 0x10212e844
    125 / 126 CANCEL_CHAT_INVITATION / NOTIFIED_…   0x10212f3a8
    127 / 131 DELETE_SELF_FROM_CHAT / REJECT_CHAT_INVITATION   dead (0x10212e10c)
    128 NOTIFIED_DELETE_SELF_FROM_CHAT   0x10212f1d4
    129 / 130 ACCEPT_CHAT_INVITATION / NOTIFIED_…   0x10212ef5c
    132 / 133 DELETE_OTHER_FROM_CHAT / NOTIFIED_…   0x10212e508
  syncGroup (0x10212dc34): once per group and task, GroupService 0x1020352e0 → getChats on /S4
  {1: {1 [chat mid], 2 withMembers true, 3 withInvitees true}, 2 syncReason 3}; the batched
  0x102035004 for 138 sends the same with several chat mids.
  Local member edits are skipped while the group is being fetched (0x102137fa4 true: byte5
  syncGroup set); the fetched Chat then replaces the group.
  After merging (processGroupMergeInfo 0x1021397cc): own mid neither member nor invitee → "NOT
  MY GROUP", dead (0x102139908); both → removed from the invitees (0x102139a28). Dead groups are
  stored inactive (0x10203548c(active = !dead && …)): here dropped from the member / invited
  lists, the group data kept.
  Mids the merges touch (addUnknownMid 0x10212fcc8) that have no local contact or an
  unregistered one go to ContactService::getContacts (checkUnknownContacts 0x10212c900 →
  0x101ff126c) → ContactMergeTask op 1000 (0x101fef840; own mid skipped) → getContactsV3 with
  syncReason 7.

Not done (see AUDIT_MAC_OPS_CACHE.md): the chat rows the app creates for group events
(processPostOperation 0x10213a488), rooms (RoomMergeTask, op 20–24 / 60 / 61), the legacy
contact path, getBuddyDetail (no request in the operation path).
"""

from __future__ import annotations

from . import sync_cache
from .transport import _s

RELATION_PATH = "/RE4"
SYNC_REASON_OPERATION = 3          # addSyncContactQueue 0x101fe4d84 / syncGroup 0x10212de08
SYNC_REASON_CONTACT_INTERNAL = 7   # op 1000 (0x101fe4d88), unknown group mids
CFG_USE_CONTACTS_V3 = "function.client_internal.use_getcontacts_v3"
CFG_CONTACTS_BATCH, DEFAULT_CONTACTS_BATCH = "limit.sync.contacts", 100
CFG_GROUPS_BATCH, DEFAULT_GROUPS_BATCH = "limit.sync.groups", 10

CONTACT_OPS = (2, 4, 6, 7, 8, 33, 49)                            # 0x101fe2f70
GROUP_OPS = (33, 138) + tuple(range(120, 134))                   # 0x102038c74
MID_SEP = "\x1e"                                                 # 0x1027b82d4
BLOCK_KEYS = ("userBlock", "botBlock")
FRIEND_KEYS = ("userFriend", "botFriend")


def _int_config(cfg: dict, key: str, default: int) -> int:
    try:
        n = int(str(cfg.get(key, "")).strip())
    except ValueError:
        return default
    return n if n > 0 else default


def _split(v) -> list[str]:
    return [m for m in _s(v or "").split(MID_SEP) if m]


def _gx(chat: dict) -> dict:
    """groupExtra of a cached Chat, created when missing (for local edits)."""
    if not isinstance(chat.get("extra"), dict):
        chat["extra"] = {}
    gx = chat["extra"].get("groupExtra")
    if not isinstance(gx, dict):
        gx = chat["extra"]["groupExtra"] = {}
    for k in ("memberMids", "inviteeMids"):
        if not isinstance(gx.get(k), dict):
            gx[k] = {}
    return gx


def _mi(chat) -> tuple[dict, dict]:
    """(members, invitees) of a cached Chat, read only."""
    gx = ((chat or {}).get("extra") or {}).get("groupExtra") or {}
    return gx.get("memberMids") or {}, gx.get("inviteeMids") or {}


def is_blocked(data: dict, mid: str) -> bool:
    ids = data.get("contactIds") or {}
    if any(mid in (ids.get(k) or []) for k in BLOCK_KEYS):
        return True
    return bool(((data.get("contacts") or {}).get(mid) or {}).get("isBlocked"))


def has_contact(data: dict, mid: str) -> bool:
    """ContactService::getContacts asks the server only for a mid without a local contact or with
    an unregistered one (0x101ff13dc–0x101ff13f8)."""
    ct = (data.get("contacts") or {}).get(mid)
    return bool(ct) and not ct.get("unregistered")


class _Group:
    """GroupMergeInfo state of one group for this answer (byte5 syncing, byte6 dead)."""
    def __init__(self, mid: str):
        self.mid, self.syncing, self.dead = mid, False, False


def plan(data: dict, ops: list[dict], my_mid: str) -> dict:
    """What the merge tasks request for these operations, from the cached state:
    {"contacts": mids for getContactsV3 syncReason 3, "groups": chat mids, one getChats each,
     "metaGroups": chat mids for the batched getChats of op 138, "unknown": mids for
     getContactsV3 syncReason 7}. Pure; apply() makes the local edits after the answers."""
    contacts, seen_c = [], set()
    groups: dict[str, _Group] = {}
    sync_groups: list[str] = []
    unknown: list[str] = []
    meta = False
    chats = data.get("chats") or {}

    def queue_contact(mid):
        if mid and mid not in seen_c:                  # syncDone / waitingSync (0x101fe4bfc)
            seen_c.add(mid)
            contacts.append(mid)

    def sync(g):
        if not g.syncing:                              # once per group (0x10212dc88–0x10212dcc4)
            g.syncing = True
            sync_groups.append(g.mid)

    def info(cid):
        g = groups.get(cid)
        if g is None:
            g = groups[cid] = _Group(cid)
            if cid not in chats:                       # not in the local database (0x102132d6c)
                sync(g)
        return g

    def add_unknown(mid):
        if mid and mid not in unknown:
            unknown.append(mid)

    for op in ops or []:
        t = int(op.get("type") or 0)
        p1, p2, p3 = _s(op.get("param1") or ""), op.get("param2"), op.get("param3")
        if t in CONTACT_OPS and p1:
            if t == 2 and p1 == my_mid:
                pass                                   # own profile (isMyMid, 0x101ffa7a4)
            elif t == 33:
                pass                                   # status 3 only (0x101fe3c2c)
            elif t == 7 and not is_blocked(data, p1):
                pass                                   # isBlockStatus false (0x101fe3adc)
            else:
                queue_contact(p1)
        if t not in GROUP_OPS:
            continue
        if t == 33:
            for chat in chats.values():                # mergeLeaveFromUnregisterUser
                if p1 and p1 in _mi(chat)[0]:
                    add_unknown(p1)                    # removed from the members (0x10212f74c)
            continue
        if t == 138:
            meta = True
            continue
        if not p1:
            continue
        g = info(p1)
        members, invitees = _mi(chats.get(p1))
        if t == 120:
            g.dead = False
            sync(g)
        elif t in (121, 122):
            sync(g)
        elif t in (127, 131):
            g.dead = True
        elif t in (123, 124):                          # mergeInvite
            g.dead = False
            actor, mids = (_s(p2 or ""), _split(p3)) if t == 124 else (my_mid, _split(p2))
            ok = False
            for m in mids:
                if g.syncing or (m not in members and m not in invitees):
                    add_unknown(m)                     # 0x10212eb6c
                    ok = True
            if ok:
                add_unknown(actor)                     # 0x10212ed94
        elif t in (129, 130):                          # 0x10212ef5c
            g.dead = False
            m = _s(p2 or "") if t == 130 else my_mid
            if t == 130 and (g.syncing or m not in members):
                add_unknown(m)                         # 0x10212f078
        elif t in (125, 126):                          # 0x10212f3a8
            actor, mids = (_s(p2 or ""), _split(p3)) if t == 126 else (my_mid, _split(p2))
            ok = False
            for m in mids:
                if g.syncing or m in invitees:
                    add_unknown(m)                     # 0x10212f520
                    ok = True
            if ok:
                add_unknown(actor)                     # 0x10212f600
        elif t == 128:                                 # 0x10212f1d4
            m = _s(p2 or "")
            if g.syncing or m in members:
                add_unknown(m)                         # 0x10212f25c
        elif t in (132, 133):                          # 0x10212e508
            actor, mids = (_s(p2 or ""), _split(p3)) if t == 133 else (my_mid, _split(p2))
            for m in mids:
                if g.syncing or m in members:
                    add_unknown(m)                     # 0x10212e6a0
            add_unknown(actor)                         # 0x10212e774, unconditional
    meta_groups = []
    if meta:                                           # doChatMetaSyncAll: skip dead / syncing
        cm = data.get("chatMids") or {}
        for cid in list(cm.get("member") or []) + list(cm.get("invited") or []):
            g = groups.get(cid)
            if cid in meta_groups or (g is not None and (g.dead or g.syncing)):
                continue                               # 0x10212d508 / 0x10212d568
            meta_groups.append(cid)
    unk = [m for m in unknown if m != my_mid and m not in seen_c and not has_contact(data, m)]
    return {"contacts": contacts, "groups": sync_groups, "metaGroups": meta_groups, "unknown": unk}


def _categorize(ids: dict, mid: str, entry: dict) -> list[str]:
    """friendDetail (4) / blockDetail (5) unions of a ContactEntryV3: 1 user, 2 bot, 3 not."""
    friend = entry.get(4) if isinstance(entry.get(4), dict) else {}
    block = entry.get(5) if isinstance(entry.get(5), dict) else {}
    want = {"userFriend": 1 in friend, "botFriend": 2 in friend,
            "userBlock": 1 in block, "botBlock": 2 in block}
    for key, on in want.items():
        lst = ids.setdefault(key, [])
        if on and mid not in lst:
            lst.append(mid)
        elif not on and mid in lst:
            lst.remove(mid)
    return [k for k, lst in ids.items() if mid in (lst or [])]


def apply(data: dict, ops: list[dict], my_mid: str, entries: dict, requested: list[str],
          fetched_chats: dict, syncing: set) -> bool:
    """Make the merge tasks' local changes on `data`: the operations in order, then the answers
    (getContactsV3 entries by mid, the mids those requests asked for, fetched Chats by chat mid,
    the chat mids that were being fetched)."""
    from .fullsync import contact_from_v3
    changed = False
    contacts = data.setdefault("contacts", {})
    chats = data.setdefault("chats", {})
    cm = data.setdefault("chatMids", {})
    member, invited = cm.setdefault("member", []), cm.setdefault("invited", [])
    state: dict[str, dict] = {}

    def st(cid):
        return state.setdefault(cid, {"dead": False, "alive": False})

    for op in ops or []:
        t = int(op.get("type") or 0)
        p1, p2, p3 = _s(op.get("param1") or ""), op.get("param2"), op.get("param3")
        ctime = int(op.get("createdTime") or 0)
        if t == 33 and p1:
            ct = contacts.setdefault(p1, {"mid": p1})
            ct["unregistered"] = True                  # ContactMergeTask status 3 (0x101fe3c34)
            for cid, chat in chats.items():            # mergeLeaveFromUnregisterUser
                if p1 in _mi(chat)[0] or p1 in _mi(chat)[1]:
                    gx = _gx(chat)
                    gx["memberMids"].pop(p1, None)
                    gx["inviteeMids"].pop(p1, None)
                    st(cid)
            changed = True
            continue
        if t not in GROUP_OPS or t == 138 or not p1:
            continue
        s = st(p1)
        if t == 120:
            s["alive"], s["dead"] = True, False
            continue
        if t in (121, 122):
            continue
        if t in (127, 131):
            s["dead"], s["alive"] = True, False
            continue
        if p1 in syncing or p1 not in chats:
            if t in (123, 124, 129, 130):
                s["alive"], s["dead"] = True, False
            continue                                   # replaced by the fetched Chat
        gx = _gx(chats[p1])
        if t in (123, 124):
            s["alive"], s["dead"] = True, False
            mids = _split(p3) if t == 124 else _split(p2)
            for m in mids:
                if m not in gx["memberMids"] and m not in gx["inviteeMids"]:
                    gx["inviteeMids"][m] = ctime       # 0x10212ff8c
                    changed = True
        elif t in (129, 130):
            m = _s(p2 or "") if t == 130 else my_mid
            if m and m not in gx["memberMids"]:
                gx["memberMids"][m] = ctime            # 0x10212ff48
            gx["inviteeMids"].pop(m, None)             # 0x10212fdf4
            s["alive"], s["dead"] = True, False
            changed = True
        elif t in (125, 126):
            for m in (_split(p3) if t == 126 else _split(p2)):
                if gx["inviteeMids"].pop(m, None) is not None and m == my_mid:
                    s["dead"] = True                   # 0x10212f550
                changed = True
        elif t == 128:
            m = _s(p2 or "")
            gx["memberMids"].pop(m, None)
            gx["inviteeMids"].pop(m, None)
            changed = True
        elif t in (132, 133):
            for m in (_split(p3) if t == 133 else _split(p2)):
                gx["inviteeMids"].pop(m, None)
                if gx["memberMids"].pop(m, None) is not None and m == my_mid:
                    s["dead"] = True                   # 0x10212e6d0
                changed = True

    for cid, chat in (fetched_chats or {}).items():   # onGetGroup / onGetGroups: the server's Chat
        chats[cid] = sync_cache.to_json(chat)
        st(cid)
        changed = True

    for cid, s in state.items():                       # processGroupMergeInfo
        chat = chats.get(cid)
        dead = s["dead"]
        if chat is not None and not dead:
            gx = _gx(chat)
            in_m, in_i = my_mid in gx["memberMids"], my_mid in gx["inviteeMids"]
            if in_m and in_i:
                gx["inviteeMids"].pop(my_mid, None)    # 0x102139a28
                in_i = False
            if not in_m and not in_i:
                dead = True                            # NOT MY GROUP (0x102139908)
        new_m = chat is not None and not dead and my_mid in _gx(chat)["memberMids"]
        new_i = chat is not None and not dead and not new_m and my_mid in _gx(chat)["inviteeMids"]
        for lst, on in ((member, new_m), (invited, new_i)):
            if on and cid not in lst:
                lst.append(cid)
                changed = True
            elif not on and cid in lst:
                lst.remove(cid)
                changed = True

    ids = data.setdefault("contactIds", {})
    for mid in requested or []:                        # processGetContactsResponse
        e = (entries or {}).get(mid)
        if e is None:
            ct = contacts.setdefault(mid, {"mid": mid})
            ct["unregistered"] = True                  # 0x101fe783c–0x101fe78f4
        else:
            ct = contact_from_v3(e)
            ct["categories"] = _categorize(ids, mid, e)
            contacts[mid] = ct
        changed = True
    return changed


def _request_contacts(client, cfg: dict, mids: list[str], reason: int, log: list) -> tuple[dict, list]:
    """ContactManager::requestGetContacts (0x101fd70a4): getContactsV3 batches. Returns
    ({mid: entry}, the mids of the batches that answered)."""
    from . import structs as ST
    if not mids:
        return {}, []
    if str(cfg.get(CFG_USE_CONTACTS_V3, "")).strip().upper() == "N":
        log.append(f"getContactsV3 not sent ({CFG_USE_CONTACTS_V3} is \"N\": legacy path)")
        return {}, []
    n = _int_config(cfg, CFG_CONTACTS_BATCH, DEFAULT_CONTACTS_BATCH)
    entries, answered = {}, []
    for i in range(0, len(mids), n):
        chunk = mids[i:i + n]
        req = [[15, 1, [12, [[[11, 1, m]] for m in chunk]]], [8, 2, reason], [2, 3, reason in (5, 6)]]
        try:
            res = ST.struct(client.call("getContactsV3", [[12, 1, req]], path=RELATION_PATH),
                            "GetContactsV3Response") or {}
        except Exception as e:                         # noqa: BLE001 — "getContacts failed": not retried
            log.append(f"getContactsV3 failed: {e}")
            continue
        for e in res.get("responses") or []:
            if isinstance(e, dict) and e.get(1):
                entries[_s(e.get(1))] = e
        answered += chunk
    return entries, answered


def _request_chats(client, chat_mids: list[str], log: list) -> dict:
    from . import structs as ST
    try:
        r = client.call("getChats", [[12, 1, [[15, 1, [11, chat_mids]], [2, 2, True], [2, 3, True]]],
                                     [8, 2, SYNC_REASON_OPERATION]])
    except Exception as e:                             # noqa: BLE001
        log.append(f"getChats failed: {e}")
        return {}
    out = {}
    for chat in (ST.struct(r, "GetChatsResponse") or {}).get("chats") or []:
        if isinstance(chat, dict) and chat.get("chatMid"):
            out[chat["chatMid"]] = chat
    return out


def update_from_ops(client, ops: list[dict], lock=None) -> dict | None:
    """Apply one sync answer's operations to the cache file of this client (LINE for Mac), with
    the requests the app makes for them. Nothing is done before a full sync filled the cache
    (the app's local database). Returns a summary, or None when nothing applied."""
    if not any(int(op.get("type") or 0) in CONTACT_OPS + GROUP_OPS for op in ops or []):
        return None
    path = client.cache_path()
    data = sync_cache.load(path)
    if not data.get("steps"):
        return None
    my_mid = client.mid
    cfg = (data.get("configurations") or {}).get("configMap") or {}
    p = plan(data, ops, my_mid)
    log: list[str] = []
    entries, answered = _request_contacts(client, cfg, p["contacts"], SYNC_REASON_OPERATION, log)
    fetched: dict = {}
    for cid in p["groups"]:                            # syncGroup: one getChats per group
        fetched.update(_request_chats(client, [cid], log))
    if p["metaGroups"]:
        n = _int_config(cfg, CFG_GROUPS_BATCH, DEFAULT_GROUPS_BATCH)
        for i in range(0, len(p["metaGroups"]), n):
            fetched.update(_request_chats(client, p["metaGroups"][i:i + n], log))
    unknown = [m for m in p["unknown"] if m not in answered]
    e2, a2 = _request_contacts(client, cfg, unknown, SYNC_REASON_CONTACT_INTERNAL, log)
    entries.update(e2)
    syncing = set(p["groups"]) | set(p["metaGroups"])

    def commit():
        fresh = sync_cache.load(path)
        if not fresh.get("steps"):
            return False
        ok = apply(fresh, ops, my_mid, entries, answered + a2, fetched, syncing)
        fresh["opsUpdate"] = {"contacts": answered + a2, "groups": sorted(fetched), "errors": log}
        sync_cache.save(path, fresh)
        return ok

    if lock is not None:
        with lock:
            commit()
    else:
        commit()
    return {"contacts": p["contacts"], "unknown": unknown, "groups": p["groups"],
            "metaGroups": p["metaGroups"], "errors": log}
