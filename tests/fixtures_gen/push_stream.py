import concurrent.futures
import copy
import struct
import tempfile
from pathlib import Path

from _out import write

import push_ops as PO
from push_ops import GROUP, ME, PEER, PEER2, ROOM, chat_answer, contacts_echo, exc, norm, norm_local, norm_msg, ok, reply
from src.android import config as AC_CFG
from src.android import fullsync as FS
from src.android import push as PU
from src.android import push_codec as P
from src.android.local_db import AndroidLocalDB, db_file

SECTIONS = ("contacts", "unregistered", "groups", "rooms", "readRanges", "fullSyncDone", "fullSyncProgress")
G2 = "c" + "2" * 32
G3 = "c" + "3" * 32
U9 = "u" + "9" * 32
HIDDEN_ROOM = "r" + "3" * 32
REASON_NAMES = PU.TRIGGER_REASONS


class SerialExecutor:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def submit(self, fn, *a, **kw):
        f = concurrent.futures.Future()
        try:
            f.set_result(fn(*a, **kw))
        except Exception as e:
            f.set_exception(e)
        return f


class Device(PO.Device):
    host = AC_CFG.ANDROID_TABLET.host

    def headers(self):
        return AC_CFG.ANDROID_TABLET.headers()


class Client(PO.Fake):
    get_settings = PO.AndroidClient.get_settings

    def __init__(self, d, mid):
        super().__init__(d, mid)
        self.device = Device(d)
        self.access_token = "TOKEN"

    def _forced_refresh(self):
        self.log.append({"kind": "refresh"})
        self.access_token = "TOKEN2"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeConn:
    def __init__(self, spec, clock):
        self.spec, self.clock = spec, clock
        self.replies = [bytes.fromhex(r) if r is not None else None for r in spec.get("replies", [])]
        self.status = spec.get("status", 200)
        self.inbox = bytearray(bytes.fromhex(spec.get("before", "")))
        self.sent, self.closed = [], False
        self.reader = P.FrameReader()

    def send(self, data):
        self.sent.append(data.hex())
        for ptype, payload in self.reader.feed(data):
            p = P.decode_packet(ptype, payload)
            if p and p["type"] == "sign_on_request" and self.replies:
                r = self.replies.pop(0)
                if r is not None:
                    half = len(r) // 2
                    self.inbox += P.encode_frame(3, struct.pack(">H", p["id"]) + r[:half])
                    self.inbox += P.encode_frame(3, struct.pack(">H", p["id"] | 0x8000) + r[half:])

    def recv(self, timeout):
        if self.spec.get("silent"):
            self.clock.t += 10
            return None
        if self.inbox:
            out = bytes(self.inbox)
            self.inbox.clear()
            return out
        if not self.replies:
            return b""
        self.clock.t += timeout or 1
        return None

    def close(self):
        self.closed = True


def error(e):
    return {"error": type(e).__name__, "message": str(e)}


def state(c, db):
    st = db.sync_state()
    fs = db.full_sync()
    return {
        "chats": sorted(({"chat_id": r["chat_id"], "type": r["type"], "last_message": r["last_message"],
                          "last_message_id": r["last_message_id"], "last_created_time": r["last_created_time"],
                          "message_count": r["message_count"], "read_message_count": r["read_message_count"],
                          "read_up": r["read_up"], "is_archived": bool(r["is_archived"])} for r in db.chats()),
                        key=lambda r: r["chat_id"]),
        "messages": {r["chat_id"]: [norm_msg(x) for x in db.messages(r["chat_id"], limit=1000)] for r in db.chats()},
        "sync": {**{k: st[k] for k in ("local_revision", "global_revision", "individual_revision")},
                 "initial_full_sync_prepared": bool(st["initial_full_sync_prepared"]),
                 "other_full_sync_requested": bool(st["other_full_sync_requested"]),
                 "last_partial_full_syncs": {str(k): v for k, v in st["last_partial_full_syncs"].items()}},
        "full_sync": None if fs is None else {"next_local_revision": fs["next_local_revision"],
                                               "trigger_reasons": fs["trigger_reasons"],
                                               "categories": fs["categories"], "progress": fs["progress"]},
        "local": {s: ({k: True for k in c.local.section(s)} if s == "fullSyncDone" else norm_local(s, c.local.section(s)))
                  for s in SECTIONS},
        "profile": c.local.profile(),
        "e2ee_enable": bool(c.state.e2ee_enable),
    }


