import base64
import gzip
import hashlib
import itertools
import json
import os
import tempfile
import time
from pathlib import Path

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]

from _out import write

from src.account.backend import LineError
from src.android import client as AC
from src.android import config as A
from src.android import e2ee as AE
from src.android.backend import AndroidBackend
from src.android.compact import CompactError
from src.android.settings import device_file, state_file
from src.common.thrift import types
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields
from src.native import e2ee as NE
from src.native.transport import NativeError, NativeTransport

NOW = 1_800_000_000
ME, PEER, OTHER = "u" + "a" * 32, "u" + "b" * 32, "u" + "c" * 32
GROUP = "c" + "d" * 32
SQ_CHAT, SQ_MEMBER, SQ_THREAD = "m" + "5" * 32, "p" + "b" * 32, "t" + "6" * 32
ANDROID_ID = "0123456789abcdef"
KEY_IDS = {ME: 11, PEER: 22, OTHER: 33}
PRIV = {m: hashlib.sha256(m.encode()).digest() for m in KEY_IDS}
PUB = {m: NE.public_of(p) for m, p in PRIV.items()}
GROUP_PRIV = hashlib.sha256(b"group").digest()

time.time = lambda: float(NOW)
AC.hash = lambda value: 0x1234567
_noise = itertools.count(1)
NE.os.urandom = lambda n: bytes((next(_noise) * 31 + i) % 256 for i in range(n))
_keys = itertools.count(1)
AE.generate_key = lambda: (lambda p: (p, NE.public_of(p)))(hashlib.sha256(b"gen%d" % next(_keys)).digest())


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def ok(name, value_fields):
    return Resp(reply(name, [[12, 0, value_fields]]))


def exc(name, code, message="x"):
    return Resp(reply(name, [[12, 1, [[8, 1, code], [11, 2, message]]]]))


def zz(n, bits=64):
    v = ((n << 1) ^ (n >> (bits - 1))) & ((1 << bits) - 1)
    out = bytearray()
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def compact_ok(n):
    return Resp(b"\x01" + zz(0, 32) + zz(6000 + n) + zz(1700000000002))


def compact_err(code):
    return Resp(b"\x00" + zz(code, 32))


def json_resp(data, status=200, gz=False):
    raw = json.dumps(data).encode()
    return Resp(gzip.compress(raw, mtime=0) if gz else raw, status=status)


class Resp:
    def __init__(self, content, status=200, headers=None):
        self.content, self.status_code, self.text = content, status, ""
        self.headers = headers or {}


def message_reply():
    return ok("sendMessage", [[11, 4, "5000"], [10, 5, 1700000000001]])


def public_key_fields(mid):
    return [[8, 1, 1], [8, 2, KEY_IDS[mid]], [11, 4, PUB[mid]]]


def negotiation(mid, allowed=(0, 1, 2, 3, 14, 15)):
    return ok("negotiateE2EEPublicKey", [[15, 1, [8, list(allowed)]], [12, 2, public_key_fields(mid)], [8, 3, 2]])


def group_key_fields(receiver=ME, creator=OTHER, gid=7):
    shared = NE.shared_secret(PRIV[creator], PUB[receiver])
    return [[8, 1, 1], [8, 2, gid], [11, 3, creator], [8, 4, KEY_IDS[creator]], [11, 5, receiver],
            [8, 6, KEY_IDS[receiver]], [11, 7, NE.wrap_group_key(shared, GROUP_PRIV)], [15, 8, [8, [0, 15]]],
            [8, 9, 2]]


def default_answer(name, path):
    if path in ("/CA5", "/ECA5"):
        return None
    if name == "sendMessage" and path == "/S4":
        return message_reply()
    if name in ("sendChatChecked", "unsendMessage", "react", "cancelReaction"):
        return Resp(reply(name, []))
    if name == "getE2EEPublicKey":
        return None
    raise AssertionError((path, name))


class Fake:
    def __init__(self):
        self.calls = []
        self.script = []

    def queue(self, *answers):
        self.script.extend(answers)

    def close(self):
        pass

    def _answer(self, rec, default):
        ans = self.script.pop(0) if self.script else default()
        if ans is None:
            raise AssertionError(f"no answer for {rec['method'] or rec['url']}")
        if isinstance(ans, Exception):
            rec["reply"] = {"io": str(ans)}
            raise ans
        rec["reply"] = {"status": ans.status_code, "body": ans.content.hex(),
                        "headers": [[k, v] for k, v in ans.headers.items()]}
        return ans

    def post(self, url, content=None, headers=None, timeout=None):
        path = url.split("legy.line-apps.com", 1)[1]
        if path in ("/CA5", "/ECA5"):
            name = "sendMessage"
        else:
            name, _, _ = TCompactProtocol.Reader(content).read_message_begin()
        rec = {"kind": "post", "path": path, "method": name,
               "headers": [[k, v] for k, v in (headers or {}).items()], "body": content.hex()}
        if path == "/ECA5" or (name == "sendMessage" and b"e2eeVersion" in content):
            rec["random"] = True
        if name == "registerE2EEGroupKey":
            rec["random"] = True
        self.calls.append(rec)
        n = len(self.calls)
        return self._answer(rec, lambda: compact_ok(n) if path in ("/CA5", "/ECA5") else default_answer(name, path))

    def get(self, url, headers, timeout=None):
        rec = {"kind": "get", "url": url, "method": "", "headers": [list(h) for h in headers], "body": ""}
        self.calls.append(rec)
        return self._answer(rec, lambda: None)

    def post_exact(self, url, body, headers, timeout=None):
        rec = {"kind": "post_exact", "url": url, "method": "", "headers": [list(h) for h in headers],
               "body": body.hex()}
        self.calls.append(rec)
        return self._answer(rec, lambda: None)


