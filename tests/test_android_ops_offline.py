"""LINE for Android push operations (src/android/push.py handlers, jk8.s → kk8.*) and the
globalEvents / individualEvents scheduler (dk8.g), offline against a fake client: what each op
writes locally and which requests it sends (AUDIT_FULLSYNC_PUSH §23–§27)."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.android import push as PU  # noqa: E402
from src.android.local_db import AndroidLocalDB, db_file  # noqa: E402
from src.android.local_store import AndroidLocalStore, local_file  # noqa: E402
from src.native.transport import NativeError  # noqa: E402

ME = "u" + "0" * 32
PEER = "u" + "a" * 32
PEER2 = "u" + "b" * 32
GROUP = "c" + "1" * 32
ROOM = "r" + "2" * 32


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


class State:
    def __init__(self):
        self.current, self.e2ee, self.flows_cleared, self.flows_deleted = {}, None, 0, []

    def flag(self, k):
        return self.current.get(k) == "Y"

    def set_e2ee_enable(self, v):
        self.e2ee = v

    def clear_media_flows(self):
        self.flows_cleared += 1

    def delete_media_flow(self, chat):
        self.flows_deleted.append(chat)


class Client:
    """What the handlers use of AndroidClient; `answers` maps a method to a value or a callable."""

    def __init__(self, tmp):
        self.mid, self.e2ee = ME, None
        self.local = AndroidLocalStore(local_file(tmp / "android_tokens.json"), ME)
        self.state = State()
        self.calls, self.answers = [], {}

    def _answer(self, method, *a):
        v = self.answers.get(method)
        if isinstance(v, Exception):
            raise v
        return v(*a) if callable(v) else v

    def call(self, method, params=None, *, path=None, **kw):
        self.calls.append((method, params) if path is None else (method, params, path))
        return self._answer(method, params)

    def relation(self, method, request):
        self.calls.append((method, request))
        return self._answer(method, request) or {}

    def get_contacts_v3(self, mids, check_user_status_strictly=False, sync_reason=8):
        self.calls.append(("getContactsV3", tuple(mids), sync_reason))
        v = self.answers.get("getContactsV3")
        if isinstance(v, Exception):
            raise v
        return {m: {1: m, 2: 1, 3: {2: "Name " + m[:3]}, 4: {1: {}}} for m in mids}

    def get_profile(self, sync_reason=1):
        self.calls.append(("getProfile", sync_reason))
        return {"mid": ME, "displayName": "Me", "profileId": "p1"}

    def get_settings(self, sync_reason=2):
        self.calls.append(("getSettings", sync_reason))
        return {}

    def get_configurations(self, sync_reason=2):
        self.calls.append(("getConfigurations", sync_reason))
        return self._answer("getConfigurations")

    def bulk_get_settings(self):
        self.calls.append(("bulkGetSetting",))
        return {}


def setup(tmp):
    c = Client(tmp)
    db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
    spawned = []
    retry = PU.ContactRetryWorker(c, sleep=lambda s: None, spawn=lambda fn: spawned.append(fn))
    proc = PU.OperationProcessor(c, db, sleep=lambda s: None, background=lambda fn: fn(), contact_retry=retry)
    return c, db, proc, spawned


def op(rev, typ, p1=None, p2=None, p3=None, msg=None, created=1700000000000):
    d = {"revision": rev, "type": typ, "createdTime": created}
    for k, v in (("param1", p1), ("param2", p2), ("param3", p3), ("message", msg)):
        if v is not None:
            d[k] = v
    return d


def m(mid_id, frm, to, text, t, to_type=0, meta=None):
    return {"id": mid_id, "from": frm, "to": to, "toType": to_type, "createdTime": t, "contentType": 0,
            "text": text, "contentMetadata": meta or {}}


def chat_answer(members, invitees=(), ctype=0, name="G", extra=None):
    def build(params):
        mids = params[0][2][0][2][1]
        out = []
        for g in mids:
            ge = {4: {x: 1 for x in members}, 5: {x: 1 for x in invitees}}
            ge.update(extra or {})
            out.append({1: ctype, 2: g, 3: 5, 4: True, 6: name, 8: {1: ge}})
        return {1: out}
    return build


# ── messages ──

def test_unsend_marks_and_counts():
    """64 / 65 (kk8.c1): param2 server id, param3 > 0 → UNSENT_SILENT, else the configuration
    function.chatroom.message.unsend.mark (default false → UNSENT_NO_MARK); content cleared; the
    newest normal message becomes the last one; message_count − 1 only for someone else's unread
    message; read_message_count unchanged; nothing left → the chat zeroed. No request."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("10", PEER, ME, "a", 100), count_unread=True)
        db.add_message(PEER, m("11", PEER, ME, "b", 200), count_unread=True)
        db.add_message(PEER, m("12", PEER, ME, "c", 300), count_unread=True)
        db.clear_unread(PEER, "10")                  # read_message_count 3, read_up 10
        db.add_message(PEER, m("13", PEER, ME, "d", 400), count_unread=True)
        ev = proc.apply([op(1, 65, PEER, "13")])
        assert ev[0]["type"] == "unsend" and ev[0]["kind"] == "UNSENT_NO_MARK"
        row = db.chat(PEER)
        assert row["message_count"] == 3 and row["read_message_count"] == 3 and row["last_message"] == "c"
        assert db.message("13").get("text") is None and db.message("13")["_unsent"] == "UNSENT_NO_MARK"
        proc.apply([op(2, 65, PEER, "13")])           # already unsent: nothing
        assert db.chat(PEER)["message_count"] == 3
        c.state.current["function.chatroom.message.unsend.mark"] = "Y"
        proc.apply([op(3, 64, None, "11")])          # read already (≤ read_up 10? no: 11 > 10) → −1
        assert db.message("11")["_unsent"] == "UNSENT" and db.chat(PEER)["message_count"] == 2
        proc.apply([op(4, 65, None, "12", "1")])
        assert db.message("12")["_unsent"] == "UNSENT_SILENT"
        proc.apply([op(5, 65, None, "10")])          # the last normal message: chat zeroed
        row = db.chat(PEER)
        assert row["message_count"] == 0 and row["read_message_count"] == 0 and row["last_message"] is None
        proc.apply([op(6, 65, None, "999")])         # unknown: nothing
        assert c.calls == [] and db.sync_state()["local_revision"] == 6


