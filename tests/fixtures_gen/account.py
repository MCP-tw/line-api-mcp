import json
import os
import tempfile
import time
from pathlib import Path

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]
os.environ["TZ"] = "UTC"
time.tzset()

from _out import write

import httpx

_RealClient = httpx.Client

from src.account.account import Account, _safe
from src.android import client as AC
from src.android import config as A
from src.android import sticker_cdn as CDN
from src.android.backend import AndroidBackend
from src.android.settings import device_file
from src.common import stickers as ST
from src.common.pacing import Pacer
from src.common.thrift import types
from src.common.thrift.protocol import TCompactProtocol, _write_struct_fields
from src.native.transport import NativeTransport

NOW = 1_800_000_000
ME, PEER, BOT, OTHER = "u" + "a" * 32, "u" + "b" * 32, "u" + "e" * 32, "u" + "c" * 32
GROUP, GROUP2 = "c" + "d" * 32, "c" + "9" * 32
SQ_CHAT = "m" + "5" * 32
ANDROID_ID = "0123456789abcdef"
FUTURE = NOW * 1000 + 3_600_000

time.time = lambda: float(NOW)
AC.hash = lambda value: 0x1234567


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


class Resp:
    def __init__(self, content, status=200, headers=None):
        self.content, self.status_code, self.text = content, status, ""
        self.headers = headers or {}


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


def compact_ok():
    return Resp(b"\x01" + zz(0, 32) + zz(6000) + zz(NOW * 1000 - 7))


def compact_err(code):
    return Resp(b"\x00" + zz(code, 32))


def json_resp(data, status=200):
    return Resp(json.dumps(data).encode(), status=status)


def read_range_reply(chat, ranges):
    w = TCompactProtocol.Writer()
    w.write_message_begin("getMessageReadRange", types.REPLY, 0)
    w.write_field_begin(types.LIST, 0)
    w.write_list_begin(types.STRUCT, 1)
    w.write_struct_begin()
    _write_struct_fields(w, [[11, 1, chat]])
    w.write_field_begin(types.MAP, 2)
    w.write_map_begin(types.BINARY, types.LIST, len(ranges))
    for mid, entries in ranges.items():
        w.write_string(mid)
        w.write_list_begin(types.STRUCT, len(entries))
        for start, end in entries:
            w.write_struct_begin()
            _write_struct_fields(w, [[10, 1, start], [10, 2, end]])
            w.write_field_stop()
            w.write_struct_end()
    w.write_field_stop()
    w.write_struct_end()
    w.write_field_stop()
    return Resp(w.getvalue())


def default_answer(name, path):
    if name == "getMessageReadRange":
        return Resp(reply(name, [[15, 0, [12, []]]]))
    if name == "sendMessage" and path == "/S4":
        return ok("sendMessage", [[11, 4, "5000"], [10, 5, NOW * 1000 - 5]])
    if name in ("sendChatChecked", "unsendMessage", "react", "cancelReaction"):
        return Resp(reply(name, []))
    return None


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
        rec["reply"] = {"status": ans.status_code, "body": ans.content.hex(),
                        "headers": [[k, v] for k, v in ans.headers.items()]}
        return ans

    def post(self, url, content=None, headers=None, timeout=None):
        path = url.split("legy.line-apps.com", 1)[1]
        compact = path in ("/CA5", "/ECA5")
        name = "sendMessage" if compact else TCompactProtocol.Reader(content).read_message_begin()[0]
        rec = {"kind": "post", "path": path, "method": name,
               "headers": [[k, v] for k, v in (headers or {}).items()], "body": content.hex()}
        self.calls.append(rec)
        return self._answer(rec, lambda: compact_ok() if compact else default_answer(name, path))

    def get(self, url, headers, timeout=None):
        rec = {"kind": "get", "url": url, "method": "", "headers": [list(h) for h in headers], "body": ""}
        self.calls.append(rec)
        return self._answer(rec, lambda: None)

    def post_exact(self, url, body, headers, timeout=None):
        rec = {"kind": "post_exact", "url": url, "method": "", "headers": [list(h) for h in headers],
               "body": body.hex()}
        self.calls.append(rec)
        return self._answer(rec, lambda: None)