def use_tmp(tmp: Path):
    A.TOKENS_FILE = tmp / "android_tokens.json"
    A.CERT_FILE = tmp / "android_sqr_cert"
    A.E2EE_KEYS_FILE = tmp / "android_e2ee_keys.json"
    A.DB_KEYS_FILE = tmp / "android_db_keys.json"
    device_file(A.TOKENS_FILE).write_text(json.dumps({"android_id": ANDROID_ID}))


def write_keys():
    A.E2EE_KEYS_FILE.write_text(json.dumps({ME: {str(KEY_IDS[ME]): {
        "keyId": KEY_IDS[ME], "privateKey": base64.b64encode(PRIV[ME]).decode(),
        "publicKey": base64.b64encode(PUB[ME]).decode()}}}))


class Run:
    def __init__(self, e2ee=False):
        self.fake = Fake()
        self.e2ee = e2ee
        if e2ee:
            write_keys()
        self.steps = []
        self.client = None
        self.restart()

    def restart(self):
        AC._REQ_SEQ.clear()
        AC._STARTED.clear()
        self.client = AC.AndroidClient("TOKEN", ME, transport=NativeTransport(client=self.fake,
                                                                                device=A.ANDROID_TABLET),
                                       e2ee=self.e2ee)
        self.backend = AndroidBackend(self.client)

    def step(self, op, **args):
        entry = {"op": op, "args": args, "from": len(self.fake.calls)}
        try:
            entry["result"] = jsonable(self.run(op, args))
        except Exception as e:  # noqa: BLE001
            entry["error"] = {"kind": type(e).__name__, "code": getattr(e, "code", None), "message": str(e)}
        self.steps.append(entry)
        return entry

    def run(self, op, a):
        c, b = self.client, self.backend
        if op == "restart":
            return self.restart()
        if op == "config":
            return c.state.apply_configurations(a["revision"], a["map"])
        if op == "e2ee_enable":
            return c.state.set_e2ee_enable(a["value"])
        if op == "media_flow_save":
            return c.state.save_media_flow(a["chat"], a["flows"], a["expires"])
        if op == "local_put":
            return c.local.put(a["section"], a["key"], a["value"])
        if op == "profile":
            return c.local.save_profile(a["value"])
        if op == "add_message":
            return c.local_db.add_message(a["chat"], a["message"], count_unread=a["count_unread"])
        if op == "drop_e2ee":
            c.e2ee = None
            return None
        if op == "remember_note_actor":
            return c._remember_note_actor(a["chat"], a["post"], a["actor"])
        if op == "send_message":
            kw = {k: a[k] for k in ("content_type", "metadata", "reply_to", "require_encrypted", "seq",
                                    "forward_from") if k in a}
            return c.send_message(a["to"], a.get("text"), **kw)
        if op in ("get_all_chat_mids", "get_user_friend_ids"):
            return getattr(c, op)(full_sync=a.get("full_sync", False))
        if op in ("get_all_contact_ids", "get_message_boxes", "get_e2ee_public_keys", "get_server_time",
                  "next_local_message_id", "send_mute_metadata", "file_extension_whitelist",
                  "e2ee_send_enabled", "get_owned_product_summaries"):
            return getattr(c, op)()
        if op == "get_recent_messages":
            return c.get_recent_messages(a["chat"])
        if op == "get_message_read_range":
            return c.get_message_read_range(a["chats"])
        if op == "get_contacts":
            return c.get_contacts(a["mids"], **({"sync_reason": a["sync_reason"]} if "sync_reason" in a else {}))
        if op == "get_chats":
            return c.get_chats(a["chats"])
        if op == "send_chat_checked":
            return c.send_chat_checked(a["chat"], a["id"])
        if op == "unsend_message":
            return c.unsend_message(a["id"])
        if op == "media_message_flow":
            return c.media_message_flow(a["chat"], a["content_type"])
        if op == "v2_media_refusal":
            return c.v2_media_refusal(a["chat"], a["content_type"])
        if op == "square_thread":
            return c.square_thread(a["thread"])
        if op == "square_my_member_mid":
            return c.square_my_member_mid(a["chat"])
        if op == "react":
            return c.react(a["id"], a["reaction"])
        if op == "react_message":
            return b.react(a["chat"], a["id"], a["reaction"])
        if op == "forward_message":
            return b.forward_message(a["from"], a["message"], a["to"])
        if op == "get_chat_room_announcements":
            return c.get_chat_room_announcements(a["chat"])
        if op == "get_announcements":
            return b.get_announcements(a["chat"])
        if op == "get_notes":
            return b.get_notes(a["chat"], a["limit"])
        if op == "get_note_comments":
            return b.get_note_comments(a["chat"], a["post"], a["limit"])
        if op == "comment_note":
            return b.comment_note(a["chat"], a["post"], a["text"], a.get("recall"))
        if op in ("group_member_contacts", "contacts"):
            return getattr(b, op)(a["mids"])
        if op == "all_contact_ids":
            return b.all_contact_ids()
        if op == "all_chat_mids":
            return b.all_chat_mids(a.get("include_invited", False))
        if op == "groups":
            return b.groups(a["chats"])
        if op == "read_ranges":
            return b.read_ranges(a["chat"])
        if op == "compose_mentions":
            return list(b.compose_mentions(a["parts"]))
        if op == "mark_read":
            return b.send_chat_checked(a["chat"], a["id"])
        if op == "store_sent":
            return b.store_sent(a["chat"], a["message"])
        if op == "send_sticker":
            return b.send_sticker(a["chat"], a["meta"], a.get("reply_to"))
        if op == "is_e2ee_chat":
            return b.is_e2ee_chat(a["chat"])
        if op == "profile_local":
            return b.profile
        raise AssertionError(op)

    def state(self):
        c = self.client
        local_path = A.TOKENS_FILE.with_name("android_local.json")
        local = (json.loads(local_path.read_text()).get(ME) or {}) if local_path.exists() else {}
        sections = {k: local.get(k) or {} for k in ("contacts", "squareChats", "squareThreads", "channelTokens")}
        sections["readRanges"] = {k: v.get("ranges") for k, v in (local.get("readRanges") or {}).items()}
        negotiation = (local.get("e2ee") or {}).get("negotiation") or {}
        st = json.loads(state_file(A.TOKENS_FILE).read_text()).get(ME, {}) if state_file(A.TOKENS_FILE).exists() else {}
        counters_path = A.TOKENS_FILE.with_name("android_counters.json")
        counters = json.loads(counters_path.read_text()) if counters_path.exists() else {}
        db = c.local_db
        chats = [{k: r.get(k) for k in ("chat_id", "message_count", "read_message_count", "read_up")}
                 for r in sorted(db.chats(), key=lambda r: r["chat_id"])]
        messages = {r["chat_id"]: [m.get("id") for m in db.messages(r["chat_id"], limit=100)] for r in db.chats()}
        reactions = {}
        for ids in messages.values():
            for i in ids:
                rows = db.reactions(i)
                if rows:
                    reactions[i] = [{"member_id": x["member_id"], "reaction_type": x["reaction_type"]} for x in rows]
        return {"local": sections, "negotiation": {k: bool(v) for k, v in negotiation.items()},
                "configMap": st.get("configMap") or {}, "e2eeEnable": bool(st.get("e2eeEnable", False)),
                "mediaFlow": st.get("mediaFlow") or {}, "chatHistoryId": counters.get(f"{ME}:chatHistoryId"),
                "chats": chats, "messages": messages, "reactions": reactions}

    def out(self):
        return {"e2ee": self.e2ee, "steps": self.steps, "exchanges": self.fake.calls, "state": self.state()}


def jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": bytes(v).hex()}
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    return v


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def run(fn):
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        out = fn()
        out["name"] = fn.__name__
        return out


def contact_entry(i, mid):
    profile = [[10, 1, 1700000000000], [11, 2, f"Name{i}"], [11, 3, f"/p/{i}"], [12, 4, [[11, 1, f"status{i}"]]]]
    kind = i % 4
    friend = {0: [[12, 1, [[10, 1, 1], [11, 3, "Nick"], [10, 4, 5], [2, 6, False]]]],
              1: [[12, 2, [[10, 1, 1]]]], 2: [[12, 3, []]], 3: [[12, 1, [[10, 1, 1]]]]}[kind]
    block = {0: [[12, 3, []]], 1: [[12, 3, []]], 2: [[12, 1, [[2, 3, True]]]], 3: [[12, 2, []]]}[kind]
    fields = [[11, 1, mid], [8, 2, 2 if kind == 1 else 1], [12, 3, profile], [12, 4, friend], [12, 5, block]]
    if kind == 2:
        fields.append([12, 6, [[12, 1, []]]])
    return fields


def contacts_reply(mids):
    return ok("getContactsV3", [[15, 1, [12, [contact_entry(i, m) for i, m in enumerate(mids)]]]])


@case
def reads_and_batches():
    r = Run()
    chats = [f"c{i:032x}" for i in range(23)]
    for part in (chats[:10], chats[10:20], chats[20:]):
        r.fake.queue(Resp(reply("getMessageReadRange", [[15, 0, [12, [[[11, 1, m], [13, 2, [11, 15, {}]]]
                                                                     for m in part]]]])))
    r.step("get_message_read_range", chats=chats + chats[:2] + [""])
    users = [f"u{i:032x}" for i in range(250)]
    for i in range(0, 250, 100):
        r.fake.queue(contacts_reply(users[i:i + 100][:4]))
    r.step("get_contacts", mids=users)
    r.fake.queue(contacts_reply([PEER]))
    r.step("get_contacts", mids=[PEER], sync_reason=1)
    for m in chats[:3]:
        r.fake.queue(ok("getChats", [[15, 1, [12, [[[8, 1, 0], [11, 2, m], [10, 3, 1700000000000]]]]]]))
    r.step("get_chats", chats=chats[:3] * 2)
    for op in ("get_all_contact_ids", "get_user_friend_ids", "get_all_chat_mids", "get_message_boxes",
               "get_e2ee_public_keys", "get_server_time"):
        r.step(op)
    r.step("get_recent_messages", chat=PEER)
    r.fake.queue(ok("getUserFriendIds", [[15, 1, [11, [PEER, OTHER]]], [11, 2, "next"]]),
                 ok("getUserFriendIds", [[15, 1, [11, [OTHER, ME]]]]))
    r.step("get_user_friend_ids", full_sync=True)
    r.fake.queue(ok("getAllChatMids", [[15, 1, [11, ["c1"]]], [15, 2, [11, ["cx"]]]]),
                 ok("getAllChatMids", [[15, 1, [11, ["cy"]]], [15, 2, [11, ["c2"]]]]))
    r.step("get_all_chat_mids", full_sync=True)
    return r.out()