def run(name, steps, ordered=True):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = Client(tmp, ME)
        db = AndroidLocalDB(db_file(c.device.tokens_file), ME)
        clock, sleeps, connects = Clock(), [], []
        conns = []

        def connect(url, headers):
            connects.append({"url": url, "headers": [[k, v] for k, v in headers.items()]})
            return conns.pop(0)
        lst = PU.PushListener(c, db, connect, sleep=sleeps.append, clock=clock)
        out = []
        for step in steps:
            kind = step["op"]
            if kind == "answers":
                c.answers.update(step["value"])
                continue
            step = copy.deepcopy(step)
            start, n_connects = len(c.log), len(connects)
            made = [FakeConn(s, clock) for s in step.get("conns", [])]
            conns[:] = list(made)
            events = []
            res = None
            try:
                if kind == "session":
                    res = {"delay": lst.run_session(events.append)}
                elif kind == "run":
                    lst.run(events.append, max_reconnects=step["max_reconnects"])
                elif kind == "sync_payload":
                    res = {"payload": lst.sync_payload().hex()}
                elif kind == "handle_sync":
                    events = lst.handle_sync(bytes.fromhex(step["data"]))
                elif kind == "full_sync":
                    res = FS.FullSync(c, db).run()
                elif kind == "category":
                    r = getattr(FS.FullSync(c, db), step["name"])()
                    res = {"result": r}
                elif kind == "save_full_sync":
                    db.save_full_sync(step["next"], [REASON_NAMES[r] for r in step["reasons"]], step["categories"])
                elif kind == "update_sync_state":
                    args = dict(step["args"])
                    if "last_partial_full_syncs" in args:
                        args["last_partial_full_syncs"] = {int(k): v for k, v in args["last_partial_full_syncs"].items()}
                    db.update_sync_state(**args)
                elif kind == "ensure_chat":
                    db.ensure_chat(step["chat"])
                elif kind == "local_put":
                    c.local.put(step["section"], step["key"], step["value"])
                elif kind == "save_profile":
                    c.local.save_profile(step["profile"])
                elif kind == "config":
                    c.state.set_value(step["key"], step["value"])
                else:
                    raise AssertionError(kind)
            except Exception as e:
                res = error(e)
                if isinstance(e, P.SyncError):
                    res["code"] = e.code
            step["result"] = res
            step["events"] = [PO.event(e) for e in events]
            step["conns"] = [{**s, "sent": m.sent, "closed": m.closed} for s, m in zip(step.get("conns", []), made)]
            step["connects"] = connects[n_connects:]
            step["log"] = c.log[start:]
            step["clock"] = clock.t
            out.append(step)
        return {"name": name, "ordered": ordered, "steps": out, "sleeps": sleeps, "state": state(c, db)}


# ── wire helpers ──

def msg(mid_id, frm, to, text, t, to_type=0):
    return [(1, 11, frm), (2, 11, to), (3, 8, to_type), (4, 11, mid_id), (5, 10, t), (10, 11, text), (15, 8, 0)]


def op(rev, typ, m=None, p1=None, p2=None):
    f = [(1, 10, rev), (2, 10, 1717000000000), (3, 8, typ)]
    if p1 is not None:
        f.append((10, 11, p1))
    if p2 is not None:
        f.append((11, 11, p2))
    if m is not None:
        f.append((20, 12, m))
    return f


def ops_reply(ops, glob=None, ind=None):
    body = [(1, 15, (12, ops)), (2, 2, False)]
    if glob is not None:
        body.append((3, 12, [(2, 10, glob)]))
    if ind is not None:
        body.append((4, 12, [(2, 10, ind)]))
    return P.encode_message(2, 1, [(0, 12, [(1, 12, body)])]).hex()


def full_reply(reasons, nxt):
    return P.encode_message(2, 1, [(0, 12, [(2, 12, [(1, 14, (8, reasons)), (2, 10, nxt)])])]).hex()


def partial_reply(mapping):
    return P.encode_message(2, 1, [(0, 12, [(3, 12, [(1, 13, (8, 10, mapping))])])]).hex()


def talk_error(code, text):
    return P.encode_message(2, 1, [(1, 12, [(1, 8, code), (2, 11, text)])]).hex()


def ping(kind, pid):
    return P.ping(kind, pid).hex()