FAKE = None


class CdnClient:
    def __init__(self, http2=False, timeout=None, headers=None):
        self.headers = _RealClient(headers=headers).headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url):
        wire = [[k.lower(), v] for k, v in self.headers.items() if k.lower() != "connection"]
        rec = {"kind": "cdn", "url": url, "method": "", "headers": wire, "body": ""}
        FAKE.calls.append(rec)
        ans = FAKE.script.pop(0)
        rec["reply"] = {"status": ans.status_code, "body": ans.content.hex(), "headers": []}
        return type("R", (), {"status_code": ans.status_code, "content": ans.content})()


httpx.Client = CdnClient
CDN._http_get = lambda url, headers: CdnClient(headers=headers).__enter__().get(url)


def jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": bytes(v).hex()}
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    return v


class Run:
    def __init__(self, tmp):
        global FAKE
        self.tmp = tmp
        self.fake = FAKE = Fake()
        self.steps = []
        self.restart()

    def restart(self):
        AC._REQ_SEQ.clear()
        AC._STARTED.clear()
        self.client = AC.AndroidClient("TOKEN", ME, transport=NativeTransport(client=self.fake,
                                                                                device=A.ANDROID_TABLET), e2ee=False)
        self.account = Account(AndroidBackend(self.client), Pacer(enabled=False))

    def step(self, op, **args):
        entry = {"op": op, "args": args, "from": len(self.fake.calls)}
        try:
            entry["result"] = jsonable(self.run(op, args))
        except Exception as e:  # noqa: BLE001
            entry["error"] = {"kind": type(e).__name__, "message": str(e)}
        self.steps.append(entry)
        return entry

    def run(self, op, a):
        c, acct = self.client, self.account
        if op == "restart":
            return self.restart()
        if op == "local_put":
            return c.local.put(a["section"], a["key"], a["value"])
        if op == "read_ranges_put":
            return c.local.save_read_ranges(a["chat"], a["ranges"])
        if op == "profile":
            return c.local.save_profile(a["value"])
        if op == "add_message":
            return c.local_db.add_message(a["chat"], a["message"], count_unread=a.get("count_unread", True))
        if op == "unsend_local":
            return c.local_db.unsend_message(a["id"], "UNSENT")
        if op == "put_reaction":
            return c.local_db.put_reaction(int(a["id"]), a["member"], a["chat"], a["type"], None, a["time"])
        if op == "describe":
            return ST.STORE.describe(a["package"], a["sticker"], a["text"])
        if op == "save_image":
            return ST.STORE.save_image(a["package"], a["sticker"], bytes.fromhex(a["data"]), ".png") and None
        if op == "safe":
            return [_safe(n) for n in a["names"]]
        method = getattr(acct, op)
        return method(**a)

    def out(self):
        return {"steps": self.steps, "exchanges": self.fake.calls}


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def run(fn):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        A.TOKENS_FILE = tmp / "android_tokens.json"
        A.CERT_FILE = tmp / "android_sqr_cert"
        A.E2EE_KEYS_FILE = tmp / "android_e2ee_keys.json"
        A.DB_KEYS_FILE = tmp / "android_db_keys.json"
        device_file(A.TOKENS_FILE).write_text(json.dumps({"android_id": ANDROID_ID}))
        ST.STORE = ST.StickerStore(tmp / "stickers.db")
        ST.image_dir = lambda: tmp / "stickers"
        out = fn(Run(tmp))
        out["name"] = fn.__name__
        return out


def msg(i, frm, text, chat=PEER, t=None, **extra):
    to = ME if chat == frm else chat
    return {"id": str(i), "from": frm, "to": to, "toType": 2 if chat[0] == "c" else 0, "text": text,
            "contentType": 0, "createdTime": t or 1700000000000 + i, **extra}


def contact(mid, name, **extra):
    return {"mid": mid, "displayName": name, "contactStatus": "FRIEND", **extra}


