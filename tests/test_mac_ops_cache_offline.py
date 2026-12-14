"""LINE for Mac offline: the cached friends / groups / members follow the contact and group
operations of sync answers (src/native/ops_cache.py, AUDIT_MAC_OPS_CACHE.md).

A fake legy decodes each TCompact request and answers getContactsV3 (/RE4) and getChats (/S4).
Checks the requests the app's ContactMergeTask / GroupMergeTask make (method, path, argument
field ids, syncReason 3 / 7, batching, dedupe, the cases that send nothing) and the local edits.
No network.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.native import config, sync_cache  # noqa: E402
from src.native import ops_cache as OC  # noqa: E402
from src.native.backend import NativeBackend  # noqa: E402
from src.native.client import NativeClient  # noqa: E402
from src.native.transport import NativeTransport  # noqa: E402
from src.common.thrift import types  # noqa: E402
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402

ME, PEER, BLOCKED = "u" + "a" * 32, "u" + "b" * 32, "u" + "9" * 32
NEW, OTHER, GONE = "u" + "c" * 32, "u" + "d" * 32, "u" + "e" * 32
G1, G2, G3, G9 = ("c" + c * 32 for c in "1239")
SEP = "\x1e"


def _fields(w, fields):
    for ftype, fid, v in fields:
        if ftype == 12:
            w.write_field_begin(types.STRUCT, fid)
            w.write_struct_begin()
            _fields(w, v)
            w.write_field_stop()
            w.write_struct_end()
        elif ftype == 15 and v[0] == 12:
            w.write_field_begin(types.LIST, fid)
            w.write_list_begin(types.STRUCT, len(v[1]))
            for item in v[1]:
                w.write_struct_begin()
                _fields(w, item)
                w.write_field_stop()
                w.write_struct_end()
        else:
            _write_struct_fields(w, [[ftype, fid, v]])


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


class Resp:
    def __init__(self, content=b"", status=200, headers=None):
        self.content, self.status_code, self.text, self.headers = content, status, "", headers or {}


class FakeLegy:
    def __init__(self):
        self.calls = []
        self.names = {PEER: "維尼", BLOCKED: "壞人", NEW: "新朋友", OTHER: "路人", GONE: "退出者"}
        self.missing = set()          # mids getContactsV3 does not answer
        self.chats = {}               # chat mid → (name, members, invitees)

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        args = _read_struct(r)
        path = url.split("legy.line-apps.com", 1)[1]
        self.calls.append((path, name, args))
        return Resp(reply(name, getattr(self, "on_" + name)(args)))

    def on_getContactsV3(self, a):
        out = []
        for t in a[1][1]:
            mid = t[1].decode()
            if mid in self.missing:
                continue
            entry = [[11, 1, mid], [8, 2, 1],
                     [12, 3, [[10, 1, 1700000000000], [11, 2, self.names.get(mid, "?")]]],
                     [12, 4, [[12, 1, []]] if mid in (PEER, NEW) else [[12, 3, []]]]]
            if mid == BLOCKED:
                entry.append([12, 5, [[12, 1, []]]])
            out.append(entry)
        return [[12, 0, [[15, 1, [12, out]]]]]

    def on_getChats(self, a):
        out = []
        for m in a[1][1]:
            cid = m.decode()
            if cid not in self.chats:
                continue
            nm, members, invitees = self.chats[cid]
            out.append([[8, 1, 1], [11, 2, cid], [11, 6, nm],
                        [12, 8, [[12, 1, [[13, 4, [11, 10, members]], [13, 5, [11, 10, invitees]]]]]]])
        return [[12, 0, [[15, 1, [12, out]]]]]

    def sent(self, name):
        return [(p, a) for p, n, a in self.calls if n == name]


def chat(cid, name, members, invitees=None):
    return {"type": 1, "chatMid": cid, "chatName": name,
            "extra": {"groupExtra": {"memberMids": dict(members), "inviteeMids": dict(invitees or {})}}}


def make(tmp: Path, steps=True, cfg=None):
    config.TOKENS_FILE = tmp / "native_tokens.json"
    fake = FakeLegy()
    c = NativeClient("TOK", ME, transport=NativeTransport(client=fake), e2ee=False)
    data = {
        "contactIds": {"userFriend": [PEER], "botFriend": [], "userBlock": [BLOCKED], "botBlock": [],
                       "userRecommend": []},
        "contacts": {PEER: {"mid": PEER, "displayName": "維尼", "isFriend": True},
                     BLOCKED: {"mid": BLOCKED, "displayName": "壞人", "isBlocked": True},
                     OTHER: {"mid": OTHER, "displayName": "路人"}},
        "chatMids": {"member": [G1, G2, G3], "invited": []},
        "chats": {G1: chat(G1, "舊名", {ME: 1, PEER: 2, OTHER: 3}, {NEW: 4}),
                  G2: chat(G2, "二", {ME: 1, PEER: 2}), G3: chat(G3, "三", {ME: 1})},
        "messageBoxes": [], "contactsStatus": "ok", "groupsStatus": "ok",
        "configurations": {"revision": 1, "configMap": dict(cfg or {})},
    }
    if steps:
        data["steps"] = {"1": {"status": "ok"}, "4": {"status": "ok"}}
    sync_cache.save(c.cache_path(), data)
    return c, fake


def op(t, p1="", p2="", p3="", rev=10):
    return {"type": t, "param1": p1, "param2": p2, "param3": p3, "revision": rev, "createdTime": 1700000001000}


def cache(c):
    return sync_cache.load(c.cache_path())


def v3_args(args):
    req = args[1]
    return [x[1].decode() for x in req[1]], req[2], req[3]


def test_add_contact_fetches_v3_reason_3_and_lists_the_friend():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(4, NEW), op(49, NEW), op(5, OTHER)])     # 5 NOTIFIED_ADD_CONTACT: not handled
        v3 = fake.sent("getContactsV3")
        assert len(v3) == 1 and v3[0][0] == "/RE4"
        assert v3_args(v3[0][1]) == ([NEW], 3, False)                  # deduped, syncReason 3
        b = NativeBackend(c)
        assert NEW in b.all_contact_ids()
        assert b.contacts([NEW])[NEW]["displayName"] == "新朋友"
        assert not fake.sent("getChats")


def test_contact_op_filters():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        # own profile (2 for ME), unblock of a contact that is not blocked, 33: nothing sent
        c._mac_merge_ops([op(2, ME), op(7, PEER), op(33, GONE)])
        assert not fake.calls
        assert cache(c)["contacts"][GONE]["unregistered"] is True
        # unblock of a blocked contact and a profile update of a friend: one batch
        c._mac_merge_ops([op(7, BLOCKED), op(2, PEER, "4")])
        assert [v3_args(a) for _, a in fake.sent("getContactsV3")] == [([BLOCKED, PEER], 3, False)]


def test_v3_batches_and_missing_mid_unregistered():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d), cfg={"limit.sync.contacts": "1"})
        fake.missing = {NEW}
        c._mac_merge_ops([op(4, NEW), op(6, PEER)])
        assert [v3_args(a)[0] for _, a in fake.sent("getContactsV3")] == [[NEW], [PEER]]
        data = cache(c)
        assert data["contacts"][NEW]["unregistered"] is True
        assert PEER in data["contactIds"]["userFriend"]


def test_legacy_contacts_switch_sends_nothing():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d), cfg={"function.client_internal.use_getcontacts_v3": "N"})
        c._mac_merge_ops([op(4, NEW)])
        assert not fake.calls
        assert "legacy" in " ".join(cache(c)["opsUpdate"]["errors"])


def test_no_full_sync_cache_nothing_sent():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d), steps=False)
        c._mac_merge_ops([op(4, NEW), op(122, G1)])
        assert not fake.calls


def test_update_chat_refetches_group_reason_3():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        fake.chats[G1] = ("新名", {ME: 1, PEER: 2}, {})
        c._mac_merge_ops([op(122, G1, PEER, "1"), op(121, G1)])
        gc = fake.sent("getChats")
        assert len(gc) == 1 and gc[0][0] == "/S4"                      # once per group
        a = gc[0][1]
        assert a[1][1] == [G1.encode()] and a[1][2] is True and a[1][3] is True and a[2] == 3
        b = NativeBackend(c)
        assert b.groups([G1])[G1]["chatName"] == "新名"


def test_accept_invitation_local_edit_and_unknown_member_reason_7():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(130, G1, NEW)])
        assert not fake.sent("getChats")                               # local merge only
        gx = cache(c)["chats"][G1]["extra"]["groupExtra"]
        assert NEW in gx["memberMids"] and NEW not in gx["inviteeMids"]
        assert [v3_args(a) for _, a in fake.sent("getContactsV3")] == [([NEW], 7, False)]
        assert NativeBackend(c).contacts([NEW])[NEW]["displayName"] == "新朋友"


def test_invite_into_unknown_group_fetches_it_into_invited():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        fake.chats[G9] = ("新群", {PEER: 1}, {ME: 2})
        c._mac_merge_ops([op(124, G9, PEER, ME)])
        assert [a[1][1] for _, a in fake.sent("getChats")] == [[G9.encode()]]
        data = cache(c)
        assert G9 in data["chatMids"]["invited"] and G9 not in data["chatMids"]["member"]
        assert not fake.sent("getContactsV3")                          # PEER is known, ME skipped
        b = NativeBackend(c)
        assert G9 in b.all_chat_mids(include_invited=True) and G9 not in b.all_chat_mids()


def test_invite_known_group_adds_invitees():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(124, G2, PEER, NEW + SEP + OTHER + SEP + PEER)])
        gx = cache(c)["chats"][G2]["extra"]["groupExtra"]
        assert set(gx["inviteeMids"]) == {NEW, OTHER}                  # PEER is a member already
        assert [v3_args(a)[0] for _, a in fake.sent("getContactsV3")] == [[NEW]]


def test_delete_other_and_leave_and_cancel():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(133, G1, GONE, PEER + SEP + OTHER), op(126, G1, PEER, NEW), op(128, G2, PEER)])
        data = cache(c)
        gx1 = data["chats"][G1]["extra"]["groupExtra"]
        assert set(gx1["memberMids"]) == {ME} and not gx1["inviteeMids"]
        assert set(data["chats"][G2]["extra"]["groupExtra"]["memberMids"]) == {ME}
        # the remover GONE has no contact: fetched with syncReason 7; PEER / OTHER / NEW? NEW too
        v3 = [v3_args(a) for _, a in fake.sent("getContactsV3")]
        assert v3 == [([GONE, NEW], 7, False)], v3
        assert not fake.sent("getChats")


def test_self_removed_and_left_groups_leave_the_lists():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(127, G2), op(133, G3, PEER, ME)])
        data = cache(c)
        assert data["chatMids"]["member"] == [G1]
        assert G2 in data["chats"]                                     # kept, inactive
        assert not fake.sent("getChats")


def test_chat_meta_sync_all_batches():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d), cfg={"limit.sync.groups": "2"})
        for g in (G1, G2, G3):
            fake.chats[g] = ("m" + g[-1], {ME: 1}, {})
        c._mac_merge_ops([op(138)])
        assert [[m.decode() for m in a[1][1]] for _, a in fake.sent("getChats")] == [[G1, G2], [G3]]
        assert all(a[2] == 3 for _, a in fake.sent("getChats"))
        assert cache(c)["chats"][G3]["chatName"] == "m3"


def test_unregister_user_leaves_every_group():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        c._mac_merge_ops([op(33, PEER)])
        data = cache(c)
        assert all(PEER not in data["chats"][g]["extra"]["groupExtra"]["memberMids"] for g in (G1, G2))
        assert data["contacts"][PEER]["unregistered"] is True
        # the group task checks the contacts as they were (PEER known): nothing sent
        assert not fake.calls


def test_ops_reach_the_cache_through_apply_sync():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        fake.chats[G1] = ("改名了", {ME: 1}, {})
        c._apply_sync({"operationResponse": {"operations": [op(122, G1, rev=20), op(4, NEW, rev=21)]}},
                      initial=False)
        assert c._revision == 21
        names = [n for _, n, _ in fake.calls]
        assert names == ["getContactsV3", "getChats"], names
        b = NativeBackend(c)
        assert b.groups([G1])[G1]["chatName"] == "改名了" and NEW in b.all_contact_ids()


def test_plan_is_pure():
    data = {"chats": {G1: chat(G1, "x", {ME: 1})}, "chatMids": {"member": [G1]}, "contacts": {}}
    before = repr(data)
    p = OC.plan(data, [op(124, G1, PEER, NEW), op(122, G2)], ME)
    assert repr(data) == before
    assert p["groups"] == [G2] and p["unknown"] == [NEW, PEER]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all mac ops cache offline tests passed")