def push(kind, service, pid, payload=b""):
    return P.encode_frame(4, bytes([kind, service]) + struct.pack(">i", pid) + payload).hex()


EMPTY = ok(12, [])
EMPTY_LIST = ok(15, [12, []])
PROFILE = ok(12, [[11, 1, ME], [11, 20, "Me"], [11, 22, "TW"]])

FULL_SYNC_ANSWERS = {
    "getProfile": PROFILE, "getSettings": ok(12, [[2, 61, True]]),
    "getUserFriendIds": EMPTY, "getBotFriendIds": EMPTY, "getUserRecommendIds": EMPTY,
    "getUserBlockIds": EMPTY, "getBotBlockIds": EMPTY,
    "getAllChatMids": EMPTY, "getMessageBoxes": ok(12, [[15, 1, [12, []]], [2, 2, False]]),
    "getMessageReadRange": EMPTY_LIST,
}


def chats_or_limit(limit, members):
    build = chat_answer(members)

    def answer(params):
        mids = params[0][2][0][2][1]
        if len(mids) > limit:
            return exc(6, "too many", extra=[[13, 3, [11, 11, {"LIMIT": str(limit)}]]])
        return build(params)
    return answer


def relation_pages(pages):
    def answer(params):
        req = params[0][2]
        token = next((f[2] for f in req if f[1] == 1), None)
        return pages[(params_method[0], token)]
    return answer