@case
def send_routing_and_seq():
    r = Run()
    r.step("send_message", to=PEER, text="hi")
    mention = '{"MENTIONEES":[{"S":"4","E":"6","M":"%s"}]}' % PEER
    r.step("send_message", to=PEER, text="hey @A ", metadata={"MENTION": mention})
    r.step("send_message", to=PEER, text="re", reply_to="77")
    r.step("send_message", to=PEER, content_type=15)
    r.step("send_message", to=PEER, content_type=7, metadata={"STKPKGID": "1", "STKVER": "1", "STKID": "2"})
    r.step("send_message", to=PEER, content_type=1, metadata={"OID": "x", "EMPTY": ""})
    r.step("send_chat_checked", chat=PEER, id="5000")
    r.step("unsend_message", id="5000")
    r.step("restart")
    r.step("send_message", to=PEER, text="again")
    r.step("send_chat_checked", chat=PEER, id="5000")
    r.step("next_local_message_id")
    r.step("send_message", to=PEER, content_type=1, metadata={"OID": "y"}, seq=3)
    return r.out()


@case
def text_metadata_rules():
    r = Run()
    r.step("send_message", to=PEER, text="hi \U00100080")
    r.step("send_message", to=PEER, text="re \U00100080", reply_to="77")
    r.step("send_message", to=PEER, text="v4 \U00100100\U00100101abc\U0010FFFF")
    r.step("send_message", to=PEER, text="nl \U00100100\U00100101a\nb\U0010FFFF")
    r.step("send_message", to=PEER, text="re", reply_to="77", metadata={"EMTVER": "3"})
    r.step("send_mute_metadata")
    r.step("config", revision=1, map={"function.lab.silent_message": "Y"})
    r.step("send_mute_metadata")
    r.step("config", revision=3, map={"function.premium.common.service": "Y",
                                      "function.premium.common.mute_message": "Y"})
    r.step("send_mute_metadata")
    r.step("send_message", to=PEER, content_type=1, metadata={"NOTIFICATION_DISABLED": "null", "OID": "z", "E": ""})
    r.step("send_message", to=PEER, text="@A hi", metadata={
        "STICON_OWNERSHIP": "[]", "X": "1", "MENTION": '{"MENTIONEES": [{"M": "u1", "S": "0", "E": "2"}]}',
        "REPLACE": "{}"})
    r.step("send_message", to=PEER, text="hi")
    r.step("send_message", to=PEER, text="x", metadata={"MENTION": "not json"})
    r.step("file_extension_whitelist")
    r.step("config", revision=4, map={"function.file.extension.whitelist": "pdf,docx"})
    r.step("file_extension_whitelist")
    return r.out()


def e2ee_on(r):
    r.step("e2ee_enable", value=True)
    r.step("config", revision=1, map={"function.e2ee": "Y"})


@case
def e2ee_switch():
    r = Run(e2ee=True)
    r.step("send_message", to=PEER, text="hi")
    r.step("is_e2ee_chat", chat=PEER)
    r.step("e2ee_enable", value=True)
    r.step("send_message", to=PEER, text="hi")
    r.step("e2ee_enable", value=False)
    r.step("config", revision=1, map={"function.e2ee": "Y"})
    r.step("send_message", to=PEER, text="hi")
    r.step("e2ee_enable", value=True)
    r.step("e2ee_send_enabled")
    r.fake.queue(negotiation(PEER))
    r.step("send_message", to=PEER, text="hi")
    r.step("is_e2ee_chat", chat=PEER)
    r.step("is_e2ee_chat", chat=SQ_CHAT)
    r.step("v2_media_refusal", chat=PEER, content_type=1)
    r.step("v2_media_refusal", chat=PEER, content_type=7)
    r.step("drop_e2ee")
    r.step("send_message", to=PEER, text="hi")
    r.step("v2_media_refusal", chat=PEER, content_type=1)
    return r.out()


@case
def e2ee_plain_82_turns_switches_on():
    r = Run(e2ee=True)
    r.fake.queue(compact_err(82), negotiation(PEER))
    r.step("send_message", to=PEER, text="hi")
    r.fake.queue(compact_err(89))
    r.step("send_message", to=PEER, text="x")
    e2ee_on(r)
    r.step("media_flow_save", chat=PEER, flows={"image": 2, "video": 1, "audio": 1, "file": 1}, expires=10 ** 15)
    r.fake.queue(compact_err(98))
    r.step("send_message", to=PEER, text="x")
    r.step("send_message", to=PEER, text="y")
    return r.out()


@case
def e2ee_renegotiate_then_plain():
    r = Run(e2ee=True)
    e2ee_on(r)
    r.fake.queue(negotiation(PEER), compact_err(82), negotiation(PEER), compact_err(87))
    r.step("send_message", to=PEER, text="secret")
    r.step("e2ee_send_enabled")
    return r.out()


@case
def e2ee_three_failures():
    r = Run(e2ee=True)
    e2ee_on(r)
    r.fake.queue(negotiation(PEER), compact_err(82), negotiation(PEER), compact_err(84), negotiation(PEER),
                 compact_err(86))
    r.step("send_message", to=PEER, text="x")
    return r.out()


@case
def e2ee_unhandled_codes():
    r = Run(e2ee=True)
    e2ee_on(r)
    r.fake.queue(negotiation(PEER), compact_err(83))
    r.step("send_message", to=PEER, text="x")
    r.step("e2ee_send_enabled")
    r.step("send_message", to=PEER, text="after 83")
    for code in (85, 91, 97):
        r.fake.queue(compact_err(code))
        r.step("send_message", to=OTHER, text="x")
    return r.out()


