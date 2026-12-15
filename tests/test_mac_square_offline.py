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
        chats = a.list_recent_chats()["chats"]      # first use: getJoinedSquareChats once
        assert [x[1] for x in fake.calls] == ["getJoinedSquareChats"] * 2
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


def _account(tmp: Path):
    c, fake = make(tmp)
    from src.native import sync_cache
    sync_cache.save(c.cache_path(), {"steps": {"1": {"status": "ok"}, "4": {"status": "ok"}},
                                     "contactsStatus": "ok", "groupsStatus": "ok",
                                     "chatMids": {"member": [], "invited": []}, "chats": {},
                                     "contacts": {}, "messageBoxes": [],
                                     "profiles": [{"mid": ME, "displayName": "我"}]})
    b = NativeBackend(c)
    return Account(b, Pacer(enabled=False)), b, c, fake


def test_square_list_filled_on_first_use_once():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        r = a.list_unread()
        assert [(x["chat_id"], x["unread"]) for x in r["chats"]] == [(CHAT, 3)], r
        a.boxes(force=True)
        a.search_groups("第二")
        assert [x[1] for x in fake.calls] == ["getJoinedSquareChats"] * 2     # one listing per session


def test_own_member_mapped_before_messages():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        msgs = a.recent(CHAT)            # before names() / any refresh_squares
        assert [x[1] for x in fake.calls][:2] == ["getJoinedSquareChats"] * 2
        assert {m["id"]: m["from"] for m in msgs}["902"] == ME
        assert {m["id"]: m["from"] for m in msgs}["901"] == OTHER


def test_square_read_receipt_only_for_newer():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        assert a.get_messages(CHAT)["read_receipt_sent"] is True
        a._boxes = None                  # chat list re-read: the marked id is kept in the status
        assert a.get_messages(CHAT, refresh=True)["read_receipt_sent"] is False
        assert [x[1] for x in fake.calls].count("markAsRead") == 1
        # a Square chat that is not in the joined list: remembered per chat as well
        b.send_chat_checked(CHAT2[:-1] + "3", "901")
        assert b.message_box(CHAT2[:-1] + "3")["lastSeenMessageId"] == "901"


def test_square_paging_anchor_without_token():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        # an id only known from the chat list: the chat is opened once to get its syncToken
        prev = b.previous_messages(CHAT, {"id": "901"}, 30)
        names = [x[1] for x in fake.calls]
        assert names == ["getJoinedSquareChats"] * 2 + ["fetchSquareChatEvents"] * 2, names
        assert fake.calls[-1][2][1][3] == b"SYNC1" and [m["text"] for m in prev] == ["更早"]
        # the list's last message (900) is not among the fetched events: refused, no more requests
        n = len(fake.calls)
        try:
            b.previous_messages(CHAT, {"id": "900"}, 30)
            raise AssertionError("must refuse")
        except SQ.SquareUnsupported as e:
            assert "get_messages" in str(e)
        assert len(fake.calls) == n


def test_square_media_download_uses_g2():
    from src.native.media import mac_download_target
    for to in (CHAT, CHAT.upper()):
        m = {"id": "901", "to": to, "contentType": 1, "contentMetadata": {}}
        assert mac_download_target(m, preview=True)[0] == "/r/g2/m/901/preview.267x339"
        assert mac_download_target(m)[0] == "/r/g2/m/901"
    m = {"id": "5", "to": ME, "contentType": 2, "contentMetadata": {}}
    assert mac_download_target(m)[0] == "/r/talk/m/5"


def test_mac_send_media_square_refused_and_case_insensitive():
    from src.native.media import MediaUnsupported
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        for to in (CHAT, CHAT.upper()):
            try:
                c.media._mac_prepare(to, b"x", "a.txt", True, "original")
                raise AssertionError("must refuse")
            except MediaUnsupported as e:
                assert "Android" in str(e)
        try:
            c.media._mac_prepare(ME.upper(), b"", "a.txt", True, "original")
            raise AssertionError("must fail on the empty file")
        except ValueError as e:
            assert "empty" in str(e)
        assert not fake.calls