def test_chat_removed_all_removed_hidden():
    """41 (kk8.r3): user / group chat → row and history deleted; room → history deleted, row zeroed.
    46 (kk8.j3): everything. 137 (kk8.o3): is_archived unless a newer message is stored."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        for chat, i in ((PEER, "1"), (ROOM, "2"), (GROUP, "3"), (PEER2, "4")):
            db.add_message(chat, m(i, PEER, chat if chat != PEER else ME, "x", 100), count_unread=True)
        proc.apply([op(1, 41, PEER), op(2, 41, ROOM)])
        assert db.chat(PEER) is None and db.message("1") is None
        assert db.chat(ROOM)["message_count"] == 0 and db.message("2") is None
        proc.apply([op(3, 137, GROUP, "2", "1")])     # newer message 3 > 2 stored: nothing
        assert db.chat(GROUP)["is_archived"] == 0
        ev = proc.apply([op(4, 137, GROUP, "3", "1")])
        assert db.chat(GROUP)["is_archived"] == 1 and ev[0]["hidden"] is True
        proc.apply([op(5, 46)])
        assert db.messages(GROUP) == [] and db.chat(PEER2)["message_count"] == 0
        assert c.calls == []


def test_edit_and_update_message():
    """158 own only; 159 skipped for a 1:1 message not to the account; UPDATED_TIME older → skipped;
    metadata merged with IS_EDITED_MESSAGE / UPDATED_TIME; 99 merges contentMetadata."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("10", PEER, ME, "old", 100, meta={"A": "1", "UPDATED_TIME": "5"}), count_unread=True)
        db.add_message(PEER, m("11", ME, PEER, "mine", 200), count_unread=False)
        proc.apply([op(1, 158, msg=m("10", PEER, ME, "x", 100))])                      # not own
        assert db.message("10")["text"] == "old"
        proc.apply([op(2, 159, msg=m("10", PEER, PEER2, "x", 100, meta={"UPDATED_TIME": "9"}))])  # not to me
        assert db.message("10")["text"] == "old"
        proc.apply([op(3, 159, msg=m("10", PEER, ME, "older", 100, meta={"UPDATED_TIME": "4"}))])
        assert db.message("10")["text"] == "old"
        ev = proc.apply([op(4, 159, msg=m("10", PEER, ME, "new", 100,
                                          meta={"UPDATED_TIME": "9", "IS_EDITED_MESSAGE": "true", "Z": "z"}))])
        got = db.message("10")
        assert ev[0]["type"] == "edit" and got["text"] == "new"
        assert got["contentMetadata"] == {"A": "1", "UPDATED_TIME": "9", "IS_EDITED_MESSAGE": "true"}
        proc.apply([op(5, 158, msg=m("11", ME, PEER, "edited", 200, meta={"UPDATED_TIME": "1"}))])
        assert db.message("11")["text"] == "edited" and db.chat(PEER)["last_message"] == "edited"
        proc.apply([op(6, 99, msg={"id": "10", "contentMetadata": {"B": "2"}})])
        assert db.message("10")["contentMetadata"]["B"] == "2" and db.message("10")["contentMetadata"]["A"] == "1"
        assert c.calls == []