@case
def e2ee_82_without_keys():
    r = Run()
    r.fake.queue(compact_err(82))
    r.step("send_message", to=PEER, text="hi")
    return r.out()


def group_negotiation(r):
    r.fake.queue(ok("getLastE2EEGroupSharedKey", group_key_fields()),
                 ok("getE2EEPublicKey", public_key_fields(OTHER)))


def last_keys_reply(me_key=None):
    keys = {ME: public_key_fields(ME), OTHER: public_key_fields(OTHER)}
    if me_key is not None:
        keys[ME] = [[8, 1, 1], [8, 2, me_key], [11, 4, PUB[ME]]]
    return Resp(reply("getLastE2EEPublicKeys", [[13, 0, [11, 12, keys]]]))


@case
def e2ee_group_99_regroup():
    r = Run(e2ee=True)
    e2ee_on(r)
    group_negotiation(r)
    r.fake.queue(compact_err(99), last_keys_reply(), ok("registerE2EEGroupKey", group_key_fields(creator=OTHER, gid=8)))
    r.step("send_message", to=GROUP, text="hi")
    return r.out()


@case
def e2ee_group_99_then_100():
    r = Run(e2ee=True)
    e2ee_on(r)
    group_negotiation(r)
    r.fake.queue(compact_err(99), last_keys_reply(), exc("registerE2EEGroupKey", 100))
    r.step("send_message", to=GROUP, text="hi")
    return r.out()


@case
def e2ee_group_99_own_key_missing():
    r = Run(e2ee=True)
    e2ee_on(r)
    group_negotiation(r)
    r.fake.queue(compact_err(99), last_keys_reply(me_key=12))
    r.step("send_message", to=GROUP, text="hi")
    r.step("e2ee_send_enabled")
    return r.out()


@case
def e2ee_plain_98_and_87():
    r = Run(e2ee=True)
    r.fake.queue(compact_err(98))
    r.step("send_message", to=PEER, text="hi")
    e2ee_on(r)
    r.fake.queue(compact_err(87))
    r.step("send_message", to=PEER, text="hi")
    r.step("e2ee_send_enabled")
    return r.out()


MEDIA_META = {"ENC_KM": "a" * 44, "OID": "O", "SID": "emi", "FILE_SIZE": "10"}


@case
def require_encrypted_media():
    r = Run(e2ee=True)
    r.step("send_message", to=PEER, content_type=1, metadata=MEDIA_META, require_encrypted=True)
    e2ee_on(r)
    r.fake.queue(negotiation(PEER, allowed=(0, 15)))
    r.step("send_message", to=PEER, content_type=1, metadata=MEDIA_META, require_encrypted=True)
    r.step("v2_media_refusal", chat=PEER, content_type=1)
    r.fake.queue(negotiation(OTHER))
    r.step("send_message", to=OTHER, content_type=1, metadata=MEDIA_META, require_encrypted=True)
    for code in (98, 122):
        r.step("media_flow_save", chat=OTHER, flows={"image": 2, "video": 1, "audio": 1, "file": 1},
               expires=10 ** 15)
        r.fake.queue(exc("sendMessage", code))
        r.step("send_message", to=OTHER, content_type=1, metadata=MEDIA_META, require_encrypted=True)
    return r.out()


@case
def media_flow_cache():
    r = Run()
    r.step("media_message_flow", chat=PEER, content_type=1)
    r.step("config", revision=1, map={"function.media.message.flow.v2.image": "Y"})
    r.step("media_message_flow", chat=SQ_CHAT, content_type=1)
    r.fake.queue(ok("determineMediaMessageFlow", [[13, 1, [8, 8, {1: 2, 2: 1, 14: 9}]], [10, 2, 60000]]))
    r.step("media_message_flow", chat=PEER, content_type=1)
    r.step("media_message_flow", chat=PEER, content_type=1)
    r.step("media_flow_save", chat=PEER, flows={"image": 2, "video": 1, "audio": 1, "file": 1}, expires=1)
    r.fake.queue(ok("determineMediaMessageFlow", [[13, 1, [8, 8, {1: 1}]], [10, 2, 0]]))
    r.step("media_message_flow", chat=PEER, content_type=1)
    r.fake.queue(exc("determineMediaMessageFlow", 5))
    r.step("media_message_flow", chat=PEER, content_type=1)
    return r.out()


def square_chat_reply(member, flags=True):
    chat = [[11, 1, "mCHAT"]] + ([[12, 10, [[2, 1, True]]], [8, 11, 1]] if flags else [])
    fields = [[12, 1, chat]]
    if member is not None:
        fields.append([12, 2, member])
    return ok("getSquareChat", fields + [[12, 3, []]])


def square_sent(name):
    return ok(name, [[12, 1, [[12, 1, [[11, 4, "SQMSG1"], [10, 5, 1700000000009]]]]]])


THREAD = [[12, 1, [[11, 1, SQ_THREAD], [11, 2, SQ_CHAT], [11, 3, "sSQ"], [11, 4, "555"], [8, 5, 1], [10, 6, 0],
                   [10, 7, 0], [10, 8, 7]]],
          [12, 2, [[11, 1, SQ_MEMBER], [11, 2, SQ_THREAD], [11, 3, SQ_CHAT], [10, 4, 4], [8, 5, 1]]]]