def setup_lists(r):
    r.step("profile", value={"mid": ME, "displayName": "我", "regionCode": "TW", "statusMessage": "hi"})
    r.step("local_put", section="fullSyncDone", key="contact", value=True)
    r.step("local_put", section="fullSyncDone", key="group", value=True)
    r.step("local_put", section="contacts", key=PEER, value=contact(PEER, "維尼", displayNameOverridden="小熊"))
    r.step("local_put", section="contacts", key=BOT, value=contact(BOT, "Bank", type=8))
    r.step("local_put", section="contacts", key=OTHER, value={"mid": OTHER, "displayName": "Other",
                                                              "contactStatus": "RECOMMEND"})
    r.step("local_put", section="groups", key=GROUP, value={
        "chatMid": GROUP, "chatName": "遠銀保代",
        "extra": {"groupExtra": {"memberMids": {ME: 1, PEER: 1, BOT: 1}, "inviteeMids": {OTHER: 1}}}})
    r.step("local_put", section="groups", key=GROUP2, value={"chatMid": GROUP2, "chatName": "Invited",
                                                             "_membership": "INVITED"})
    r.step("restart")


@case
def lists(r):
    r.step("whoami")
    r.step("search_contacts", query="")
    r.step("search_groups", query="")
    r.step("get_group_members", chat_id=GROUP)
    setup_lists(r)
    r.step("whoami")
    r.step("search_contacts", query="維")
    r.step("search_contacts", query="", limit=1)
    r.step("search_contacts", query="小熊")
    r.step("search_groups", query="遠銀")
    r.step("search_groups", query="", include_invited=True, refresh=True)
    r.step("search_groups", query="nothing")
    r.fake.queue(ok("getContactsV3", [[15, 1, [12, []]]]))
    r.step("get_group_members", chat_id=GROUP, include_invitees=True)
    r.step("get_group_members", chat_id=GROUP)
    r.step("get_group_members", chat_id=PEER)
    r.step("get_group_members", chat_id=SQ_CHAT)
    r.step("get_group_members", chat_id="c" + "1" * 32)
    return r.out()


def setup_chats(r):
    setup_lists(r)
    for m in (msg(99, PEER, "old"), msg(101, PEER, "hello"), msg(102, ME, "mine"), msg(103, PEER, "最新"),
              msg(104, ME, "剛剛", t=NOW * 1000 - 60_000)):
        r.step("add_message", chat=PEER, message=m, count_unread=m["from"] != ME)
    r.step("add_message", chat=BOT, message=msg(150, BOT, "廣告", chat=BOT))
    r.step("add_message", chat=GROUP, message=msg(200, ME, "群組公告", chat=GROUP))
    mention = json.dumps({"MENTIONEES": [{"S": "0", "E": "3", "M": ME}, {"S": "4", "E": "8", "A": "1"}]})
    r.step("add_message", chat=GROUP, message=msg(201, PEER, "@我 @All 收到", chat=GROUP,
                                                  contentMetadata={"MENTION": mention}))


@case
def chats(r):
    setup_chats(r)
    r.step("list_recent_chats")
    r.step("list_recent_chats", limit=2, exclude_official=True)
    r.step("list_unread")
    r.step("list_unread", exclude_official=False, messages_per_chat=1)
    r.step("get_messages", chat_id=PEER)
    r.step("get_messages", chat_id=PEER)
    r.step("list_unread", refresh=True)
    r.step("get_messages", chat_id=PEER, count=2, before_message_id="102")
    r.step("get_messages", chat_id=PEER, count=2, before_message_id="1")
    r.step("get_messages", chat_id=GROUP, mark_as_read=False)
    r.step("search_messages", chat_id=PEER, query="HELLO", max_pages=2)
    r.step("search_messages", chat_id=PEER, query="  ")
    r.step("search_messages", chat_id=PEER, query="o", limit=1)
    return r.out()