def test_read_counts_first_sync_and_ranges():
    """55 (kk8.b2) / 60 (kk8.t1) queue ij8.b entries; flushed after the handler: the chat's first
    entry asks getMessageReadRange {2 [chat], 3 3}; READ extends the last range, JOIN opens one; a
    failed request skips saving that op's revision (u1.c)."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.answers["getMessageReadRange"] = NativeError("getMessageReadRange", 1, "x")
        proc.apply([op(1, 55, GROUP, PEER, "100")])
        assert db.sync_state()["local_revision"] == 0                       # SAVE_REVISION_ERROR
        assert c.calls == [("getMessageReadRange", [[15, 2, [11, [GROUP]]], [8, 3, 3]])]
        c.answers["getMessageReadRange"] = [{1: GROUP, 2: {PEER2: [{1: 0, 2: 50, 3: 1, 4: 2}]}}]
        ev = proc.apply([op(2, 55, GROUP, PEER, "100", created=10)])
        assert ev[0]["type"] == "read_by" and db.sync_state()["local_revision"] == 2
        r = c.local.read_ranges(GROUP)["ranges"]
        assert r[PEER] == [{"startMessageId": 0, "endMessageId": 100, "_opTime": 10}]
        assert int(r[PEER2][0]["endMessageId"]) == 50
        proc.apply([op(3, 55, GROUP, PEER, "120", created=20), op(4, 55, GROUP, PEER, "130", created=15)])
        assert c.local.read_ranges(GROUP)["ranges"][PEER][-1]["endMessageId"] == 120   # older op time ignored
        proc.apply([op(5, 60, GROUP, PEER, "150", created=30)])
        assert c.local.read_ranges(GROUP)["ranges"][PEER][-1] == {"startMessageId": 150, "endMessageId": 150,
                                                                  "_opTime": 30}
        assert c.state.flows_deleted == [GROUP]
        proc.apply([op(6, 61, GROUP, PEER)])
        assert c.state.flows_deleted == [GROUP, GROUP]
        assert len([x for x in c.calls if x[0] == "getMessageReadRange"]) == 2


# ── groups / rooms ──

def test_group_sync_ops():
    """120 / 121 / 122 → syncGroup: getChats {1 {1 [chat], 2 true, 3 true}, 2 3}, missing member
    contacts getContactsV3(3), the group stored with notificationDisabled; not a member / code 10 →
    deleted (the chat row stays)."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.answers["getChats"] = chat_answer([ME, PEER], [PEER2])
        ev = proc.apply([op(1, 122, GROUP, "1", "x")])
        assert ev[0] == {"type": "group", "chat_id": GROUP, "result": "stored"}
        assert c.calls[0] == ("getChats", [[12, 1, [[15, 1, [11, [GROUP]]], [2, 2, True], [2, 3, True]]], [8, 2, 3]])
        assert c.calls[1] == ("getContactsV3", (PEER, PEER2), 3)
        g = c.local.section("groups")[GROUP]
        assert g["_membership"] == "MEMBER" and g["notificationDisabled"] is True
        db.ensure_chat(GROUP)
        c.answers["getChats"] = chat_answer([PEER])
        proc.apply([op(2, 121, GROUP)])
        assert GROUP not in c.local.section("groups") and db.chat(GROUP) is not None
        c.answers["getChats"] = NativeError("getChats", 10, "not a member")
        c.local.put("groups", GROUP, {"chatMid": GROUP})
        proc.apply([op(3, 120, GROUP)])
        assert GROUP not in c.local.section("groups")
        c.answers["getChats"] = lambda p: {1: []}                           # no groupExtra: failure
        n = len(c.calls)
        proc.apply([op(4, 120, GROUP)])
        assert [x[0] for x in c.calls[n:]] == ["getChats", "getChats"]          # u1.d retried once
        assert db.sync_state()["local_revision"] == 4