@case
def square_send():
    r = Run()
    r.fake.queue(square_chat_reply([[11, 1, SQ_MEMBER], [11, 2, "mCHAT"], [8, 4, 1]]), square_sent("sendMessage"))
    r.step("send_message", to=SQ_CHAT, text="hi")
    r.fake.queue(square_sent("sendMessage"))
    r.step("send_message", to=SQ_CHAT, text="again")
    r.step("restart")
    r.step("square_my_member_mid", chat=SQ_CHAT)
    r.step("is_e2ee_chat", chat=SQ_CHAT)
    r.fake.queue(square_sent("sendMessage"))
    r.step("send_message", to=SQ_CHAT, text="re", reply_to="77")
    r.fake.queue(ok("getSquareThread", THREAD), square_sent("sendSquareThreadMessage"))
    r.step("send_message", to=SQ_THREAD, text="in thread")
    r.step("square_thread", thread=SQ_THREAD)
    r.fake.queue(square_sent("sendSquareThreadMessage"))
    r.step("send_message", to=SQ_THREAD, text="again", reply_to="88")
    return r.out()


@case
def square_flags_missing():
    r = Run()
    for _ in range(2):
        r.fake.queue(square_chat_reply([[11, 1, SQ_MEMBER], [8, 4, 1]], flags=False), square_sent("sendMessage"))
        r.step("send_message", to=SQ_CHAT, text="a")
    return r.out()


@case
def square_refusals():
    r = Run()
    r.fake.queue(square_chat_reply(None))
    r.step("send_message", to=SQ_CHAT, text="hi")
    r.fake.queue(square_chat_reply([[11, 1, SQ_MEMBER], [8, 4, 2]]))
    r.step("send_message", to=SQ_CHAT, text="hi")
    r.fake.queue(Resp(reply("getSquareThread", [[12, 1, [[8, 1, 404]]]])))
    r.step("send_message", to=SQ_THREAD, text="hi")
    r.fake.queue(ok("getSquareThread", [[12, 1, [[11, 1, SQ_THREAD], [11, 2, SQ_CHAT], [8, 5, 2], [10, 8, 3]]]]))
    r.step("send_message", to=SQ_THREAD, text="hi")
    r.fake.queue(Resp(reply("getSquareThread", [[12, 1, [[8, 1, 500], [11, 2, "boom"]]]])))
    r.step("square_thread", thread=SQ_THREAD)
    return r.out()


@case
def reactions():
    r = Run()
    r.step("add_message", chat=PEER, message={"id": "555123", "from": PEER, "to": ME, "contentType": 0,
                                              "text": "hello", "createdTime": 1700000000000,
                                              "contentMetadata": {}}, count_unread=False)
    for name in ("nice", "love", "fun", "amazing", "sad", "omg"):
        r.step("react_message", chat=PEER, id="555123", reaction=name)
    r.step("react_message", chat=PEER, id="555123", reaction="")
    r.step("react_message", chat=SQ_CHAT, id="555123", reaction="nice")
    for bad in ("0", "-1", "not_a_number"):
        r.step("react", id=bad, reaction="nice")
    r.step("react", id="555123", reaction="thumbsup")
    r.fake.queue(exc("react", 64, "not found"))
    r.step("react_message", chat=PEER, id="555123", reaction="love")
    r.fake.queue(exc("react", 5, "gone"))
    r.step("react_message", chat=PEER, id="555123", reaction="love")
    r.step("react_message", chat=PEER, id="555123", reaction="nice")
    return r.out()


@case
def forward_plain():
    r = Run()
    src = {"id": "1001", "from": PEER, "to": ME, "contentType": 0, "text": "@Alice hello world",
           "createdTime": 1700000000000, "contentMetadata": {"MENTION": '{"MENTIONEES":[{"S":"0","E":"6","M":"u1"}]}'}}
    r.step("forward_message", **{"from": PEER, "message": src, "to": OTHER})
    for msg, to in (({**src, "contentType": 7}, OTHER), (src, SQ_CHAT), (src, SQ_THREAD),
                    ({**src, "id": "l12"}, OTHER), ({**src, "id": "0"}, OTHER), ({**src, "text": None}, OTHER),
                    ({**src, "contentType": 15}, OTHER)):
        r.step("forward_message", **{"from": PEER, "message": msg, "to": to})
    return r.out()


@case
def forward_e2ee():
    r = Run(e2ee=True)
    e2ee_on(r)
    r.fake.queue(negotiation(OTHER))
    src = {"id": "1002", "from": PEER, "to": ME, "contentType": 0, "text": "secret note",
           "createdTime": 1700000000000, "contentMetadata": {}}
    r.step("forward_message", **{"from": PEER, "message": src, "to": OTHER})
    return r.out()


@case
def stickers():
    r = Run()
    meta = {"STKPKGID": "1", "STKVER": "1", "STKID": "2"}
    r.step("send_sticker", chat=PEER, meta=meta)
    r.step("send_sticker", chat=SQ_CHAT, meta=meta)
    r.fake.queue(exc("sendMessage", 32))
    r.step("send_sticker", chat=PEER, meta=meta, reply_to="77")
    r.fake.queue(ok("getOwnedProductSummaries", [
        [15, 1, [12, [[[11, 1, "p1"], [11, 11, "Pack"], [10, 21, 3], [2, 32, True],
                       [12, 93, [[12, 1, [[11, 3, "h1"], [8, 5, 2], [8, 9, 1]]]]], [10, 94, 0], [8, 97, 1]],
                      [[11, 1, ""]], [[11, 1, "p2"]]] + [[[11, 1, f"q{i}"]] for i in range(97)]]],
        [8, 2, 0], [8, 3, 150]]),
        ok("getOwnedProductSummaries", [[15, 1, [12, [[[11, 1, "p3"], [11, 11, "Last"]]]]], [8, 2, 100],
                                        [8, 3, 150]]))
    r.step("get_owned_product_summaries")
    r.step("profile", value={"mid": ME, "displayName": "Me", "regionCode": "JP"})
    r.fake.queue(ok("getOwnedProductSummaries", []))
    r.step("get_owned_product_summaries")
    return r.out()