@case
def read_status(r):
    setup_chats(r)
    r.fake.queue(read_range_reply(PEER, {PEER: [(0, 102)]}))
    r.step("get_read_status", chat_id=PEER)
    r.step("get_read_status", chat_id=PEER, message_ids=["104", "102", "999"])
    r.step("get_read_status", chat_id=PEER, mine_only=False, count=2)
    r.step("read_ranges_put", chat=GROUP, ranges={PEER: [{"startMessageId": "0", "endMessageId": "200"}],
                                                  OTHER: [{"startMessageId": 0, "endMessageId": 300}]})
    r.step("get_read_status", chat_id=GROUP)
    r.step("get_messages", chat_id=GROUP, mark_as_read=False)
    r.step("get_read_status", chat_id=GROUP2)
    r.step("get_read_status", chat_id=BOT, message_ids=["1"])
    return r.out()


@case
def send(r):
    setup_chats(r)
    r.step("send_message", chat_id=PEER, text="  ")
    r.step("send_message", chat_id=PEER, text="hi {@" + PEER + "}")
    r.step("send_message", chat_id=SQ_CHAT, text="hi")
    r.step("send_message", chat_id=SQ_CHAT, text="hi {@all}")
    r.step("send_message", chat_id=PEER, text="hello", reply_to_message_id="103")
    r.step("get_messages", chat_id=PEER, mark_as_read=False)
    r.step("send_message", chat_id=GROUP, text="嗨 {@" + PEER + "} 看一下 {@all}", reply_to_message_id="200")
    r.step("unsend_message", chat_id=PEER, message_id="103")
    r.step("unsend_message", chat_id=PEER, message_id="102")
    r.step("unsend_message", chat_id=PEER, message_id="104")
    r.step("unsend_message", chat_id=PEER, message_id="5000")
    r.step("unsend_message", chat_id=PEER, message_id="777")
    r.step("get_messages", chat_id=PEER, mark_as_read=False)
    r.step("react", chat_id=PEER, message_id="103", reaction=" Nice ")
    r.step("react", chat_id=PEER, message_id="103", reaction="")
    r.step("react", chat_id=PEER, message_id="103", reaction="wow")
    r.step("react", chat_id=SQ_CHAT, message_id="103", reaction="nice")
    r.step("react", chat_id=PEER, message_id="888", reaction="nice")
    r.fake.queue(exc("react", 64, "gone"))
    r.step("react", chat_id=PEER, message_id="101", reaction="love")
    r.step("get_messages", chat_id=PEER, mark_as_read=False, refresh=True)
    r.step("forward_message", from_chat_id=PEER, message_id="103", to_chat_id=GROUP)
    r.step("forward_message", from_chat_id=PEER, message_id="103", to_chat_id=SQ_CHAT)
    r.step("forward_message", from_chat_id=PEER, message_id="999", to_chat_id=GROUP)
    r.step("add_message", chat=PEER, message={**msg(105, PEER, None), "contentType": 7,
                                              "contentMetadata": {"STKPKGID": "1", "STKID": "2"}})
    r.step("add_message", chat=PEER, message={**msg(106, PEER, None), "contentType": 6})
    r.step("get_messages", chat_id=PEER, mark_as_read=False, refresh=True)
    r.step("forward_message", from_chat_id=PEER, message_id="105", to_chat_id=GROUP)
    r.step("forward_message", from_chat_id=PEER, message_id="106", to_chat_id=GROUP)
    r.step("send_message", chat_id=PEER, text="short")
    r.fake.queue(compact_err(10))
    r.step("send_message", chat_id=GROUP, text="not a member")
    r.fake.queue(compact_err(1))
    r.step("send_message", chat_id=PEER, text="expired")
    return r.out()


