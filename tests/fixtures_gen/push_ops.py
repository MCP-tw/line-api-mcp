import base64
import copy
import json
import tempfile
from pathlib import Path

from _out import write

import e2ee as E2
from src.android import e2ee as A
from src.android import push as PU
from src.android import push_codec as P
from src.android.client import AndroidClient
from src.android.local_db import AndroidLocalDB, db_file
from src.android.local_store import AndroidLocalStore, local_file
from src.android.settings import AndroidAccountState, state_file
from src.common.thrift import types as T
from src.common.thrift.protocol import TCompactProtocol, _write_struct_fields
from src.native import structs as ST
from src.native.transport import unwrap_result

ME = "u" + "0" * 32
PEER = "u" + "a" * 32
PEER2 = "u" + "b" * 32
GROUP = "c" + "1" * 32
ROOM = "r" + "2" * 32
SEQID = 1
CREATED = 1700000000000
SECTIONS = ("contacts", "unregistered", "groups", "rooms", "messageRequestBox", "readRanges",
            "lifetimeE2eeKeyStore", "subscription")
FLOW_CHATS = (PEER, GROUP, ROOM)
FAR = 4102444800000
PY_ONLY = ("answers", "key_answers", "e2ee_errors")


# ── wire helpers ──

def reply(fields) -> bytes:
    data = bytearray(TCompactProtocol.write_request("r", fields, SEQID))
    data[1] = 0x41
    return bytes(data)


def ok(ttype, value):
    return reply([[ttype, 0, value]])


def exc(code, message="", fid=1, extra=()):
    return reply([[12, fid, [[8, 1, code], [11, 2, message], *extra]]])


def read_range_reply(chat, member, entries):
    w = TCompactProtocol.Writer()
    w.write_message_begin("r", T.CALL, SEQID)
    w.write_field_begin(T.LIST, 0)
    w.write_list_begin(T.STRUCT, 1)
    w.write_struct_begin()
    w.write_field_begin(T.BINARY, 1)
    w.write_string(chat)
    w.write_field_begin(T.MAP, 2)
    w.write_map_begin(T.BINARY, T.LIST, 1)
    w.write_string(member)
    w.write_list_begin(T.STRUCT, len(entries))
    for e in entries:
        w.write_struct_begin()
        _write_struct_fields(w, e)
        w.write_field_stop()
        w.write_struct_end()
    w.write_field_stop()
    w.write_struct_end()
    w.write_field_stop()
    data = bytearray(w.getvalue())
    data[1] = 0x41
    return bytes(data)


def contacts_echo(blocked=(), known=None):
    def build(params):
        mids = [e[0][2] for e in params[0][2][0][2][1]]
        out = []
        for m in mids:
            if known is not None and m not in known:
                continue
            e = [[11, 1, m], [8, 2, 1], [12, 3, [[11, 2, "Name " + m[:3]]]], [12, 4, [[12, 1, []]]]]
            if m in blocked:
                e.append([12, 5, [[12, 1, []]]])
            out.append(e)
        return ok(12, [[15, 1, [12, out]]])
    return build


def chat_answer(members, invitees=(), ctype=0, name="G", extra=()):
    def build(params):
        mids = params[0][2][0][2][1]
        chats = []
        for g in mids:
            ge = [[13, 4, [11, 10, {x: 1 for x in members}]], [13, 5, [11, 10, {x: 1 for x in invitees}]], *extra]
            chats.append([[8, 1, ctype], [11, 2, g], [10, 3, 5], [2, 4, True], [11, 6, name], [12, 8, [[12, 1, ge]]]])
        return ok(12, [[15, 1, [12, chats]]])
    return build


def rooms_answer(rooms):
    return lambda params: ok(15, [12, [[[11, 1, r], [15, 40, [11, members]], [2, 31, False]] for r, members in rooms]])


def msg_fields(m):
    out = []
    for k, (t, fid) in sorted(ST.MESSAGE_WRITE.items(), key=lambda kv: kv[1][1]):
        v = m.get(k)
        if v is None:
            continue
        if k == "contentMetadata":
            v = (11, 11, v)
        elif k == "chunks":
            v = (11, [bytes(c) if isinstance(c, (bytes, bytearray)) else base64.b64decode(c) for c in v])
        elif k == "reactions":
            v = (12, v)
        out.append((fid, t, v))
    return out


def op_hex(o):
    f = [(1, 10, o["revision"]), (2, 10, o.get("createdTime", CREATED)), (3, 8, o["type"])]
    if "reqSeq" in o:
        f.append((4, 8, o["reqSeq"]))
    if "status" in o:
        f.append((7, 8, o["status"]))
    for fid, k in ((10, "param1"), (11, "param2"), (12, "param3")):
        if o.get(k) is not None:
            f.append((fid, 11, o[k]))
    if o.get("message") is not None:
        f.append((20, 12, msg_fields(o["message"])))
    return P.encode_message(2, 1, [(0, 12, f)]).hex()