def test_group_member_ops():
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.answers["getChats"] = chat_answer([ME, PEER])
        proc.apply([op(1, 120, GROUP)])
        c.calls.clear()
        # 123: invitees → contacts (3) + invitee rows
        proc.apply([op(2, 123, GROUP, PEER2)])
        assert c.calls == [("getContactsV3", (PEER2,), 3)]
        ex = c.local.section("groups")[GROUP]["extra"]["groupExtra"]
        assert PEER2 in ex["inviteeMids"]
        # 130: accepted → member row; account member → chat row created
        proc.apply([op(3, 130, GROUP, PEER2)])
        ex = c.local.section("groups")[GROUP]["extra"]["groupExtra"]
        assert PEER2 in ex["memberMids"] and PEER2 not in ex.get("inviteeMids", {})
        assert db.chat(GROUP) is not None
        # 133 (param3) / 132 (param2): members removed, chat kept
        db.add_message(GROUP, m("1", PEER, GROUP, "hi", 10, 2), count_unread=True)
        proc.apply([op(4, 133, GROUP, "x", PEER2)])
        assert PEER2 not in c.local.section("groups")[GROUP]["extra"]["groupExtra"]["memberMids"]
        # 128: the account left (param2 = me) → group and chat deleted
        proc.apply([op(5, 128, GROUP, ME)])
        assert GROUP not in c.local.section("groups") and db.chat(GROUP) is None
        # 124: account invited → syncGroup with the inviter, chat row, inviter's contact
        c.calls.clear()
        c.answers["getChats"] = chat_answer([PEER], [ME])
        ev = proc.apply([op(6, 124, GROUP, PEER, ME + "\x1e" + PEER2, created=777)])
        g = c.local.section("groups")[GROUP]
        assert ev[0]["type"] == "group_invited" and g["_membership"] == "INVITED" and g["_creator"] == PEER
        assert db.chat(GROUP)["last_created_time"] == 777
        # 126: cancelled, chat has no message → chat deleted too
        proc.apply([op(7, 126, GROUP, "x", ME)])
        assert GROUP not in c.local.section("groups") and db.chat(GROUP) is None
        # 129: accept → syncGroup → chat row; 127 / 131 → everything + message request box
        c.answers["getChats"] = chat_answer([ME, PEER])
        proc.apply([op(8, 129, GROUP)])
        assert db.chat(GROUP) is not None
        c.local.put("messageRequestBox", "chatIds", [GROUP])
        proc.apply([op(9, 127, GROUP)])
        assert db.chat(GROUP) is None and c.local.section("messageRequestBox")["chatIds"] == []
        # 155 / 156 message request box
        proc.apply([op(10, 155, PEER, "1"), op(11, 156, PEER2, "2"), op(12, 156, PEER, "0")])
        assert c.local.section("messageRequestBox")["chatIds"] == [PEER2]