@case
def formats(r):
    setup_lists(r)
    meta = {"STKPKGID": "1070", "STKID": "17839", "STKVER": "100"}
    rows = [
        {**msg(300, PEER, None), "contentType": 7, "contentMetadata": meta},
        {**msg(301, PEER, None), "contentType": 7, "contentMetadata": {**meta, "STKID": "5"}},
        {**msg(302, PEER, None), "contentType": 14, "contentMetadata": {"FILE_NAME": "報告.pdf", "FILE_SIZE": "12"}},
        {**msg(303, PEER, None), "contentType": 15, "location": {"title": "", "address": "台北市"}},
        {**msg(304, PEER, "img"), "contentType": 1, "contentMetadata": {"e2eeVersion": "2"}},
        {**msg(305, PEER, "x"), "_e2eeError": "no key"},
        {**msg(306, PEER, "fwd"), "relatedMessageId": "300", "messageRelationType": 0},
        {**msg(307, PEER, "re"), "relatedMessageId": "300", "messageRelationType": 3},
        {**msg(308, PEER, "gone"), "contentType": 2},
        {**msg(309, PEER, "presence"), "contentType": 99},
        {**msg(310, ME, "bad mention"), "contentMetadata": {"MENTION": "{bad"}},
    ]
    for m in rows:
        r.step("add_message", chat=PEER, message=m, count_unread=False)
    r.step("unsend_local", id="308")
    r.step("put_reaction", id="306", member=PEER, chat=PEER, type="love", time=1700000005000)
    r.step("describe", package="1070", sticker="17839", text="  熊大  鞠躬\n謝謝 ")
    r.step("get_messages", chat_id=PEER, count=50, mark_as_read=False)
    r.step("safe", names=["CON", "con.txt", "NUL", "com1.png", "LPT9", "CONSOLE", "a" * 150, "   ...  ",
                          "報告 (1).pdf", "a/b:c*?"])
    return r.out()


def product(pid, name, ver, rtype, h=""):
    st = [[8, 5, rtype], [8, 9, 100]] + ([[11, 3, h]] if h else [])
    return [[11, 1, pid], [11, 11, name], [8, 21, ver], [2, 32, False], [12, 93, [[12, 1, st]]],
            [10, 94, 0], [8, 97, 1]]


def owned_reply(items):
    return ok("getOwnedProductSummaries", [[15, 1, [12, items]], [8, 2, 0], [8, 3, len(items)]])


OWNED = [product("1070", "Bear", 100, 1), product("2", "Anim", 7, 2, "hh"), product("3", "Text", 1, 7),
         product("4", "", 1002003, 1)]
META = json.dumps({"stickers": [{"id": 30}, {"id": 10}, {"id": 20}], "title": {"en": "Bear", "zh_TW": "熊"},
                   "hasAnimation": True}).encode()
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")