def decode_op(h):
    return ST.struct(P.decode_message(bytes.fromhex(h))[2][0], "Operation")


def op(rev, typ, p1=None, p2=None, p3=None, msg=None, created=CREATED, **kw):
    d = {"revision": rev, "type": typ, "createdTime": created, **kw}
    for k, v in (("param1", p1), ("param2", p2), ("param3", p3), ("message", msg)):
        if v is not None:
            d[k] = v
    return d


def m(mid_id, frm, to, text, t, to_type=0, meta=None, ct=0):
    return {"id": mid_id, "from": frm, "to": to, "toType": to_type, "createdTime": t, "contentType": ct,
            "text": text, "contentMetadata": meta or {}}


# ── normalisation ──

def norm(v):
    if isinstance(v, (bytes, bytearray)):
        return list(v)
    if isinstance(v, dict):
        return {str(k): norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    return v


def raw_keys(v):
    if isinstance(v, dict):
        return {f"_{k}": raw_keys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [raw_keys(x) for x in v]
    return v


def norm_msg(msg):
    msg = norm(msg)
    if isinstance(msg.get("reactions"), list):
        msg["reactions"] = [raw_keys(r) for r in msg["reactions"]]
    if msg.get("createdTime") == PU.FAILED_COPY_CREATED_MS:
        msg["createdTime"] = "<failed>"
    return msg


def norm_local(section, data):
    data = norm(data)
    if section == "readRanges":
        for row in data.values():
            row["syncedAt"] = bool(row.get("syncedAt"))
    return data


def event(ev):
    ev = norm(ev)
    if isinstance(ev.get("message"), dict):
        ev["message"] = norm_msg(ev["message"])
    return ev


def decision(d):
    if d is None:
        return None
    kind, force, code = d
    return {"resend": force, "code": code} if kind == "resend" else {"failed": code}


# ── fakes ──

class Device:
    def __init__(self, d: Path):
        self.tokens_file = d / "android_tokens.json"
        self.e2ee_keys_file = d / "android_e2ee_keys.json"


class KeyStub:
    def __init__(self, keys):
        self._my_keys, self.own_key_dropped = {k: b"k" for k in keys}, False


class Fake:
    platform = "android"
    e2ee_policy = None
    relation = AndroidClient.relation
    get_contacts_v3 = AndroidClient.get_contacts_v3
    get_profile = AndroidClient.get_profile

    def __init__(self, d: Path, mid):
        self.mid, self.e2ee = mid, None
        self.device = Device(d)
        self.local = AndroidLocalStore(local_file(self.device.tokens_file), mid)
        self.state = AndroidAccountState(state_file(self.device.tokens_file), mid)
        self.log, self.answers, self.key_answers, self.e2ee_errors = [], {}, {}, []
        self.counters = {}

    def next_counter(self, key, start=1, max_value=2 ** 31 - 1):
        n = self.counters.get(key, start - 1) + 1
        self.counters[key] = start if n > max_value else n
        return self.counters[key]

    def call(self, method, params=None, *, path=None, **kw):
        path = path or "/S4"
        req = TCompactProtocol.write_request(method, params or [], SEQID)
        spec = self.answers.get(method)
        if isinstance(spec, list):
            spec = spec.pop(0) if len(spec) > 1 else spec[0]
        data = spec(params) if callable(spec) else (spec or b"")
        self.log.append({"kind": "call", "path": path, "method": method, "request": req.hex(), "reply": data.hex()})
        if not data:
            return None
        return unwrap_result(method, TCompactProtocol.read_response(data))

    def _key(self, name, *args):
        r = self.key_answers[name].pop(0)
        self.log.append({"kind": "key", "method": name, "args": E2.jsonable(list(args)), "answer": r})
        if "err" in r:
            raise E2.TalkError(r["err"])
        return copy.deepcopy(r["ok"])

    def negotiate_e2ee_public_key(self, mid):
        return self._key("negotiateE2EEPublicKey", mid)

    def get_e2ee_public_key(self, mid, ver, kid):
        return self._key("getE2EEPublicKey", mid, ver, kid)

    def get_last_e2ee_public_keys(self, chat):
        return self._key("getLastE2EEPublicKeys", chat)

    def get_last_e2ee_group_shared_key(self, ver, chat):
        return self._key("getLastE2EEGroupSharedKey", ver, chat)

    def get_e2ee_group_shared_key(self, ver, chat, gid):
        return self._key("getE2EEGroupSharedKey", ver, chat, gid)

    def _handle_e2ee_error(self, code, to):
        result = self.e2ee_errors.pop(0)
        self.log.append({"kind": "e2ee_error", "code": code, "to": to, "result": result})
        return result


# ── runner ──

def run(name, steps, mid=ME, e2ee=False):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = Fake(tmp, mid)
        if e2ee:
            keys = {mid: {str(E2.KEY_IDS[mid]): {"keyId": E2.KEY_IDS[mid], "privateKey": E2.b64(E2.PRIV[mid]),
                                                 "publicKey": E2.b64(E2.PUB[mid])}}}
            c.device.e2ee_keys_file.write_text(json.dumps(keys))
            c.e2ee = A.AndroidE2EE(c)
        db = AndroidLocalDB(db_file(c.device.tokens_file), mid)
        sleeps, spawned, worker_sleeps = [], [], []
        retry = PU.ContactRetryWorker(c, sleep=lambda s: None, spawn=spawned.append)
        proc = PU.OperationProcessor(c, db, sleep=sleeps.append, background=lambda fn: fn(), contact_retry=retry)
        entries = {}
        out_steps = []
        for step in steps:
            kind = step["op"]
            if kind in PY_ONLY:
                getattr(c, kind).update(step["value"]) if kind != "e2ee_errors" else c.e2ee_errors.extend(step["value"])
                continue
            step = copy.deepcopy(step)
            start = len(c.log)
            res = None
            try:
                if kind == "apply":
                    step["ops"] = [op_hex(o) for o in step["ops"]]
                    res = {"events": [event(e) for e in proc.apply([decode_op(h) for h in step["ops"]])]}
                elif kind == "handle":
                    step["operation"] = op_hex(step["operation"])
                    ev = proc.handle(decode_op(step["operation"]))
                    res = {"event": event(ev) if ev else None}
                elif kind == "add_message":
                    db.add_message(step["chat"], step["message"], count_unread=step["count_unread"],
                                   update_last=step.get("update_last", True))
                elif kind == "clear_unread":
                    db.clear_unread(step["chat"], step["read_up"])
                elif kind == "unsend":
                    db.unsend_message(step["id"], step["kind"])
                elif kind == "ensure_chat":
                    db.ensure_chat(step["chat"])
                elif kind == "local_put":
                    c.local.put(step["section"], step["key"], step["value"])
                elif kind == "config":
                    c.state.set_value(step["key"], step["value"])
                elif kind == "save_flow":
                    c.state.save_media_flow(step["chat"], {"1": 1, "2": 1, "3": 1, "14": 1}, FAR)
                elif kind == "register":
                    entries[step["seq"]] = PU.INFLIGHT_SENDS.register(mid, step["seq"], step["to"])
                elif kind == "claim":
                    res = {"claimed": entries[step["seq"]].claim()}
                elif kind == "decide":
                    e = entries[step["seq"]]
                    e.decision = None if step["decision"] is None else ("failed", None, step["decision"])
                    e.decided.set()
                elif kind == "respond":
                    res = {"decision": decision(PU.INFLIGHT_SENDS.respond(mid, step["seq"], entries[step["seq"]],
                                                                          wait_s=0))}
                elif kind == "retry_worker":
                    ws = []
                    w = PU.ContactRetryWorker(c, sleep=ws.append, spawn=lambda fn: fn())
                    w.enqueue(step["mid"])
                    res = {"sleeps": ws}
                elif kind == "run_spawned":
                    spawned.pop()()
                elif kind == "uen":
                    raw = TCompactProtocol.read_response(bytes.fromhex(step["response"]))[0]
                    PU.UniversalEvents(c, db, clock_ms=lambda: step["now"], rand=lambda a, b: a + 1).store(raw)
                elif kind == "key_backup":
                    saved, c.e2ee = c.e2ee, KeyStub(step["keys"])
                    ks = []
                    try:
                        res = {"result": PU.validate_lifetime_key_backup(c, sleep=ks.append), "sleeps": ks}
                    finally:
                        c.e2ee = saved
                else:
                    raise AssertionError(kind)
            except Exception as ex:
                res = {"error": type(ex).__name__}
            step["result"] = res
            step["log"] = c.log[start:]
            out_steps.append(step)
        state = {
            "chats": sorted(({"chat_id": r["chat_id"], "type": r["type"], "last_from_mid": r["last_from_mid"],
                              "last_message": r["last_message"], "last_message_id": r["last_message_id"],
                              "last_created_time": r["last_created_time"], "message_count": r["message_count"],
                              "read_message_count": r["read_message_count"], "read_up": r["read_up"],
                              "is_archived": bool(r["is_archived"])} for r in db.chats()), key=lambda r: r["chat_id"]),
            "messages": {r["chat_id"]: [norm_msg(x) for x in db.messages(r["chat_id"], limit=1000)]
                         for r in db.chats()},
            "sync": {k: db.sync_state()[k] for k in ("local_revision", "global_revision", "individual_revision")},
            "uen": db.uen_jobs(),
            "local": {s: norm_local(s, c.local.section(s)) for s in SECTIONS},
            "profile": c.local.profile(),
            "e2ee_enable": bool(c.state.e2ee_enable),
            "flows": {chat: c.state.media_flow(chat) is not None for chat in FLOW_CHATS},
            "negotiation": norm(dict(c.e2ee._negotiation)) if e2ee else None,
            "sleeps": sleeps,
            "spawned": len(spawned),
        }
        return {"name": name, "mid": mid, "e2ee": e2ee, "steps": out_steps, "state": state}


# ── scenarios ──

def scenarios():
    S = []
    S.append(run("session_operations", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(10, 26, msg=m("100", PEER, ME, "hi", 1700000000000)),
                                op(11, 26, msg=m("101", PEER, ME, "again", 1700000000500)),
                                op(11, 26, msg=m("999", PEER, ME, "old", 1700000000600)),
                                op(12, 25, msg=m("102", ME, PEER, "mine", 1700000000700)),
                                op(13, 99),
                                op(14, 26, msg=m("200", PEER2, GROUP, "group", 1700000000800, to_type=2))]},
        {"op": "apply", "ops": [op(15, 40, PEER, "101")]},
        {"op": "apply", "ops": [op(10, 26, msg=m("100", PEER, ME, "hi", 1700000000000))]},
    ]))
    S.append(run("unread_rules", [
        {"op": "local_put", "section": "contacts", "key": PEER, "value": {"mid": PEER}},
        {"op": "apply", "ops": [op(1, 26, msg=m("300", PEER, ME, "x", 1700000000000, meta={"UNSENT": "1"})),
                                op(2, 26, msg=m("301", PEER, ME, None, 1700000000100, ct=6, meta={"RESULT": "NORMAL"})),
                                op(3, 26, msg=m("302", PEER, ME, None, 1700000000200, ct=6,
                                                meta={"RESULT": "INFO", "GC_EVT_TYPE": "S"})),
                                op(4, 26, msg=m("303", PEER, ME, None, 1700000000300, ct=6,
                                                meta={"voipResult": "INFO", "voipGcEventType": "E"})),
                                op(5, 26, msg=m("304", PEER, ME, "y", 1700000000400, meta={"RESULT": "x"}))]},
    ]))
    S.append(run("sender_second_sync", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo(known=set())}},
        {"op": "apply", "ops": [op(1, 26, msg=m("1", PEER, ME, "a", 10))]},
        {"op": "answers", "value": {"getContactsV3": contacts_echo(blocked=(PEER2,))}},
        {"op": "apply", "ops": [op(2, 26, msg=m("2", PEER2, ME, "b", 20)),
                                op(3, 26, msg=m("3", PEER2, GROUP, "c", 30, to_type=2)),
                                op(4, 26, msg=m("4", PEER2, ME, "d", 40))]},
    ]))
    S.append(run("unknown_room", [
        {"op": "answers", "value": {"getRoomsV2": rooms_answer([(ROOM, [PEER, ME])]),
                                    "getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 26, msg=m("1", PEER, ROOM, "r", 10, to_type=1)),
                                op(2, 26, msg=m("2", PEER, ROOM, "r2", 20, to_type=1))]},
    ]))
    S.append(run("forced_logout", [
        {"op": "add_message", "chat": PEER, "message": m("1", PEER, ME, "x", 1), "count_unread": True},
        {"op": "apply", "ops": [op(4, 99), op(5, 72)]},
    ]))
    S.append(run("unsend", [
        {"op": "add_message", "chat": PEER, "message": m("10", PEER, ME, "a", 100), "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("11", PEER, ME, "b", 200), "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("12", PEER, ME, "c", 300), "count_unread": True},
        {"op": "clear_unread", "chat": PEER, "read_up": "10"},
        {"op": "add_message", "chat": PEER, "message": m("13", PEER, ME, "d", 400), "count_unread": True},
        {"op": "apply", "ops": [op(1, 65, PEER, "13")]},
        {"op": "apply", "ops": [op(2, 65, PEER, "13")]},
        {"op": "config", "key": "function.chatroom.message.unsend.mark", "value": "Y"},
        {"op": "apply", "ops": [op(3, 64, None, "11"), op(4, 65, None, "12", "1"), op(5, 65, None, "10"),
                                op(6, 65, None, "999")]},
    ]))
    S.append(run("chat_removed_hidden", [
        *[{"op": "add_message", "chat": chat, "message": m(i, PEER, chat if chat != PEER else ME, "x", 100),
           "count_unread": True} for chat, i in ((PEER, "1"), (ROOM, "2"), (GROUP, "3"), (PEER2, "4"))],
        {"op": "apply", "ops": [op(1, 41, PEER), op(2, 41, ROOM)]},
        {"op": "apply", "ops": [op(3, 137, GROUP, "2", "1")]},
        {"op": "apply", "ops": [op(4, 137, GROUP, "3", "1"), op(5, 137, GROUP, "3", "1")]},
        {"op": "apply", "ops": [op(6, 46)]},
    ]))
    S.append(run("edit_update", [
        {"op": "add_message", "chat": PEER, "message": m("10", PEER, ME, "old", 100, meta={"A": "1", "UPDATED_TIME": "5"}),
         "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("11", ME, PEER, "mine", 200), "count_unread": False},
        {"op": "apply", "ops": [op(1, 158, msg=m("10", PEER, ME, "x", 100)),
                                op(2, 159, msg=m("10", PEER, PEER2, "x", 100, meta={"UPDATED_TIME": "9"})),
                                op(3, 159, msg=m("10", PEER, ME, "older", 100, meta={"UPDATED_TIME": "4"})),
                                op(4, 159, msg=m("10", PEER, ME, "new", 100,
                                                 meta={"UPDATED_TIME": "9", "IS_EDITED_MESSAGE": "true", "Z": "z"})),
                                op(5, 158, msg=m("11", ME, PEER, "edited", 200, meta={"UPDATED_TIME": "1"})),
                                op(6, 99, msg={"id": "10", "contentMetadata": {"B": "2"}}),
                                op(7, 99, msg={"id": "77", "contentMetadata": {"B": "2"}})]},
    ]))
    S.append(run("read_counts", [
        {"op": "save_flow", "chat": GROUP},
        {"op": "answers", "value": {"getMessageReadRange": exc(1, "x")}},
        {"op": "apply", "ops": [op(1, 55, GROUP, PEER, "100")]},
        {"op": "answers", "value": {"getMessageReadRange": read_range_reply(
            GROUP, PEER2, [[[10, 1, 0], [10, 2, 50], [10, 3, 1], [10, 4, 2]]])}},
        {"op": "apply", "ops": [op(2, 55, GROUP, PEER, "100", created=10)]},
        {"op": "apply", "ops": [op(3, 55, GROUP, PEER, "120", created=20), op(4, 55, GROUP, PEER, "130", created=15)]},
        {"op": "apply", "ops": [op(5, 60, GROUP, PEER, "150", created=30), op(6, 61, GROUP, PEER),
                                op(7, 55, PEER, ME, "5", created=40)]},
    ]))
    S.append(run("group_sync", [
        {"op": "answers", "value": {"getChats": chat_answer([ME, PEER], [PEER2]), "getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 122, GROUP, "1", "x")]},
        {"op": "ensure_chat", "chat": GROUP},
        {"op": "answers", "value": {"getChats": chat_answer([PEER])}},
        {"op": "apply", "ops": [op(2, 121, GROUP)]},
        {"op": "answers", "value": {"getChats": exc(10, "not a member")}},
        {"op": "local_put", "section": "groups", "key": GROUP, "value": {"chatMid": GROUP}},
        {"op": "apply", "ops": [op(3, 120, GROUP)]},
        {"op": "answers", "value": {"getChats": ok(12, [[15, 1, [12, []]]])}},
        {"op": "apply", "ops": [op(4, 120, GROUP)]},
    ]))
    S.append(run("group_members", [
        {"op": "answers", "value": {"getChats": chat_answer([ME, PEER]), "getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 120, GROUP)]},
        {"op": "apply", "ops": [op(2, 123, GROUP, PEER2)]},
        {"op": "apply", "ops": [op(3, 130, GROUP, PEER2)]},
        {"op": "add_message", "chat": GROUP, "message": m("1", PEER, GROUP, "hi", 10, 2), "count_unread": True},
        {"op": "apply", "ops": [op(4, 133, GROUP, "x", PEER2)]},
        {"op": "apply", "ops": [op(5, 128, GROUP, ME)]},
        {"op": "answers", "value": {"getChats": chat_answer([PEER], [ME])}},
        {"op": "apply", "ops": [op(6, 124, GROUP, PEER, ME + "\x1e" + PEER2, created=777)]},
        {"op": "apply", "ops": [op(7, 126, GROUP, "x", ME)]},
        {"op": "answers", "value": {"getChats": chat_answer([ME, PEER])}},
        {"op": "apply", "ops": [op(8, 129, GROUP)]},
        {"op": "local_put", "section": "messageRequestBox", "key": "chatIds", "value": [GROUP]},
        {"op": "apply", "ops": [op(9, 127, GROUP)]},
        {"op": "apply", "ops": [op(10, 155, PEER, "1"), op(11, 156, PEER2, "2"), op(12, 156, PEER, "0")]},
        {"op": "answers", "value": {"getChats": chat_answer([ME, PEER], [PEER2])}},
        {"op": "apply", "ops": [op(13, 120, GROUP), op(14, 124, GROUP, PEER, PEER2, created=5),
                                op(15, 125, GROUP, PEER2), op(16, 132, GROUP, PEER), op(17, 131, GROUP)]},
    ]))
    S.append(run("chat_meta_sync_all", [
        {"op": "local_put", "section": "groups", "key": GROUP, "value": {"chatMid": GROUP, "_membership": "MEMBER"}},
        {"op": "answers", "value": {"getChats": chat_answer([], extra=[[2, 8, True], [2, 9, False]])}},
        {"op": "apply", "ops": [op(1, 138)]},
    ]))
    S.append(run("rooms", [
        {"op": "save_flow", "chat": ROOM},
        {"op": "answers", "value": {"getRoomsV2": rooms_answer([(ROOM, [ME, PEER])]),
                                    "getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 20, ROOM, created=55)]},
        {"op": "apply", "ops": [op(2, 21, ROOM, PEER2)]},
        {"op": "apply", "ops": [op(3, 24, ROOM, PEER2)]},
        {"op": "apply", "ops": [op(4, 80, ROOM, "2"), op(5, 80, ROOM, "1"), op(6, 22, ROOM, "a", "b"),
                                op(7, 100, ROOM), op(8, 101, PEER2, "x", "{}")]},
        {"op": "apply", "ops": [op(9, 23, ROOM)]},
        {"op": "answers", "value": {"getRoomsV2": exc(9, "invalid")}},
        {"op": "apply", "ops": [op(10, 20, ROOM)]},
    ]))
    S.append(run("contacts", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 4, PEER), op(2, 6, PEER2), op(3, 7, PEER2)]},
        {"op": "answers", "value": {"getContactsV3": exc(1, "x")}},
        {"op": "apply", "ops": [op(4, 4, PEER)]},
        {"op": "config", "key": PU.CONTACT_RETRY_KEY, "value": "3"},
        {"op": "retry_worker", "mid": PEER},
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "run_spawned"},
    ]))
    S.append(run("update_contact", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 49, PEER, "1"), op(2, 49, PEER, "10")]},
        {"op": "answers", "value": {"getFriendDetails": ok(12, [[13, 1, [11, 12, {PEER: [[12, 1, [[8, 1, 5]]]]}]]])}},
        {"op": "apply", "ops": [op(3, 49, PEER, "10")]},
        {"op": "apply", "ops": [op(4, 49, PEER, "4"), op(5, 49, PEER, ""), op(6, 8, PEER), op(7, 33, PEER2)]},
        {"op": "answers", "value": {"getFriendDetails": ok(12, [[15, 1, [12, [[[11, 1, PEER2]]]]]])}},
        {"op": "apply", "ops": [op(8, 49, PEER, "8")]},
    ]))
    S.append(run("profile_settings", [
        {"op": "save_flow", "chat": PEER},
        {"op": "answers", "value": {"getProfile": ok(12, [[11, 1, ME], [11, 20, "Me"], [11, 24, "hello"]]),
                                    "getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 1, "2")]},
        {"op": "apply", "ops": [op(2, 1, "2", "other-profile"), op(3, 3), op(4, 82)]},
        {"op": "apply", "ops": [op(5, 2, PEER, "128"), op(6, 2, PEER, "8")]},
        {"op": "answers", "value": {"getTargetProfiles": ok(12, [[15, 1, [12, [
            [[11, 1, PEER], [12, 3, [[11, 2, "New"], [12, 4, [[11, 1, "st"]]]]]]]]]])}},
        {"op": "apply", "ops": [op(7, 2, PEER, "2"), op(8, 2, ME, "2")]},
        {"op": "answers", "value": {"getSettingsAttributes2": ok(12, [[2, 61, True]])}},
        {"op": "apply", "ops": [op(9, 36, None, None, "33\x1e10\x1e33")]},
        {"op": "apply", "ops": [op(10, 36, None, None, "10\x1e12"), op(11, 118, "x", "y"), op(12, 73)]},
        {"op": "config", "key": "function.premium.common.service", "value": "Y"},
        {"op": "config", "key": "function.premium.common.subprofile.enabled", "value": "Y"},
        {"op": "local_put", "section": "subscription", "key": "active", "value": True},
        {"op": "apply", "ops": [op(13, 1)]},
    ]))
    S.append(run("uen", [
        {"op": "uen", "now": 1_000_000, "response": ok(12, [
            [12, 3, [[13, 1, [8, 12, {11: [[8, 1, 11], [10, 2, 0], [10, 3, 0]], 15: [[8, 1, 15], [10, 2, 0], [10, 3, 1]],
                                      21: [[8, 1, 21]], 4: [[8, 1, 4], [10, 2, 0], [10, 3, 10], [10, 4, 0], [2, 5, True]],
                                      999: [[8, 1, 999]]}]], [10, 2, 77]]],
            [12, 4, [[15, 1, [8, [131072, 1]]], [10, 2, 88]]]]).hex()},
    ]))
    S.append(run("reactions", [
        {"op": "add_message", "chat": PEER, "message": m("100", PEER, ME, "hi", 10), "count_unread": True},
        {"op": "apply", "ops": [op(1, 139, "100", json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": 3}}),
                                   created=111)]},
        {"op": "apply", "ops": [op(2, 140, "100", json.dumps({"chatMid": PEER, "curr": {"paidReactionType": {
            "productId": "p/1", "emojiId": "e1", "resourceType": 2, "version": 1.0, "x": "\u2028\t", "f": 2.5e-7}}}),
            PEER, created=222)]},
        {"op": "apply", "ops": [op(3, 140, "100", json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": "7"}}),
                                   PEER, created=333)]},
        {"op": "apply", "ops": [op(4, 139, "100", json.dumps({"chatMid": PEER}))]},
        *[{"op": "handle", "operation": bad} for bad in (
            op(5, 139, "100", "{}"), op(5, 139, "100", "x"), op(5, 139, "100", ""), op(5, 139, "abc", json.dumps(
                {"chatMid": PEER, "curr": {"predefinedReactionType": 2}})),
            op(5, 140, "100", json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": 2}})),
            op(5, 139, "0", json.dumps({"chatMid": PEER})), op(5, 139, "-1", json.dumps({"chatMid": PEER})))],
    ]))
    S.append(run("failed_delivery", [
        {"op": "add_message", "chat": PEER, "message": m("10", PEER, ME, "hi", 100), "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("11", ME, PEER, "mine", 200), "count_unread": False},
        {"op": "add_message", "chat": PEER, "message": {**m("12", ME, PEER, None, 300), "contentType": 1},
         "count_unread": False},
        {"op": "clear_unread", "chat": PEER, "read_up": "12"},
        {"op": "apply", "ops": [op(1, 142, PEER, "11", "1"), op(2, 142, PEER, "12", "2")]},
        {"op": "add_message", "chat": PEER, "message": m("20", PEER, ME, "theirs", 400), "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("21", ME, PEER, "x", 410), "count_unread": False},
        {"op": "unsend", "id": "21", "kind": "UNSENT"},
        {"op": "add_message", "chat": PEER, "message": {**m("22", ME, PEER, None, 420), "contentType": 4},
         "count_unread": False},
        {"op": "add_message", "chat": PEER, "message": {**m("23", ME, PEER, None, 430), "contentType": 6},
         "count_unread": False},
        {"op": "apply", "ops": [op(3, 142, PEER, "20", "1"), op(4, 142, PEER, "21", "1"), op(5, 142, PEER, "22", "1"),
                                op(6, 142, PEER, "23", "1"), op(7, 142, PEER, "23", "3"), op(8, 142, " ", "23", "2"),
                                op(9, 142, PEER, "99", "2"), op(10, 142, PEER, "23", "2")]},
        {"op": "add_message", "chat": PEER2, "message": m("30", ME, PEER2, "y", 100), "count_unread": False},
        {"op": "local_put", "section": "unregistered", "key": PEER2, "value": True},
        {"op": "apply", "ops": [op(11, 142, PEER2, "30", "1")]},
        {"op": "local_put", "section": "unregistered", "key": PEER2, "value": None},
        {"op": "local_put", "section": "contacts", "key": PEER2, "value": {"mid": PEER2, "capableBuddy": True}},
        {"op": "apply", "ops": [op(12, 142, PEER2, "30", "1")]},
        {"op": "add_message", "chat": GROUP, "message": m("40", ME, GROUP, "g", 100, to_type=2), "count_unread": False},
        {"op": "local_put", "section": "groups", "key": GROUP, "value": {"chatMid": GROUP, "_membership": "INVITED"}},
        {"op": "apply", "ops": [op(13, 142, GROUP, "40", "1")]},
        {"op": "local_put", "section": "groups", "key": GROUP, "value": {"chatMid": GROUP, "_membership": "MEMBER"}},
        {"op": "apply", "ops": [op(14, 142, GROUP, "40", "1")]},
        {"op": "add_message", "chat": ROOM, "message": m("50", ME, ROOM, "r", 100, to_type=1), "count_unread": False},
        {"op": "apply", "ops": [op(15, 142, ROOM, "50", "1")]},
        {"op": "local_put", "section": "rooms", "key": ROOM, "value": {"mid": ROOM, "memberMids": [PEER]}},
        {"op": "apply", "ops": [op(16, 142, ROOM, "50", "1")]},
    ]))
    S.append(run("failed_send", [
        {"op": "apply", "ops": [op(1, 54, "IOS", "82", reqSeq=7), op(2, 54, "android", "82", reqSeq=7)]},
        {"op": "register", "seq": 11, "to": PEER},
        {"op": "e2ee_errors", "value": [True, None]},
        {"op": "apply", "ops": [op(3, 54, "ANDROID", "82", reqSeq=11), op(4, 54, "ANDROID", "82", reqSeq=11)]},
        {"op": "respond", "seq": 11},
        {"op": "register", "seq": 12, "to": PEER},
        {"op": "apply", "ops": [op(5, 54, "ANDROID", "10", reqSeq=12)]},
        {"op": "respond", "seq": 12},
        {"op": "register", "seq": 13, "to": PEER},
        {"op": "respond", "seq": 13},
        {"op": "apply", "ops": [op(6, 54, "ANDROID", "82", reqSeq=13)]},
        {"op": "register", "seq": 14, "to": PEER},
        {"op": "apply", "ops": [op(7, 25, msg=m("90", ME, PEER, "t", 1), reqSeq=14)]},
        {"op": "respond", "seq": 14},
        {"op": "register", "seq": 15, "to": GROUP},
        {"op": "apply", "ops": [op(8, 54, "ANDROID", "83", reqSeq=15)]},
        {"op": "respond", "seq": 15},
        {"op": "register", "seq": 16, "to": PEER},
        {"op": "apply", "ops": [op(9, 54, "ANDROID", "x", reqSeq=16)]},
        {"op": "respond", "seq": 16},
        {"op": "register", "seq": 21, "to": PEER},
        {"op": "claim", "seq": 21},
        {"op": "claim", "seq": 21},
        {"op": "decide", "seq": 21, "decision": 91},
        {"op": "respond", "seq": 21},
    ]))
    S.append(run("key_backup", [
        {"op": "answers", "value": {"validateLifetimeKeyBackup": ok(12, [[15, 1, [12, []]]])}},
        {"op": "key_backup", "keys": [1234, 1300]},
        {"op": "answers", "value": {"validateLifetimeKeyBackup": exc(10, "", fid=1)}},
        {"op": "key_backup", "keys": [1]},
        {"op": "answers", "value": {"validateLifetimeKeyBackup": exc(2, "", fid=1)}},
        {"op": "key_backup", "keys": []},
        {"op": "answers", "value": {"validateLifetimeKeyBackup": ok(12, [])}},
        {"op": "apply", "ops": [op(1, 153)]},
        {"op": "local_put", "section": "lifetimeE2eeKeyStore", "key": "initial_backup_key_byte_array", "value": "x"},
        {"op": "key_backup", "keys": []},
    ]))
    S.append(run("features", [
        {"op": "add_message", "chat": PEER, "message": {**m("70", PEER, ME, None, 10), "contentType": 2},
         "count_unread": True},
        {"op": "add_message", "chat": PEER, "message": m("71", PEER, ME, "t", 11), "count_unread": True},
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "apply", "ops": [op(1, 45, None, None, "70"), op(2, 45, None, None, "71"), op(3, 45, None, None, "72"),
                                op(4, 59, json.dumps({"from": PEER2}), status=1),
                                op(5, 59, json.dumps({"from": PEER2})), op(6, 59, "nope"), op(7, 59, json.dumps([1])),
                                op(8, 59, json.dumps({"from": PEER2})), op(9, 30, GROUP, "5", "c"), op(10, 134, PEER)]},
    ]))
    peer, me = E2.PEER, E2.ME
    with tempfile.TemporaryDirectory() as d:
        enc = E2.encrypted(peer, {"from": peer, "to": me, "toType": 0, "contentType": 0, "text": "加密 hi",
                                  "contentMetadata": {}, "id": "500", "createdTime": 1000},
                           {"specVersion": 2, "allowedTypes": [0, 15], "keyId": E2.KEY_IDS[me]}, Path(d), E2.public_key)[1]
    neg = {"ok": {"allowedTypes": [0, 15], "publicKey": E2.public_key(peer), "specVersion": 2}}
    S.append(run("e2ee", [
        {"op": "answers", "value": {"getContactsV3": contacts_echo()}},
        {"op": "key_answers", "value": {"getE2EEPublicKey": [{"ok": E2.public_key(peer)}],
                                        "negotiateE2EEPublicKey": [neg, neg, neg]}},
        {"op": "apply", "ops": [op(1, 26, msg={**enc, "chunks": [E2.b64(E2.E._b(x)) for x in enc["chunks"]]})]},
        {"op": "apply", "ops": [op(2, 26, msg=m("501", peer, me, "plain", 1100)),
                                op(3, 26, msg={**m("502", peer, me, "img", 1200, ct=1), "contentMetadata": {}}),
                                op(4, 159, msg={**enc, "chunks": [E2.b64(E2.E._b(x)) for x in enc["chunks"]],
                                                "contentMetadata": {**enc["contentMetadata"], "UPDATED_TIME": "3"}}),
                                op(5, 26, msg={**m("503", peer, me, None, 1300), "chunks": [E2.b64(b"\x01" * 4)] * 5,
                                               "contentMetadata": {"e2eeVersion": "2"}})]},
    ], mid=me, e2ee=True))
    return S


if __name__ == "__main__":
    E2.deterministic_random()
    PU._background = lambda fn: fn()
    write("android_push_ops.json", {"accounts": {m_: {"keyId": E2.KEY_IDS[m_], "private": E2.b64(E2.PRIV[m_])}
                                         for m_ in E2.KEY_IDS},
                            "failed_copy_created_ms": PU.FAILED_COPY_CREATED_MS, "scenarios": scenarios()})