ANNOUNCEMENTS = [
    [[10, 1, 10], [8, 2, 0], [12, 3, [[8, 1, 5], [11, 2, "Older pin"], [11, 3, "line://nv/chatMsg"]]],
     [11, 4, PEER], [10, 5, 1700000001000], [8, 6, 0]],
    [[10, 1, 30], [8, 2, 1], [12, 3, [[8, 1, 5], [11, 2, "Newest note pin"], [11, 4, "thumb"]]], [11, 4, ME],
     [10, 5, 1700000003000], [8, 6, 1]],
    [[10, 1, 20], [8, 2, 2], [12, 3, [[8, 1, 5], [11, 2, "Middle pin"]]], [11, 4, PEER], [10, 5, 1700000002000],
     [8, 6, 2]],
    [[10, 1, 5], [8, 2, 7], [12, 3, [[11, 2, "4th"]]], [11, 4, PEER], [10, 5, 1700000000500], [8, 6, 9]],
    [[10, 1, 4], [12, 3, []]],
    [[10, 1, 1], [8, 2, 0], [12, 3, [[11, 2, "6th dropped"]]]],
]


@case
def announcements():
    r = Run()
    r.fake.queue(Resp(reply("getChatRoomAnnouncements", [[15, 0, [12, ANNOUNCEMENTS]]])))
    r.step("get_announcements", chat=GROUP)
    for code in (0, 5, 9, 10, 1):
        r.fake.queue(exc("getChatRoomAnnouncements", code, "err"))
        r.step("get_chat_room_announcements", chat=GROUP)
    for chat in (PEER, SQ_CHAT, SQ_THREAD):
        r.step("get_announcements", chat=chat)
    return r.out()


FUTURE = NOW * 1000 + 3_600_000


def channel_token(expiration=FUTURE, token="chan-tok-xyz"):
    return ok("issueChannelToken", [[11, 1, "t1"], [11, 2, "obs1"], [10, 3, expiration], [11, 4, "ref1"],
                                    [11, 5, token]])


NOTE_FEEDS = {"code": 0, "message": "success", "result": {"feeds": [
    {"post": {"userInfo": {"writerMid": PEER, "nickname": "PeerNick"},
              "postInfo": {"homeId": GROUP, "postId": "111", "createdTime": 1700000010000,
                           "updatedTime": 1700000020000, "likeCount": 3, "commentCount": 2},
              "contents": {"text": "First note body", "media": [{"objectId": "m1"}]}}},
    {"post": {"userInfo": {"mid": ME}, "postInfo": {"homeId": GROUP, "postId": 110, "createdTime": 1700000005000},
              "contents": {"text": "Second note"}}},
    {"post": "bad"}, {"nothing": 1}], "nextScrollId": "scroll-2"}}


@case
def notes():
    r = Run()
    r.step("profile", value={"mid": ME, "displayName": "MeUser", "regionCode": "TW"})
    r.fake.queue(channel_token(), ok("getChannelInfo", [[11, 1, A.NOTE_CHANNEL_ID]]), json_resp(NOTE_FEEDS))
    r.step("get_notes", chat=GROUP, limit=5)
    r.fake.queue(json_resp(NOTE_FEEDS, gz=True))
    r.step("get_notes", chat=GROUP, limit=80)
    r.fake.queue(json_resp({"code": 500, "message": "server error"}))
    r.step("get_notes", chat=GROUP, limit=5)
    r.fake.queue(json_resp({}, status=403))
    r.step("get_notes", chat=GROUP, limit=0)
    for chat in (PEER, SQ_CHAT, SQ_THREAD):
        r.step("get_notes", chat=chat, limit=5)
    return r.out()


@case
def notes_token_refresh():
    r = Run()
    r.step("local_put", section="channelTokens", key=A.NOTE_CHANNEL_ID,
           value={"token": "t0", "obs_token": "", "expiration": NOW * 1000 - 1, "refresh_token": "",
                  "channel_access_token": "old"})
    r.fake.queue(channel_token(token=""), json_resp({"code": 0, "result": {"feeds": []}}))
    r.step("get_notes", chat=GROUP, limit=3)
    r.fake.queue(exc("issueChannelToken", 1, "auth"))
    r.step("get_notes", chat=GROUP, limit=3)
    r.step("local_put", section="channelTokens", key=A.NOTE_CHANNEL_ID, value=None)
    r.fake.queue(channel_token(), exc("getChannelInfo", 5, "nope"), json_resp({"code": 0, "result": []}))
    r.step("get_notes", chat=GROUP, limit=3)
    return r.out()


COMMENTS = {"code": 0, "message": "success", "result": {"commentCount": 2, "existNext": False, "commentList": [
    {"commentId": "c1", "postId": "222", "userInfo": {"actorId": PEER, "nickname": "PeerNick"},
     "createdTime": 1700000100000, "commentText": "@MeUser please check", "likeCount": 1,
     "recallInfos": [{"start": 0, "end": 7, "user": {"actorId": ME}, "displayText": "MeUser"}, "bad",
                     {"mid": OTHER}]},
    {"commentId": "c2", "postId": "222", "userInfo": {"mid": ME}, "createdTime": 1700000200000,
     "commentText": "Got it!", "likeCount": 0}, "skip"]}}