def test_chat_meta_sync_all():
    """138 (kk8.i → xm3.w0): getChats {all stored groups, false, false} syncReason 3; per chat
    invitation_enabled = (type GROUP), autoName (8), penalized (9)."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.local.put("groups", GROUP, {"chatMid": GROUP, "_membership": "MEMBER"})
        c.answers["getChats"] = chat_answer([], extra={8: True, 9: False})
        proc.apply([op(1, 138)])
        assert c.calls == [("getChats", [[12, 1, [[15, 1, [11, [GROUP]]], [2, 2, False], [2, 3, False]]], [8, 2, 3]])]
        g = c.local.section("groups")[GROUP]
        assert g["_invitationEnabled"] is True and g["_autoName"] is True and g["_penalized"] is False


def test_room_ops():
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.answers["getRoomsV2"] = lambda p: [{1: ROOM, 40: [ME, PEER], 31: False}]
        proc.apply([op(1, 20, ROOM, created=55)])
        assert c.calls == [("getRoomsV2", [[15, 2, [11, [ROOM]]]])]               # no syncReason, no contacts
        assert db.chat(ROOM)["last_created_time"] == 55 and c.local.section("rooms")[ROOM]["memberMids"] == [ME, PEER]
        c.calls.clear()
        proc.apply([op(2, 21, ROOM, PEER2)])
        assert c.calls == [("getContactsV3", (PEER2,), 3)] and PEER2 in c.local.section("rooms")[ROOM]["memberMids"]
        proc.apply([op(3, 24, ROOM, PEER2)])
        assert PEER2 not in c.local.section("rooms")[ROOM]["memberMids"]
        c.calls.clear()
        proc.apply([op(4, 80, ROOM, "2"), op(5, 80, ROOM, "1")])                   # only bit 1 syncs
        assert [x[0] for x in c.calls] == ["getRoomsV2", "getContactsV3"]
        proc.apply([op(6, 23, ROOM)])
        assert db.chat(ROOM) is None
        c.answers["getRoomsV2"] = NativeError("getRoomsV2", 9, "invalid")
        proc.apply([op(7, 20, ROOM)])
        assert db.chat(ROOM) is None and db.sync_state()["local_revision"] == 7


def test_announcement_and_bgm():
    """30 (announcements) is not handled: no MCP tool reads them, no request. 100 / 101 make the
    chat exist."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        proc.apply([op(1, 30, GROUP, "5", "c"), op(2, 30, GROUP, "6", "u"), op(3, 30, GROUP, "5", "d")])
        assert c.calls == [] and c.local.section("announcements") == {}
        assert db.sync_state()["local_revision"] == 3
        proc.apply([op(5, 100, PEER, "x", "{}"), op(6, 101, GROUP, "x", "{}")])
        assert db.chat(PEER) is not None and db.chat(GROUP) is not None and c.calls == []


# ── contacts / profile / settings ──