def scenarios():
    S = []
    first = ops_reply([op(10, 26, msg("100", PEER, ME, "hi", 1700000000000)),
                       op(11, 26, msg("101", PEER, ME, "again", 1700000000500)),
                       op(11, 26, msg("999", PEER, ME, "old", 1700000000600)),
                       op(12, 25, msg("102", ME, PEER, "mine", 1700000000700)),
                       op(13, 99),
                       op(14, 26, msg("200", PEER2, GROUP, "group", 1700000000800, to_type=2))], glob=55, ind=66)
    second = ops_reply([op(15, 40, p1=PEER, p2="101")])
    before = ping(P.ACK_REQUIRED, 9) + push(P.ACK_REQUIRED, 3, 5) + push(P.NONE, 7, 6)
    S.append(run("session_operations_and_full_sync", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo(), **FULL_SYNC_ANSWERS}},
        {"op": "session", "conns": [{"replies": [first, second, full_reply([1, 4], 5000)], "before": before}]},
        {"op": "save_full_sync", "next": 6000, "reasons": [5], "categories": ["profile", "settings"]},
        {"op": "answers", "value": {"getSettings": exc(20, "boom")}},
        {"op": "session", "conns": [{"replies": [first]}]},
        {"op": "run", "max_reconnects": 1, "conns": [{"replies": [first]}, {"replies": [first]}]},
        {"op": "answers", "value": {"getSettings": ok(12, [])}},
        {"op": "run", "max_reconnects": 1, "conns": [{"replies": [first, talk_error(10, "stop")]}]},
        {"op": "handle_sync", "data": first},
    ], ordered=False))
    S.append(run("request_reason_partial_and_errors", [
        {"op": "answers", "value": FULL_SYNC_ANSWERS},
        {"op": "update_sync_state", "args": {"local_revision": 7, "initial_full_sync_prepared": True,
                                             "last_partial_full_syncs": {"7": 70}}},
        {"op": "sync_payload"},
        {"op": "update_sync_state", "args": {"initial_full_sync_prepared": False, "other_full_sync_requested": True}},
        {"op": "sync_payload"},
        {"op": "ensure_chat", "chat": PEER},
        {"op": "handle_sync", "data": partial_reply({7: 3, 4: 2})},
        {"op": "handle_sync", "data": partial_reply({3: 1, 6: 2})},
        {"op": "handle_sync", "data": partial_reply({1: 1})},
        {"op": "handle_sync", "data": talk_error(119, "refresh")},
        {"op": "handle_sync", "data": P.encode_message(2, 1, [(0, 12, [(9, 8, 1)])]).hex()},
        {"op": "sync_payload"},
    ], ordered=False))
    retry_after = push(P.NONE, 6, 1, b'{"retry-after": 7}')
    S.append(run("pings_retry_after_and_reconnects", [
        {"op": "session", "conns": [{"replies": [None, None], "silent": True}]},
        {"op": "session", "conns": [{"replies": [None], "before": retry_after}]},
        {"op": "session", "conns": [{"replies": [None], "before": push(P.NONE, 6, 2, b'{"retry-after": -1}')}]},
        {"op": "session", "conns": [{"replies": [None, None],
                                     "before": ping(P.ACK, 1) + ping(P.ACK_REQUIRED, 3)}]},
        {"op": "run", "max_reconnects": 2, "conns": [{"replies": [talk_error(119, "x")]}, {"status": 403},
                                                      {"status": 403}]},
        {"op": "run", "max_reconnects": 2, "conns": [{"replies": [talk_error(119, "x")]},
                                                      {"replies": [talk_error(119, "x")]},
                                                      {"replies": [talk_error(119, "x")]}]},
        {"op": "run", "max_reconnects": 0, "conns": [{"replies": [talk_error(10, "no")]}]},
        {"op": "run", "max_reconnects": 3, "conns": [{"replies": [None], "before": retry_after},
                                                      {"status": 500}, {"replies": [talk_error(10, "stop")]}]},
    ]))
    S.append(run("executor", [
        {"op": "answers", "value": {"getProfile": ok(12, [[11, 1, ME], [11, 20, "Me2"]]),
                                    "getSettings": ok(12, [[2, 61, True]])}},
        {"op": "save_full_sync", "next": 40, "reasons": [0],
         "categories": ["scheduled_message", "settings", "profile", "extended_profile", "general_storage_settings",
                        "premium_backup_status"]},
        {"op": "update_sync_state", "args": {"initial_full_sync_prepared": True}},
        {"op": "full_sync"},
        {"op": "full_sync"},
        {"op": "update_sync_state", "args": {"local_revision": 0}},
        {"op": "save_full_sync", "next": 50, "reasons": [], "categories": ["profile", "extended_profile", "settings"]},
        {"op": "answers", "value": {"getSettings": exc(20, "boom")}},
        {"op": "full_sync"},
        {"op": "answers", "value": {"getSettings": exc(119, "refresh")}},
        {"op": "full_sync"},
        {"op": "answers", "value": {"getSettings": exc(117, "not available")}},
        {"op": "full_sync"},
        {"op": "full_sync"},
        {"op": "save_full_sync", "next": 60, "reasons": [2, 3],
         "categories": ["lyp_premium_user_status", "multi_profile", "gcs", "ai_assistant_subscription_status",
                        "ai_subscription_status", "announcement", "chat_room_bgm", "message_request_box"]},
        {"op": "full_sync"},
    ]))
    S.append(run("retry_limit", [
        {"op": "config", "key": FS.RETRY_LIMIT_KEY, "value": "1"},
        {"op": "answers", "value": {"getAllChatMids": EMPTY, "getMessageReadRange": exc(20, "boom")}},
        {"op": "ensure_chat", "chat": PEER},
        {"op": "save_full_sync", "next": 9, "reasons": [], "categories": ["group", "read_count"]},
        {"op": "full_sync"},
        {"op": "full_sync"},
        {"op": "full_sync"},
        {"op": "update_sync_state", "args": {"initial_full_sync_prepared": True}},
        {"op": "config", "key": FS.RETRY_LIMIT_KEY, "value": "0"},
        {"op": "answers", "value": {"getProfile": exc(20, "boom")}},
        {"op": "save_full_sync", "next": 11, "reasons": [], "categories": ["profile"]},
        {"op": "full_sync"},
        {"op": "full_sync"},
    ]))
    friend_pages = {"getUserFriendIds": [ok(12, [[14, 1, [11, [PEER]]], [11, 2, "T2"]]), ok(12, [[14, 1, [11, [ME]]]])],
                    "getBotFriendIds": [ok(12, [[14, 1, [11, []]]])]}
    S.append(run("contact_category", [
        {"op": "answers", "value": {**friend_pages, "getUserRecommendIds": ok(12, [[14, 1, [11, []]]]),
                                    "getUserBlockIds": ok(12, [[14, 1, [11, [PEER2]]]]), "getBotBlockIds": EMPTY,
                                    "getContactsV3": contacts_echo(blocked=(PEER2,))}},
        {"op": "local_put", "section": "contacts", "key": U9, "value": {"mid": U9, "contactStatus": "FRIEND"}},
        {"op": "category", "name": "contact"},
    ], ordered=False))
    S.append(run("group_category", [
        {"op": "local_put", "section": "groups", "key": G2, "value": {"chatMid": G2, "_membership": "MEMBER"}},
        {"op": "local_put", "section": "contacts", "key": PEER2, "value": {"mid": PEER2, "contactStatus": "FRIEND"}},
        {"op": "answers", "value": {"getAllChatMids": [ok(12, [[14, 1, [11, [GROUP]]]]), ok(12, [[14, 2, [11, []]]])],
                                    "getChats": chats_or_limit(9, [ME, PEER, PEER2]),
                                    "getContactsV3": contacts_echo(),
                                    "getTargetProfiles": ok(12, [[15, 1, [12, [[[11, 1, PEER2], [12, 3, [[11, 2, "Two"]]]]]]]])}},
        {"op": "category", "name": "group"},
    ]))
    S.append(run("group_bulk_shrink", [
        {"op": "local_put", "section": "contacts", "key": PEER, "value": {"mid": PEER, "contactStatus": "FRIEND"}},
        {"op": "local_put", "section": "groups", "key": G3, "value": {"chatMid": G3, "_membership": "INVITED"}},
        {"op": "answers", "value": {"getAllChatMids": [ok(12, [[14, 1, [11, [GROUP, G2, G3]]]]),
                                                       ok(12, [[14, 2, [11, [G3]]]])],
                                    "getChats": chats_or_limit(2, [ME]),
                                    "getTargetProfiles": ok(12, [[15, 1, [12, []]]])}},
        {"op": "category", "name": "group"},
        {"op": "answers", "value": {"getChats": chats_or_limit(1, [PEER])}},
        {"op": "category", "name": "group"},
    ]))
    box = [[11, 1, PEER], [8, 2, 0], [12, 4, [[10, 1, 1700000000300], [10, 2, 302]]], [10, 5, 300]]
    room_box = [[11, 1, HIDDEN_ROOM], [8, 2, 1], [10, 5, 0], [10, 10, 5]]
    page = lambda ids: ok(15, [12, [[[11, 1, PEER], [11, 2, ME], [11, 4, str(i)], [10, 5, 1700000000000 + i],
                                     [10, 6, 1700000000000 + i], [11, 10, f"m{i}"]] for i in ids]])

    def previous(params):
        req = params[0][2]
        chat = req[0][2]
        anchor = req[1][2][0][2]
        if chat == PEER and anchor == FS.LONG_MAX:
            return page((302, 301, 300))
        return EMPTY_LIST
    S.append(run("message_category", [
        {"op": "update_sync_state", "args": {"local_revision": 77}},
        {"op": "local_put", "section": "contacts", "key": PEER, "value": {"mid": PEER}},
        {"op": "answers", "value": {
            "getMessageBoxes": [ok(12, [[15, 1, [12, [box, [[11, 1, "s1"], [8, 2, 3]]]]], [2, 2, True]]),
                                ok(12, [[15, 1, [12, [room_box]]], [2, 2, False]])],
            "getPreviousMessagesV2WithRequest": previous,
            "getRoomsV2": ok(15, [12, [[[11, 1, HIDDEN_ROOM], [15, 40, [11, [PEER]]]]]])}},
        {"op": "category", "name": "message"},
        {"op": "local_put", "section": "fullSyncProgress", "key": "message", "value": "s0"},
        {"op": "answers", "value": {"getMessageBoxes": ok(12, [[15, 1, [12, []]]])}},
        {"op": "category", "name": "message"},
        {"op": "answers", "value": {"getMessageBoxes": [ok(12, [[15, 1, [12, [[[8, 2, 3]]]]], [2, 2, True]]),
                                                        ok(12, [[15, 1, [12, []]]])]}},
        {"op": "category", "name": "message"},
    ], ordered=False))
    chats = [f"u{i:032d}" for i in range(12)]
    S.append(run("read_count_category", [
        *[{"op": "ensure_chat", "chat": ch} for ch in chats],
        {"op": "answers", "value": {"getMessageReadRange": [
            PO.read_range_reply(chats[0], PEER, [[[10, 1, 0], [10, 2, 50]]]), EMPTY_LIST]}},
        {"op": "category", "name": "read_count"},
    ]))
    return S


if __name__ == "__main__":
    concurrent.futures.ThreadPoolExecutor = SerialExecutor
    PU._background = lambda fn: fn()
    S = scenarios()
    write("android_push_stream.json", {"scenarios": S[:3]})
    write("android_push_fullsync.json", {"scenarios": S[3:]})
