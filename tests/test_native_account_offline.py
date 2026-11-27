"""NativeAccount offline: caching, read-receipt rule, read status, unread overview, mentions,
search — against a fake NativeClient. Pacing off. No network."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.native.account import NativeAccount  # noqa: E402
from src.pacing import Pacer  # noqa: E402

ME, PEER, BOT, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "e" * 32, "c" + "d" * 32


def msg(i, frm, text, chat=PEER):
    return {"id": str(i), "from": frm, "to": chat, "text": text, "deliveredTime": 1700000000000 + i}


class Fake:
    mid = ME

    def __init__(self):
        self.calls = []

    def _log(self, name):
        self.calls.append(name)

    def get_message_boxes(self, count=50):
        self._log("boxes")
        return [{"id": PEER, "unreadCount": 2, "lastSeenMessageId": 100, "lastMessages": [msg(102, PEER, "yo")]},
                {"id": BOT, "unreadCount": 5, "lastSeenMessageId": 0, "lastMessages": []},
                {"id": GROUP, "unreadCount": 0, "lastSeenMessageId": 0, "lastMessages": []}]

    def get_recent_messages(self, chat, n):
        self._log("recent")
        if chat == GROUP:
            return [msg(200, ME, "群組公告", GROUP), msg(201, PEER, "收到", GROUP)]
        return [msg(99, PEER, "old"), msg(101, PEER, "hello"), msg(102, ME, "mine"), msg(103, PEER, "最新")]

    def get_previous_messages(self, chat, t, mid, n):
        self._log("previous")
        return [msg(50, PEER, "很久以前的 hello")] if mid > 60 else []

    def send_chat_checked(self, chat, mid):
        self._log(f"checked:{mid}")

    def get_contacts(self, mids):
        self._log("contacts")
        db = {PEER: {"displayName": "維尼"}, BOT: {"displayName": "Bank", "type": 8}}
        return {m: db.get(m, {}) for m in mids}

    def get_all_contact_ids(self):
        return [PEER, BOT]

    def get_chats(self, mids, with_members=True, with_invitees=True):
        self._log("chats")
        return [{"chatMid": GROUP, "chatName": "遠銀保代",
                 "extra": {"groupExtra": {"memberMids": {ME: 1, PEER: 1, BOT: 1}, "inviteeMids": {}}}}]

    def get_all_chat_mids(self):
        return {"memberChatMids": [GROUP]}

    def get_message_read_range(self, chats):
        return [{"chatId": GROUP, "ranges": {PEER: [{"startMessageId": 0, "endMessageId": 200}]}}]

    def compose_mentions(self, parts):
        from src.native.client import NativeClient
        return NativeClient.compose_mentions(parts)

    def send_message(self, chat, text, metadata=None, reply_to=None):
        self._log("send")
        self.last_sent = (chat, text, metadata, reply_to)
        return {"id": "300"}


def acct():
    return NativeAccount(Fake(), Pacer(enabled=False))


def test_read_receipt_rule_and_cache():
    a = acct()
    r = a.get_messages(PEER)
    assert r["marked_read_up_to"] == "103"                        # newest not-mine above lastSeen 100
    assert "checked:103" in a.c.calls
    a.get_messages(PEER)                                           # cached; nothing newer to mark
    assert a.c.calls.count("recent") == 1 and a.c.calls.count("checked:103") == 1


def test_unread_hides_official():
    u = acct().unread()
    assert [c["chat_id"] for c in u["chats"]] == [PEER] and u["hidden_official"] == 1
    assert u["chats"][0]["name"] == "維尼"


def test_read_status_group():
    s = acct().read_status(GROUP)
    m = s["messages"][0]
    assert m["id"] == "200" and m["read_by"] == ["維尼"] and m["not_read_by"] == ["Bank"]


def test_search_and_members_and_mentions():
    a = acct()
    assert a.search_contacts("維")[0]["mid"] == PEER
    assert a.search_groups("遠銀")[0]["member_count"] == 3
    hits = a.search_messages(PEER, "hello", max_pages=2)["matches"]
    assert [h["id"] for h in hits] == ["101", "50"]
    assert len(a.group_members(GROUP)["members"]) == 3
    a.send_message(GROUP, "嗨 {@" + PEER + "} 看一下", reply_to="200")
    chat, text, meta, reply = a.c.last_sent
    assert text.startswith("嗨 @維尼 ") and '"M":"' + PEER in meta["MENTION"] and reply == "200"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native account offline tests passed")