@case
def stickers(r):
    setup_lists(r)
    r.fake.queue(owned_reply(OWNED))
    r.step("list_owned_stickers")
    r.step("list_owned_stickers")
    r.fake.queue(owned_reply(OWNED))
    r.step("list_owned_stickers", refresh=True)
    r.step("describe", package="1070", sticker="10", text="bear waving")
    r.fake.queue(Resp(META))
    r.step("list_package_stickers", package_id="1070")
    r.step("list_package_stickers", package_id="1070")
    r.fake.queue(Resp(json.dumps({"stickers": [{"id": "9"}]}).encode()))
    r.step("list_package_stickers", package_id="4")
    r.fake.queue(Resp(b"", status=404))
    r.step("list_package_stickers", package_id="2")
    r.fake.queue(owned_reply(OWNED))
    r.step("list_package_stickers", package_id="999")
    r.step("send_sticker", chat_id=PEER, package_id="1070", sticker_id="10", reply_to_message_id="55")
    r.fake.queue(Resp(json.dumps({"stickers": [{"id": 30}], "title": {}}).encode()))
    r.step("send_sticker", chat_id=GROUP, package_id="2", sticker_id="30")
    r.step("send_sticker", chat_id=PEER, package_id="3", sticker_id="1")
    r.step("send_sticker", chat_id=PEER, package_id="1070", sticker_id="77")
    r.step("send_sticker", chat_id="M" + "1" * 32, package_id="1070", sticker_id="10")
    r.fake.queue(exc("sendMessage", 32, "USER_NOT_STICKER_OWNER"))
    r.step("send_sticker", chat_id=PEER, package_id="1070", sticker_id="30")
    r.step("describe", package="2", sticker="30", text="cat")
    r.fake.queue(Resp(PNG))
    r.step("get_sticker_image", package_id="2", sticker_id="30")
    r.step("get_sticker_image", package_id="2", sticker_id="30")
    for kw in ({}, {"chat_id": PEER}, {"package_id": "2"},
               {"chat_id": PEER, "message_id": "9", "package_id": "2", "sticker_id": "1"}):
        r.step("get_sticker_image", **kw)
    r.step("get_sticker_image", package_id="3", sticker_id="1")
    r.step("add_message", chat=PEER, message={**msg(501, PEER, None), "contentType": 7,
                                              "contentMetadata": {"STKPKGID": "1070", "STKID": "20", "STKVER": "1002003",
                                                                  "STKOPT": "A"}}, count_unread=False)
    r.step("add_message", chat=PEER, message={**msg(502, PEER, None), "contentType": 7,
                                              "contentMetadata": {"STKPKGID": "1070", "STKID": "21"}}, count_unread=False)
    r.step("unsend_local", id="502")
    r.fake.queue(Resp(b"", status=500), Resp(b"", status=500), Resp(PNG))
    r.step("get_sticker_image", chat_id=PEER, message_id="501")
    r.step("get_sticker_image", chat_id=PEER, message_id="502")
    r.step("get_sticker_image", chat_id=PEER, message_id="101")
    r.step("save_image", package="1070", sticker="22", data="504e47")
    r.step("add_message", chat=PEER, message={**msg(503, PEER, None), "contentType": 7,
                                              "contentMetadata": {"STKPKGID": "1070", "STKID": "22"}}, count_unread=False)
    r.step("get_sticker_image", chat_id=PEER, message_id="503")
    r.fake.queue(Resp(b"", status=404))
    r.step("add_message", chat=PEER, message={**msg(504, PEER, None), "contentType": 7,
                                              "contentMetadata": {"STKPKGID": "7", "STKID": "8", "STKHASH": "ab"}},
           count_unread=False)
    r.step("get_sticker_image", chat_id=PEER, message_id="504")
    for i, (pkg, sid, t, who) in enumerate([("1070", "10", 1000, ME), ("1070", "10", 2000, ME),
                                            ("1070", "10", 3000, ME), ("1070", "20", 9000, ME),
                                            ("2", "30", 5000, ME), ("2", "30", 4000, ME), ("9", "99", 1, PEER)]):
        r.step("add_message", chat=PEER, message={"id": str(600 + i), "from": who, "to": PEER, "contentType": 7,
                                                  "createdTime": t, "contentMetadata": {"STKPKGID": pkg,
                                                                                        "STKID": sid}},
               count_unread=False)
    r.step("list_frequent_stickers", limit=2)
    r.step("list_frequent_stickers")
    r.step("list_frequent_stickers", days=1)
    return r.out()


@case
def media_args(r):
    setup_chats(r)
    r.step("get_media", chat_id=PEER, message_id="101")
    r.step("get_media", chat_id=PEER, message_id="999", original=True)
    r.step("send_media", chat_id=PEER, file_path="/nonexistent/a.png")
    r.step("send_media", chat_id=PEER, file_path="/nonexistent/a.png", quality="low")
    r.step("send_images", chat_id=PEER, file_paths=["/nonexistent/a.png"], quality="low")
    r.step("send_images", chat_id=PEER, file_paths=["/nonexistent/a.png", "/nonexistent/b.png"])
    return r.out()


ANNOUNCEMENTS = [
    [[10, 1, 10], [8, 2, 0], [12, 3, [[8, 1, 5], [11, 2, "Older pin"], [11, 3, "line://nv/chatMsg"]]],
     [11, 4, PEER], [10, 5, 1700000001000], [8, 6, 0]],
    [[10, 1, 30], [8, 2, 1], [12, 3, [[8, 1, 5], [11, 2, "Newest note pin"]]], [11, 4, ME],
     [10, 5, 1700000003000], [8, 6, 1]],
    [[10, 1, 20], [8, 2, 2], [12, 3, [[11, 2, "Unknown author"]]], [11, 4, OTHER], [10, 5, 1700000002000]],
]