def test_square_reply_bytes():
    """A reply (0x101d2a84c): relatedMessageId, messageRelationType 3, relatedMessageServiceCode 2
    for an m… chat (startsWith('m') 0x1005f0804); nothing else changes."""
    with tempfile.TemporaryDirectory() as d:
        c, fake = make(Path(d))
        sq = SQ.SquareService(c)
        seq_before = c.counters.next(f"{ME}:reqSeq", start=2, max_value=2 ** 31 - 2, wrap_to=1)
        sq.send_message(CHAT, "回覆", reply_to="901")
        args = fake.calls[-1][2][1]
        assert args[3][1][21] == b"901" and args[3][1][22] == 3 and args[3][1][24] == 2
        msg = {"from": MY_MEMBER, "to": CHAT, "toType": 4, "id": args[3][1][4].decode(),
               "createdTime": args[3][1][5], "text": "回覆", "contentType": 0, "contentMetadata": {},
               "relatedMessageId": "901", "messageRelationType": 3, "relatedMessageServiceCode": 2}
        assert fake.calls[-1][3] == request_bytes("sendMessage", [
            [8, 1, seq_before + 1], [11, 2, CHAT],
            [12, 3, [[12, 1, NativeClient._message_fields(msg)], [8, 3, 4]]]])
        try:
            sq.send_message("t" + "1" * 32, "x", reply_to="901")
            raise AssertionError("threads must stay refused")
        except SQ.SquareUnsupported:
            pass


def test_square_reply_through_account():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        res = a.send_message(CHAT, "好", reply_to_message_id="901")
        assert res["sent"] and fake.calls[-1][1] == "sendMessage"
        m = fake.calls[-1][2][1][3][1]
        assert (m[21], m[22], m[24]) == (b"901", 3, 2)


def test_square_mentions_use_member_mid_and_name():
    import json
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        assert b.square_mentions_supported is True
        a.send_message(CHAT, "嗨 {@" + OTHER + "} 你好")
        m = fake.calls[-1][2][1][3][1]
        assert fake.calls[-1][1] == "sendMessage"
        assert m[10].decode() == "嗨 @路人 你好"
        meta = {k.decode(): v.decode() for k, v in m[18].items()}
        assert json.loads(meta["MENTION"]) == {"MENTIONEES": [{"M": OTHER, "S": "2", "E": "5"}]}
        assert list(json.loads(meta["MENTION"])["MENTIONEES"][0]) == ["M", "S", "E"]   # Mac order
        n = len(fake.calls)
        for text, err in (("hi {@" + "u" + "c" * 32 + "}", ValueError),      # a LINE mid in a Square
                          ("hi {@all}", ValueError),                          # server-gated @All
                          ("hi {@" + "p" + "c" * 32 + "}", LookupError)):     # not a member
            try:
                a.send_message(CHAT, text)
                raise AssertionError("must refuse: " + text)
            except err:
                pass
        assert "sendMessage" not in [x[1] for x in fake.calls[n:]]


def test_square_mentions_capability_other_backends():
    from src.android.backend import AndroidBackend
    from src.chrome.backend import ChromeBackend
    from src.account import account as acc
    assert ChromeBackend.square_mentions_supported is False
    android = object.__new__(AndroidBackend)
    assert android.square_mentions_supported is False
    # Talk groups keep the [URC] tokens; p… ids are plain text there
    tok = "{@" + "p" + "c" * 32 + "}"
    assert acc.parse_mentions("a " + tok) == ["a " + tok]
    assert acc.parse_mentions("a " + tok, square=True)[1] == {"mid": "p" + "c" * 32}


def test_square_read_status_refused_with_reason():
    with tempfile.TemporaryDirectory() as d:
        a, b, c, fake = _account(Path(d))
        a.recent(CHAT)
        try:
            a.get_read_status(CHAT)
            raise AssertionError("must refuse")
        except SQ.SquareUnsupported as e:
            assert "local database" in str(e)
        assert "getMessageReadRange" not in [x[1] for x in fake.calls]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all mac square offline tests passed")