def test_contact_ops_and_retry_worker():
    """4 / 6 / 7 → getContactsV3 {[mid], 3}; a failure enqueues ContactSyncRetryWorker (30 s,
    getContactsV3 syncReason 1, exponential 60 s, function.client_internal.contact_sync_retry_count)."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, spawned = setup(Path(d))
        proc.apply([op(1, 4, PEER), op(2, 6, PEER2), op(3, 7, PEER2)])
        assert c.calls == [("getContactsV3", (PEER,), 3), ("getContactsV3", (PEER2,), 3),
                           ("getContactsV3", (PEER2,), 3)]
        assert c.local.section("contacts")[PEER]["contactStatus"] == "FRIEND"
        c.calls.clear()
        c.answers["getContactsV3"] = NativeError("getContactsV3", 1, "x")
        proc.apply([op(4, 4, PEER)])
        assert len(spawned) == 2 and len(c.calls) == 2                             # u1.d retry + 2 workers
        sleeps = []
        w = PU.ContactRetryWorker(c, sleep=sleeps.append, spawn=lambda fn: fn())
        c.state.current[PU.CONTACT_RETRY_KEY] = "3"
        c.calls.clear()
        w.enqueue(PEER)
        assert c.calls == [("getContactsV3", (PEER,), 1)] * 3 and sleeps == [30, 60, 120, 240]
        c.answers.pop("getContactsV3")
        c.calls.clear()
        spawned[-1]()                                                              # the last enqueued
        assert c.calls == [("getContactsV3", (PEER,), 1)]


def test_update_contact_branches():
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        proc.apply([op(1, 49, PEER, "1")])                          # NOTIFICATION_DISABLE only: no request
        assert c.calls == [] and c.local.section("notificationSettings") == {}
        proc.apply([op(2, 49, PEER, "10")])                         # {2, 8}, not stored → contact.c.v
        assert c.calls == [("getContactsV3", (PEER,), 3)]
        c.calls.clear()
        c.answers["getFriendDetails"] = {1: {PEER: {1: {1: 5}}}}
        proc.apply([op(3, 49, PEER, "10")])
        assert c.calls == [("getFriendDetails", [[15, 1, [12, [[[11, 1, PEER]]]]], [8, 2, 3]])]
        assert c.local.section("contacts")[PEER]["friendDetail"] == {"1": {"1": 5}}
        c.calls.clear()
        proc.apply([op(4, 49, PEER, "4"), op(5, 49, PEER, "")])     # CONTACT_HIDE / empty → contact.c.v
        assert c.calls == [("getContactsV3", (PEER,), 3)] * 2
        c.calls.clear()
        proc.apply([op(6, 8, PEER)])                                # 8 (recommendation detail): not handled
        assert c.calls == []
        proc.apply([op(7, 33, PEER2)])
        assert c.local.section("unregistered").get(PEER2) is True


def test_calendar_ops_not_handled():
    """134 / 135 (birthday calendar) are not handled: no request, nothing stored."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        proc.apply([op(1, 134, PEER, json.dumps([{"e": "BIRTHDAY", "i": "e1", "s": "SHOW", "t": 5}])),
                    op(2, 135, "BIRTHDAY")])
        assert c.calls == [] and c.local.section("contactCalendarEvents") == {}
        assert db.sync_state()["local_revision"] == 2


def test_profile_and_settings_ops():
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        proc.apply([op(1, 1, "2")])
        assert c.calls == [("getProfile", 3), ("getContactsV3", (ME,), 3)]
        assert c.local.profile()["profileId"] == "p1"
        c.calls.clear()
        proc.apply([op(2, 1, "2", "other-profile")])                 # another profile id: ignored
        assert c.calls == []
        proc.apply([op(3, 3), op(4, 82)])                            # 82 (extended profile): not handled
        assert c.calls == [("getProfile", 3)]
        c.calls.clear()
        proc.apply([op(5, 2, PEER, "128")])                          # BUDDY_STATUS only: local
        assert c.calls == []
        proc.apply([op(6, 2, PEER, "8")])                            # not stored → contact.c.v
        assert c.calls == [("getContactsV3", (PEER,), 3)]
        c.calls.clear()
        c.answers["getTargetProfiles"] = {1: [{1: PEER, 3: {2: "New"}}]}
        proc.apply([op(7, 2, PEER, "2")])
        assert c.calls[0][0] == "getTargetProfiles" and c.local.section("contacts")[PEER]["displayName"] == "New"
        c.calls.clear()
        c.answers["getSettingsAttributes2"] = {61: True}
        proc.apply([op(8, 36, None, None, "33\x1e10")])
        assert c.calls == [("getSettingsAttributes2", [[14, 2, [8, [33, 10]]]])]
        assert c.state.e2ee is True and c.state.flows_cleared == 1
        c.calls.clear()
        proc.apply([op(9, 36, None, None, "10\x1e12")])            # no E2EE_ENABLE: nothing read here
        assert c.calls == []
        proc.apply([op(10, 118, "chat.effect.enabled", "tid-1")])   # 118 (GSS sync): not handled
        assert c.local.section("settingUpdates") == {} and c.calls == []
        proc.apply([op(11, 73), op(12, 77), op(13, 143), op(14, 42, "0", None, "0")])   # nothing on a tablet / not done
        assert c.calls == []