def channel_token():
    return ok("issueChannelToken", [[11, 1, "t1"], [11, 2, "obs1"], [10, 3, FUTURE], [11, 4, "ref1"],
                                    [11, 5, "chan-tok"]])


NOTE_FEEDS = {"code": 0, "message": "success", "result": {"feeds": [
    {"post": {"userInfo": {"writerMid": PEER, "nickname": "PeerNick"},
              "postInfo": {"homeId": GROUP, "postId": "111", "createdTime": 1700000010000,
                           "updatedTime": 1700000020000, "likeCount": 3, "commentCount": 2},
              "contents": {"text": "First note body", "media": [{"objectId": "m1"}]}}},
    {"post": {"userInfo": {"mid": ME}, "postInfo": {"homeId": GROUP, "postId": 110, "createdTime": 1700000005000},
              "contents": {"text": "Second note"}}},
    {"post": {"userInfo": {"mid": OTHER}, "postInfo": {"homeId": GROUP, "postId": "109"}, "contents": {}}}],
    "nextScrollId": "scroll-2"}}

COMMENTS = {"code": 0, "message": "success", "result": {"commentCount": 0, "existNext": True, "commentList": [
    {"commentId": "c1", "postId": "222", "userInfo": {"actorId": PEER},
     "createdTime": 1700000100000, "commentText": "@我 please check", "likeCount": 1,
     "recallInfos": [{"start": 0, "end": 2, "user": {"actorId": ME}}, {"mid": OTHER, "displayText": "Oth"}]},
    {"commentId": "c2", "postId": "222", "userInfo": {"mid": ME}, "createdTime": 1700000200000,
     "commentText": "Got it!", "likeCount": 0}]}}


@case
def groups(r):
    setup_lists(r)
    r.fake.queue(Resp(reply("getChatRoomAnnouncements", [[15, 0, [12, ANNOUNCEMENTS]]])))
    r.step("get_announcements", chat_id=GROUP)
    for chat in (PEER, SQ_CHAT, "t" + "1" * 32):
        r.step("get_announcements", chat_id=chat)
    r.fake.queue(channel_token(), ok("getChannelInfo", [[11, 1, A.NOTE_CHANNEL_ID]]), json_resp(NOTE_FEEDS))
    r.step("get_notes", chat_id=GROUP, limit=5)
    r.step("get_notes", chat_id=PEER)
    r.fake.queue(json_resp({"code": 0, "result": {"feed": {"post": {"userInfo": {"writerMid": PEER},
                                                                     "postInfo": {"postId": "222"}}}}}),
                 json_resp(COMMENTS))
    r.step("get_note_comments", chat_id=GROUP, post_id=" 222 ", limit=5)
    r.step("get_note_comments", chat_id=GROUP, post_id="  ")
    r.step("comment_note", chat_id=GROUP, post_id="111", text=" ")
    r.step("comment_note", chat_id=GROUP, post_id="111", text="hi {@all}")
    r.step("comment_note", chat_id=GROUP, post_id="111", text="hi {@" + OTHER + "}")
    r.step("comment_note", chat_id=GROUP2, post_id="111", text="hi {@" + PEER + "}")
    r.fake.queue(json_resp({"code": 0, "result": {"commentId": "c10", "createdTime": 1700000300000}}))
    r.step("comment_note", chat_id=GROUP, post_id="111", text="😀 {@" + PEER + "} and {@" + ME + "} ok")
    r.fake.queue(json_resp({"code": 0, "result": {"commentId": "c11", "commentText": "plain"}}))
    r.step("comment_note", chat_id=GROUP, post_id="111", text="plain")
    return r.out()


write("account.json", {"now": NOW, "mid": ME, "android_id": ANDROID_ID, "cases": [run(f) for f in CASES]})