@case
def note_comments():
    r = Run()
    r.step("profile", value={"mid": ME, "displayName": "MeUser"})
    r.fake.queue(channel_token(), ok("getChannelInfo", []),
                 json_resp({"code": 0, "result": {"feed": {"post": {"userInfo": {"writerMid": PEER},
                                                                    "postInfo": {"postId": "222"}}}}}),
                 json_resp(COMMENTS), json_resp(COMMENTS))
    r.step("get_note_comments", chat=GROUP, post="222", limit=1)
    r.step("get_note_comments", chat=GROUP, post="222", limit=500)
    r.fake.queue(json_resp({"code": 0, "result": {"feed": {"post": {"userInfo": {}}}}}))
    r.step("get_note_comments", chat=GROUP, post="333", limit=5)
    r.step("get_note_comments", chat=PEER, post="222", limit=5)
    return r.out()


@case
def note_comment_create():
    r = Run()
    r.step("profile", value={"mid": ME, "displayName": "MeUser"})
    r.step("remember_note_actor", chat=GROUP, post="111", actor=PEER)
    r.fake.queue(channel_token(), ok("getChannelInfo", []),
                 json_resp({"code": 0, "result": {"commentId": "c10", "postId": "111", "commentText": "Thanks!",
                                                  "createdTime": 1700000300000}}))
    r.step("comment_note", chat=GROUP, post="111", text="Thanks!")
    r.fake.queue(json_resp({"code": 0, "result": {"commentId": "c11", "postId": "111",
                                                  "commentText": "😀 @PeerUser and @Peer2User ok"}}))
    r.step("comment_note", chat=GROUP, post="111", text="😀 @PeerUser and @Peer2User ok",
           recall=[{"start": 3, "end": 12, "mid": PEER}, {"start": 17, "end": 27, "mid": OTHER}])
    r.fake.queue(json_resp({"code": 0, "result": {"commentId": "c12"}}))
    r.step("comment_note", chat=GROUP, post="111", text="sticon \U00100001 ok")
    r.fake.queue(json_resp({"code": 0, "result": {}}))
    r.step("comment_note", chat=GROUP, post="111", text="seq \U00100100\U00100101x\U0010FFFF")
    r.fake.queue(json_resp({"code": 403, "message": "forbidden"}))
    r.step("comment_note", chat=GROUP, post="111", text="fail test")
    r.step("comment_note", chat=SQ_CHAT, post="111", text="hi")
    return r.out()


@case
def local_reads():
    r = Run()
    r.step("profile_local")
    r.step("contacts", mids=[PEER])
    r.step("groups", chats=[GROUP])
    r.step("read_ranges", chat=GROUP)
    r.step("all_contact_ids")
    r.step("all_chat_mids")
    r.step("compose_mentions", parts=["hi ", {"mid": PEER, "name": "Ignored"}])
    r.step("profile", value={"mid": ME, "displayName": "Me"})
    r.step("local_put", section="contacts", key=PEER, value={"mid": PEER, "displayName": "Peer",
                                                             "contactStatus": "FRIEND"})
    r.step("restart")
    r.step("profile_local")
    r.step("contacts", mids=[PEER, OTHER, PEER])
    r.step("compose_mentions", parts=["hey ", {"mid": PEER, "name": "X"}, {"mid": ME}, {"all": True}])
    r.step("local_put", section="contacts", key=OTHER, value={"mid": OTHER, "displayNameOverridden": "Nick"})
    r.step("compose_mentions", parts=[{"mid": OTHER}, "x"])
    r.fake.queue(Resp(reply("getMessageReadRange", [[15, 0, [12, [[[11, 1, PEER], [13, 2, [11, 15, {}]]]]]]])))
    r.step("read_ranges", chat=PEER)
    r.step("read_ranges", chat=PEER)
    r.fake.queue(contacts_reply(["u" + "e" * 32, "u" + "f" * 32]))
    r.step("group_member_contacts", mids=[PEER, "u" + "e" * 32, "u" + "f" * 32, ""])
    r.step("local_put", section="fullSyncDone", key="contact", value=True)
    r.step("local_put", section="fullSyncDone", key="group", value=True)
    r.step("local_put", section="groups", key=GROUP, value={"chatMid": GROUP, "chatName": "G"})
    r.step("local_put", section="groups", key="c" + "e" * 32, value={"chatMid": "c" + "e" * 32,
                                                                     "_membership": "INVITED"})
    r.step("all_contact_ids")
    r.step("all_chat_mids")
    r.step("all_chat_mids", include_invited=True)
    r.step("groups", chats=[GROUP, "c" + "9" * 32])
    r.step("read_ranges", chat="c" + "9" * 32)
    return r.out()


@case
def read_marks_and_store():
    r = Run()
    r.step("add_message", chat=PEER, message={"id": "900", "from": PEER, "to": ME, "toType": 0,
                                              "createdTime": 1700000000000, "contentType": 0, "text": "hello"},
           count_unread=True)
    r.step("mark_read", chat=PEER, id="900")
    sent = r.step("send_message", to=PEER, text="reply")
    r.step("store_sent", chat=PEER, message=sent["result"])
    r.step("store_sent", chat=PEER, message={"to": PEER})
    return r.out()


write("talk.json", {"now": NOW, "mid": ME, "android_id": ANDROID_ID,
                    "keys": {"keyId": KEY_IDS[ME], "private": PRIV[ME].hex(), "public": PUB[ME].hex()},
                    "cases": [run(f) for f in CASES]})
