"""LINE for Mac Square (OpenChat) offline: a fake legy decodes each /SQ1 request and answers it.

Checks the exact TCompact bytes of every SquareService request against the fields the app sets
(src/native/square.py, AUDIT_MAC_SQUARE.md): getJoinedSquareChats paging (limit 50, token only
when not empty), fetchSquareChatEvents when a chat is opened (limit 200, subscriptionId 0,
syncToken "", inclusive 1, continuationToken "") and when scrolling back (direction 2), sendMessage
(reqSeq from the shared counter, squareChatMid, SquareMessage{message from = own squareMemberMid,
toType 4; fromType 4}), unsendMessage, markAsRead, getSquareChatMembers (limit 200), and the
Account routing of m… chats. No network.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.account import Account  # noqa: E402
from src.common.pacing import Pacer  # noqa: E402
from src.common.thrift import types  # noqa: E402
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402
from src.native import config  # noqa: E402
from src.native import square as SQ  # noqa: E402
from src.native.backend import NativeBackend  # noqa: E402
from src.native.client import NativeClient  # noqa: E402
from src.native.device import MAC  # noqa: E402
from src.native.transport import NativeTransport  # noqa: E402

ME = "u" + "a" * 32
CHAT = "m" + "1" * 32
CHAT2 = "m" + "2" * 32
SQUARE = "s" + "9" * 32
MY_MEMBER = "p" + "a" * 32
OTHER = "p" + "b" * 32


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
        elif ftype == 13 and v[1] == 12:
            w.write_field_begin(types.MAP, fid)
            w.write_map_begin(types.BINARY, types.STRUCT, len(v[2]))
            for k, item in v[2].items():
                w.write_string(k)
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


def request_bytes(name, request_fields):
    """What the app would put on the wire: name(1: request struct)."""
    return TCompactProtocol.write_request(name, [[12, 1, request_fields]], MAC.thrift_seqid)


def sq_message(mid, frm, text, chat=CHAT, t=1700000000000):
    return [[12, 1, [[11, 1, frm], [11, 2, chat], [8, 3, 4], [11, 4, mid], [10, 5, t],
                     [11, 10, text], [8, 15, 0]]], [8, 3, 4]]


class Resp:
    def __init__(self, content=b"", status=200, headers=None):
        self.content, self.status_code, self.text, self.headers = content, status, "", headers or {}


class FakeLegy:
    def __init__(self):
        self.calls = []          # (path, name, args, raw body)

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        args = _read_struct(r)
        path = url.split("legy.line-apps.com", 1)[1]
        self.calls.append((path, name, args, content))
        assert path == "/SQ1", (path, name)
        assert headers.get("x-line-access") == "TOKEN"
        return Resp(reply(name, getattr(self, "on_" + name)(args[1])))

    def on_getJoinedSquareChats(self, req):
        if 2 not in req:
            chats = [[[11, 1, CHAT], [11, 2, SQUARE], [8, 3, 1], [11, 4, "測試社群"]]]
            members = {CHAT: [[11, 1, MY_MEMBER], [11, 2, CHAT]]}
            statuses = {CHAT: [[12, 3, sq_message("900", OTHER, "大家好")], [11, 4, "路人"],
                               [12, 5, [[8, 1, 12], [8, 2, 3], [11, 3, "899"]]]]}
            return [[12, 0, [[15, 1, [12, chats]], [13, 2, [11, 12, members]],
                             [13, 3, [11, 12, statuses]], [11, 4, "NEXT"]]]]
        assert req[2] == b"NEXT"
        chats = [[[11, 1, CHAT2], [11, 2, SQUARE], [8, 3, 1], [11, 4, "第二聊天室"]]]
        members = {CHAT2: [[11, 1, MY_MEMBER], [11, 2, CHAT2]]}
        return [[12, 0, [[15, 1, [12, chats]], [13, 2, [11, 12, members]]]]]

    def on_fetchSquareChatEvents(self, req):
        if req.get(5) == 2:
            ev = [[10, 1, 1699999990000], [8, 2, 0],
                  [12, 3, [[12, 1, [[11, 1, CHAT], [12, 2, sq_message("800", OTHER, "更早", t=1699999990000)],
                                    [11, 3, "路人"]]]]], [11, 4, "SYNC0"]]
            return [[12, 0, [[15, 2, [12, [ev]]], [11, 3, "S0"]]]]
        evs = [[[10, 1, 1700000000000], [8, 2, 0],
                [12, 3, [[12, 1, [[11, 1, CHAT], [12, 2, sq_message("901", OTHER, "哈囉")],
                                  [11, 3, "路人"]]]]], [11, 4, "SYNC1"]],
               [[10, 1, 1700000000005], [8, 2, 1],
                [12, 3, [[12, 2, [[11, 1, CHAT], [12, 2, sq_message("902", MY_MEMBER, "我的", t=1700000000005)],
                                  [8, 3, 7], [11, 4, "我"]]]]], [11, 4, "SYNC2"]]]
        return [[12, 0, [[12, 1, [[10, 1, 5], [10, 2, 60000]]], [15, 2, [12, evs]],
                         [11, 3, "S2"], [11, 4, ""]]]]

    def on_sendMessage(self, req):
        self.sent_at = int(time.time() * 1000)
        return [[12, 0, [[12, 1, sq_message("950", MY_MEMBER, req[3][1][10].decode(), t=self.sent_at)]]]]

    def on_unsendMessage(self, req):
        return [[12, 0, [[12, 1, sq_message(req[3].decode(), MY_MEMBER, "")]]]]

    def on_markAsRead(self, req):
        return [[12, 0, []]]

    def on_getSquareChatMembers(self, req):
        if req[2] == b"":
            return [[12, 0, [[15, 1, [12, [[[11, 1, MY_MEMBER], [11, 2, SQUARE], [11, 3, "我在社群"]]]]],
                             [11, 2, "M2"]]]]
        return [[12, 0, [[15, 1, [12, [[[11, 1, OTHER], [11, 2, SQUARE], [11, 3, "路人"]]]]]]]]


def make(tmp: Path):
    config.TOKENS_FILE = tmp / "native_tokens.json"
    config.E2EE_KEYS_FILE = tmp / "keys.json"
    config.DB_KEYS_FILE = tmp / "native_db_keys.json"
    fake = FakeLegy()
    c = NativeClient("TOKEN", ME, transport=NativeTransport(client=fake), e2ee=False)
    return c, fake


def test_joined_chats_paging_bytes():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        sq = SQ.SquareService(c)
        items = sq.get_joined_square_chats()
        assert [i["chat"]["squareChatMid"] for i in items] == [CHAT, CHAT2]
        assert [x[1] for x in fake.calls] == ["getJoinedSquareChats"] * 2
        # first page: no continuationToken field at all, limit 50
        assert fake.calls[0][3] == request_bytes("getJoinedSquareChats", [[8, 3, 50]])
        assert fake.calls[1][3] == request_bytes("getJoinedSquareChats", [[11, 2, "NEXT"], [8, 3, 50]])
        assert sq.my_member_mid(CHAT) == MY_MEMBER and len(fake.calls) == 2
        st = items[0]["status"]
        assert st["unreadMessageCount"] == 3 and st["memberCount"] == 12
        assert st["lastMessage"]["text"] == "大家好" and sq.member_names[OTHER] == "路人"


def test_open_chat_events_bytes_and_previous():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        sq = SQ.SquareService(c)
        msgs, tokens = sq.fetch_chat_events(CHAT)
        assert fake.calls[0][3] == request_bytes("fetchSquareChatEvents", [
            [10, 1, 0], [11, 2, CHAT], [11, 3, ""], [8, 4, 200], [8, 6, 1], [11, 7, ""]])
        assert [m["id"] for m in msgs] == ["901", "902"] and msgs[0]["_syncToken"] == "SYNC1"
        assert msgs[0]["toType"] == 4 and msgs[0]["fromType"] == 4
        assert tokens == {"syncToken": "S2", "continuationToken": ""}
        assert sq.member_names[MY_MEMBER] == "我" and sq.message_chat["902"] == CHAT
        prev = sq.fetch_previous(CHAT, "SYNC1", 30)
        assert fake.calls[1][3] == request_bytes("fetchSquareChatEvents", [
            [11, 2, CHAT], [11, 3, "SYNC1"], [8, 4, 30], [8, 5, 2]])
        assert [m["text"] for m in prev] == ["更早"]
        try:
            sq.fetch_previous(CHAT, "", 30)
            raise AssertionError("must refuse")
        except SQ.SquareUnsupported:
            pass
        assert len(fake.calls) == 2


def test_send_unsend_read_members_bytes():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        sq = SQ.SquareService(c)
        seq_before = c.counters.next(f"{ME}:reqSeq", start=2, max_value=2 ** 31 - 2, wrap_to=1)
        sent = sq.send_message(CHAT, "嗨")
        names = [x[1] for x in fake.calls]
        assert names == ["getJoinedSquareChats", "getJoinedSquareChats", "sendMessage"], names
        args = fake.calls[2][2][1]
        msg = {"from": MY_MEMBER, "to": CHAT, "toType": 4, "id": args[3][1][4].decode(),
               "createdTime": args[3][1][5], "text": "嗨", "contentType": 0, "contentMetadata": {}}
        assert msg["id"].startswith("l") and len(msg["id"]) == 37
        assert args[1] == seq_before + 1                   # the shared "_lrsv2" counter
        assert fake.calls[2][3] == request_bytes("sendMessage", [
            [8, 1, seq_before + 1], [11, 2, CHAT],
            [12, 3, [[12, 1, NativeClient._message_fields(msg)], [8, 3, 4]]]])
        assert sent["id"] == "950" and sent["createdTime"] == fake.sent_at
        for bad in ({"reply_to": "1"},):
            try:
                sq.send_message(CHAT, "x", **bad)
                raise AssertionError("must refuse")
            except SQ.SquareUnsupported:
                pass
        sq.unsend_message(CHAT, "950")
        assert fake.calls[-1][3] == request_bytes("unsendMessage", [[11, 2, CHAT], [11, 3, "950"]])
        sq.mark_as_read(CHAT, "901")
        assert fake.calls[-1][3] == request_bytes("markAsRead", [[11, 2, CHAT], [11, 4, "901"]])
        n = len(fake.calls)
        members = sq.get_chat_members(CHAT)
        assert fake.calls[n][3] == request_bytes("getSquareChatMembers", [[11, 1, CHAT], [11, 2, ""], [8, 3, 200]])
        assert fake.calls[n + 1][3] == request_bytes("getSquareChatMembers",
                                                     [[11, 1, CHAT], [11, 2, "M2"], [8, 3, 200]])
        assert [m["displayName"] for m in members] == ["我在社群", "路人"]


def test_account_routes_square_chats():
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        from src.native import sync_cache
        # a finished full sync without Talk chats: the Talk lists need no request
        sync_cache.save(c.cache_path(), {"steps": {"1": {"status": "ok"}, "4": {"status": "ok"}},
                                         "contactsStatus": "ok", "groupsStatus": "ok",
                                         "chatMids": {"member": [], "invited": []}, "chats": {},
                                         "contacts": {}, "messageBoxes": [],
                                         "profiles": [{"mid": ME, "displayName": "我"}]})
        b = NativeBackend(c)
        a = Account(b, Pacer(enabled=False))
        assert not a.list_recent_chats()["chats"] and not fake.calls     # cache only: no request
        chats = a.list_recent_chats(refresh=True)["chats"]
        assert [(x["chat_id"], x["kind"], x["name"], x["unread"]) for x in chats] == \
            [(CHAT, "square", "測試社群", 3), (CHAT2, "square", "第二聊天室", 0)], chats
        assert chats[0]["last_message"]["text"] == "大家好" and chats[0]["last_message"]["from_name"] == "路人"
        r = a.get_messages(CHAT, count=10)
        assert r["kind"] == "square" and r["chat_name"] == "測試社群"
        texts = [(m["text"], m["is_me"], m["from_name"]) for m in r["messages"]]
        assert texts == [("哈囉", False, "路人"), ("我的", True, "我")], texts
        assert "read_count" not in r["messages"][1]
        # the read receipt is SquareService.markAsRead with the newest incoming message
        assert fake.calls[-1][1] == "markAsRead" and fake.calls[-1][2][1][4] == b"901"
        assert not any(x[1] in ("sendChatChecked", "getMessageReadRange") for x in fake.calls)
        res = a.send_message(CHAT, "測試")
        assert res["sent"] and res["message_id"] == "950" and res["encrypted"] is False
        a.unsend_message(CHAT, "950")
        assert fake.calls[-1][1] == "unsendMessage" and fake.calls[-1][2][1][2] == CHAT.encode()
        g = a.get_group_members(CHAT)
        assert g["member_count"] == 2 and g["members"][0].get("is_me") is True
        hits = a.search_groups("社群")["groups"]
        assert any(h["chat_id"] == CHAT and h["square"] for h in hits)
        try:
            a.send_message(CHAT, "hi {@all}")
            raise AssertionError("must refuse")
        except ValueError:
            pass


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all mac square offline tests passed")