# ── globalEvents / individualEvents ──

def test_global_events_stored_not_run():
    """gk8.g.d: individual keys stored as 0, global ones at now + delay (min..max minutes, random
    in between; hard limit: createTime + max − now), revisions advanced. No job runs: no request."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = Client(tmp)
        db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        uen = PU.UniversalEvents(c, db, clock_ms=lambda: 1_000_000, rand=lambda a, b: a + 1)
        assert PU.uen_execution_time({"minDelayInMinutes": 1, "maxDelayInMinutes": 3}, 0, lambda a, b: b - 1) == 179999
        assert PU.uen_execution_time({"minDelayInMinutes": 5, "maxDelayInMinutes": 2}, 10) == 120010
        assert PU.uen_execution_time({"minDelayInMinutes": 0, "maxDelayInMinutes": 10, "maxDelayHardLimit": True,
                                      "createTimeMillis": 0}, 700000, lambda a, b: b) == 700000 + 0 * 0 + max(0, 600000 - 700000)
        raw = {3: {1: {11: {1: 11, 2: 0, 3: 0}, 15: {1: 15, 2: 0, 3: 1}, 21: {1: 21, 2: 0, 3: 0},
                       4: {1: 4, 2: 0, 3: 0}, 52: {1: 52, 2: 0, 3: 0}, 999: {1: 999}}, 2: 77},
               4: {1: [131072, 1], 2: 88}}
        uen.store(raw)
        st = db.sync_state()
        assert st["global_revision"] == 77 and st["individual_revision"] == 88
        jobs = db.uen_jobs()
        assert jobs == {"HOME_NOTIFICATION_ITEM_EXIST": 0, "CONFIGURATION": 1_000_000,
                        "USER_SETTINGS": 1_000_001, "EXTENDED_PROFILE": 1_000_000, "CHANNEL_INFO_REFRESH": 1_000_000,
                        "GCS_REFRESH": 1_000_000}
        assert not hasattr(uen, "run_due") and not hasattr(uen, "execute") and c.calls == []


def test_backend_reads_after_full_sync():
    """search_contacts / search_groups / members read the local tables once the full sync's
    contact / group category has completed; before that they are refused."""
    from src.account.account import Account
    from src.android.backend import AndroidBackend
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = Client(tmp)
        c.local_db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        c.platform = "android"
        b = AndroidBackend.__new__(AndroidBackend)
        b.c, b.local, b._profile = c, c.local, None
        raises(NotImplementedError, b.all_contact_ids)
        raises(NotImplementedError, b.all_chat_mids)
        c.local.put("contacts", PEER, {"mid": PEER, "displayName": "Peer", "contactStatus": "FRIEND"})
        c.local.put("contacts", PEER2, {"mid": PEER2, "displayName": "B", "contactStatus": "BLOCKED"})
        c.local.put("groups", GROUP, {"chatMid": GROUP, "chatName": "G", "_membership": "MEMBER",
                                      "extra": {"groupExtra": {"memberMids": {ME: 1, PEER: 1}}}})
        c.local.put("fullSyncDone", "contact", 1)
        c.local.put("fullSyncDone", "group", 1)
        assert b.all_contact_ids() == [PEER] and b.all_chat_mids() == [GROUP]
        assert b.groups([GROUP, "c" + "9" * 32]) == {GROUP: c.local.section("groups")[GROUP]}
        assert c.calls == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all android op offline tests passed")
