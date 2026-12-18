"""Account (src/account) offline: caching, read-receipt rule, read status, unread overview,
mentions, search, unsend rules — through NativeBackend over a fake NativeClient, plus the
ChromeBackend adapter over a fake LineChromeClient. Pacing off. No network."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.account import Account, PLATFORMS, get_platform  # noqa: E402
from src.chrome.backend import ChromeBackend  # noqa: E402
from src.common.pacing import Pacer  # noqa: E402
from src.native.backend import NativeBackend  # noqa: E402

ME, PEER, BOT, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "e" * 32, "c" + "d" * 32
NOW = int(time.time() * 1000)


def msg(i, frm, text, chat=PEER, t=None):
    return {"id": str(i), "from": frm, "to": chat, "text": text, "contentType": 0,
            "deliveredTime": t or 1700000000000 + i, "createdTime": t or 1700000000000 + i}


class FakeNative:
    """The NativeClient methods NativeBackend uses."""
    mid = ME
    e2ee = None

    def __init__(self):
        self.calls = []

    def sync_cache(self):
        """LINE for Mac: lists come only from the full sync cache (src/native/fullsync.py)."""
        self.calls.append("cache")
        chats = {c["chatMid"]: c for c in self.get_chats([GROUP])}
        self.calls.remove("chats")
        return {"steps": {"1": {"status": "ok"}, "4": {"status": "ok"}}, "contactsStatus": "ok",
                "groupsStatus": "ok",
                "contactIds": {"userFriend": [PEER], "botFriend": [BOT]},
                "contacts": {PEER: {"mid": PEER, "displayName": "維尼"},
                             BOT: {"mid": BOT, "displayName": "Bank", "capableBuddy": True}},
                "chatMids": {"member": [GROUP], "invited": []}, "chats": chats,
                "messageBoxes": self.get_message_boxes()}

    def _decrypt(self, messages):
        return messages

    def get_profile(self):
        return {"mid": ME, "displayName": "我"}

    def get_message_boxes(self, count=50, last_messages=1):
        self.calls.append("boxes")
        return [{"id": PEER, "unreadCount": 2, "lastSeenMessageId": 100, "lastMessages": [msg(102, PEER, "yo")]},
                {"id": BOT, "unreadCount": 5, "lastSeenMessageId": 0, "lastMessages": []},
                {"id": GROUP, "unreadCount": 0, "lastSeenMessageId": 0, "lastMessages": []}]

    def get_recent_messages(self, chat, n):
        self.calls.append("recent")
        if chat == GROUP:
            return [msg(200, ME, "群組公告", GROUP), msg(201, PEER, "收到", GROUP)]
        return [msg(99, PEER, "old"), msg(101, PEER, "hello"), msg(102, ME, "mine"), msg(103, PEER, "最新"),
                msg(104, ME, "剛剛", t=NOW)]

    def get_previous_messages(self, chat, t, mid, n):
        self.calls.append("previous")
        return [msg(50, PEER, "很久以前的 hello")] if mid > 60 else []

    def send_chat_checked(self, chat, mid):
        self.calls.append(f"checked:{mid}")

    def get_contacts(self, mids):
        self.calls.append("contacts")
        db = {PEER: {"mid": PEER, "displayName": "維尼"}, BOT: {"mid": BOT, "displayName": "Bank", "type": 8}}
        return {m: db.get(m, {}) for m in mids}

    def get_all_contact_ids(self):
        return [PEER, BOT]

    def get_chats(self, mids, with_members=True, with_invitees=True):
        self.calls.append("chats")
        return [{"chatMid": GROUP, "chatName": "遠銀保代",
                 "extra": {"groupExtra": {"memberMids": {ME: 1, PEER: 1, BOT: 1}, "inviteeMids": {}}}}]

    def get_all_chat_mids(self):
        return {"memberChatMids": [GROUP]}

    def get_message_read_range(self, chats):
        return [{"chatId": GROUP, "ranges": {PEER: [{"startMessageId": 0, "endMessageId": 200}]}}]

    def compose_mentions(self, parts, **kw):
        from src.native.client import NativeClient
        return NativeClient.compose_mentions(parts, **kw)

    def send_message(self, chat, text, metadata=None, reply_to=None):
        self.calls.append("send")
        self.last_sent = (chat, text, metadata, reply_to)
        return {"id": "300", "createdTime": NOW}

    def unsend_message(self, message_id):
        self.calls.append(f"unsend:{message_id}")


def acct():
    return Account(NativeBackend(FakeNative()), Pacer(enabled=False))


def test_read_receipt_rule_and_cache():
    a = acct()
    r = a.get_messages(PEER)
    assert r["read_receipt_sent"] and "checked:103" in a.b.c.calls     # newest not-mine above lastSeen 100
    assert [m["id"] for m in r["messages"]][:2] == ["99", "101"]        # oldest first
    a.get_messages(PEER)                                                 # cached; nothing newer to mark
    assert a.b.c.calls.count("recent") == 1 and a.b.c.calls.count("checked:103") == 1


def test_unread_hides_official():
    # LINE for Mac: the counters kept from operations / the full sync (client.unread_state), put
    # on the cached boxes; a box's own unreadCount (none in the app's answer) is not used
    class WithState(FakeNative):
        def unread_state(self):
            return {PEER: {"count": 2, "exact": True, "checkedId": "100", "lastMessageId": "102"},
                    BOT: {"count": 5, "exact": False}}
    u = Account(NativeBackend(WithState()), Pacer(enabled=False)).list_unread()
    assert [c["chat_id"] for c in u["chats"]] == [PEER] and u["chats"][0]["unread"] == 2
    assert "unread_is_minimum" not in u["chats"][0] and "note" in u        # BOT's count is a bound
    all_ = Account(NativeBackend(WithState()), Pacer(enabled=False)).list_unread(exclude_official=False)
    assert {c["chat_id"]: c.get("unread_is_minimum") for c in all_["chats"]} == {PEER: None, BOT: True}
    assert all_["unread_messages"] == 7
    # no state for a chat: 0 (unknown), never the box's own unreadCount
    assert acct().list_unread()["unread_chats"] == 0
    u = Account(NativeBackend(WithState()), Pacer(enabled=False)).list_unread()
    assert u["official_accounts"]["chats"] == 1 and u["chats"][0]["name"] == "維尼"


def test_read_status_group():
    s = acct().get_read_status(GROUP)
    m = s["messages"][0]
    assert m["id"] == "200" and m["read_by"] == ["維尼"] and m["not_read_by"] == ["Bank"]


def test_search_members_mentions():
    a = acct()
    assert a.search_contacts("維")["contacts"][0]["mid"] == PEER
    assert a.search_groups("遠銀")["groups"][0]["member_count"] == 3
    hits = a.search_messages(PEER, "hello", max_pages=2)["matches"]
    assert [h["id"] for h in hits] == ["101", "50"]
    assert len(a.get_group_members(GROUP)["members"]) == 3
    a.send_message(GROUP, "嗨 {@" + PEER + "} 看一下", reply_to_message_id="200")
    chat, text, meta, reply = a.b.c.last_sent
    assert text.startswith("嗨 @維尼 ") and '"M":"' + PEER in meta["MENTION"] and reply == "200"


def test_mac_lists_read_the_full_sync_cache():
    a = acct()
    a.search_contacts("")
    a.search_groups("")
    a.get_group_members(GROUP)
    a.list_recent_chats()
    # no getContactsV2 / getChats of our own: everything from sync_cache()
    assert "contacts" not in a.b.c.calls and "chats" not in a.b.c.calls and "cache" in a.b.c.calls
    assert a.search_contacts("")["total_friends"] == 2


def test_unsend_rules():
    a = acct()
    a.get_messages(PEER, mark_as_read=False)
    for mid, err in (("103", "own"), ("102", "too late")):
        try:
            a.unsend_message(PEER, mid)
            raise AssertionError("should refuse")
        except ValueError as e:
            assert err in str(e)
    assert a.unsend_message(PEER, "104")["unsent"] and "unsend:104" in a.b.c.calls


def test_db_key_cache_refresh_and_logout_keeps_it():
    import tempfile
    from src.native import config
    from src.native.backend import NativePlatform
    saved = {k: getattr(config, k) for k in ("DB_KEYS_FILE", "TOKENS_FILE", "E2EE_KEYS_FILE", "CERT_FILE")}
    tmp = Path(tempfile.mkdtemp())
    for k in saved:
        setattr(config, k, tmp / k.lower())
    try:
        fake = FakeNative()
        fake.n = 0

        def identity():
            fake.n += 1
            return f"key{fake.n}"
        fake.get_encrypted_identity = identity
        fake.logout = lambda: "ok"
        b = NativeBackend(fake)
        assert b.get_db_key() == "key1" and b.get_db_key() == "key1" and fake.n == 1   # cached in the file
        assert b.get_db_key(refresh=True) == "key2" and fake.n == 2                      # refresh asks the server
        config.TOKENS_FILE.write_text("{}")
        out = NativePlatform().logout(b)
        assert out["logged_out_on_server"] and not config.TOKENS_FILE.exists()
        assert config.DB_KEYS_FILE.exists() and b.get_db_key() == "key2"                 # logout keeps the DB key
    finally:
        for k, v in saved.items():
            setattr(config, k, v)


class FakeChrome:
    """The LineChromeClient methods ChromeBackend uses for lists (aligned lists, not dicts)."""
    mid, profile, e2ee = "U" + "a" * 32, {"displayName": "me"}, None

    def get_contacts(self, mids, forcibly=False):
        return [{"mid": m, "displayName": m[-3:]} if m.endswith("b") else None for m in mids]

    def get_groups(self, mids, forcibly=False):
        return [{"chatMid": m, "chatName": "G"} for m in mids]

    def get_all_chat_mids(self):
        return {"memberChatMids": ["C1"], "invitedChatMids": ["C2"]}


def test_chrome_adapter_and_platforms():
    b = ChromeBackend(FakeChrome())
    assert set(b.contacts(["Ubbb", "Uccc"])) == {"Ubbb"}              # missing contacts dropped
    assert b.groups(["C1"])["C1"]["chatName"] == "G"
    assert b.all_chat_mids() == ["C1"] and b.all_chat_mids(True) == ["C1", "C2"]
    assert set(PLATFORMS) == {"chrome", "mac", "android", "ipad"}
    try:
        get_platform("ipad").open()
        raise AssertionError("ipad is planned only")
    except NotImplementedError:
        pass


def test_chrome_end_of_service():
    from datetime import datetime, timedelta, timezone
    from src.chrome import eol
    from src.chrome.client import LineChromeClient as C
    from src.chrome.qr_login import QRLogin
    import requests
    real, sent = eol.now, []
    real_send = requests.Session.send
    requests.Session.send = lambda self, req, **k: sent.append(req.url)
    tw = timezone(timedelta(hours=8))
    p = get_platform("chrome")

    def refused(f):
        try:
            f()
        except eol.ServiceEnded as e:
            assert "LINE_PLATFORM=android" in str(e)
            return True
        return False
    try:
        c = C.__new__(C)
        c._session = eol.Session()
        login = QRLogin(None)
        eol.now = lambda: datetime(2027, 1, 25, 23, 59, 59, tzinfo=tw)
        assert not refused(p.check) and "2027-01-26" in p.notice()
        c._session.get("https://example.invalid/")
        assert len(sent) == 1
        eol.now = lambda: datetime(2027, 1, 26, tzinfo=tw)
        for f in (p.check, p.open, p.login_flow, lambda: c._session.get("https://example.invalid/"),
                  lambda: login.session.post("https://example.invalid/")):
            assert refused(f)
        assert len(sent) == 1 and p.notice() is None
        get_platform("android").check(), get_platform("mac").check()         # not affected
    finally:
        eol.now, requests.Session.send = real, real_send


def test_mcp_send_images_mac_passes_file_names():
    """line_send_images → Account.send_images → NativeBackend.send_image_group → media.send_images:
    on Mac the file names go along (the app uses them in the upload params and copy suffix); the
    tool answers an error dict when the media layer refuses."""
    import io
    import tempfile
    from PIL import Image
    from src.mcp import server as S
    from src.native.media import MediaUnsupported

    class Media:
        def __init__(self, refuse=False):
            self.calls, self.refuse = [], refuse

        def send_images(self, to, items, original, names=None):
            self.calls.append((to, len(items), original, names))
            if self.refuse:
                raise MediaUnsupported("refused here")
            return [{"id": f"M{i}", "flow": 1, "contentMetadata": {}} for i in range(len(items))]

    with tempfile.TemporaryDirectory() as d:
        paths = []
        for i in range(2):
            buf = io.BytesIO()
            Image.new("RGB", (8, 8), (i, i, i)).save(buf, "JPEG")
            p = Path(d) / f"照片{i}.jpg"
            p.write_bytes(buf.getvalue())
            paths.append(str(p))
        a = acct()
        assert a.b.media_send_supported
        a.b.c.media = Media()
        old = S._account
        S._account = a
        try:
            out = S.line_send_images(PEER, paths, "original")
            assert out["message_ids"] == ["M0", "M1"], out
            assert a.b.c.media.calls == [(PEER, 2, True, ["照片0.jpg", "照片1.jpg"])]
            a.b.c.media = Media(refuse=True)
            out = S.line_send_images(PEER, paths, "standard")
        finally:
            S._account = old
        assert set(out) == {"error"} and "refused here" in out["error"], out
        assert "send" not in a.b.c.calls

def test_unsent_message_is_marked():
    from src.account.account import format_message
    m = {"id": "5", "contentType": 1, "from": "ume", "createdTime": 1, "contentMetadata": {}, "_unsent": "UNSENT"}
    out = format_message(m, {"ume": "Me"}, "ume")
    assert out["unsent"] is True and out["type"] == "image" and out["from_name"] == "Me"
    assert "media" not in out and "encrypted" not in out
    assert "unsent" not in format_message({**m, "_unsent": None}, {}, "ume")


def test_safe_filename_windows_reserved_and_length():
    from src.account.account import _safe
    assert _safe("CON") == "_CON"
    assert _safe("con.txt") == "_con.txt"
    assert _safe("NUL") == "_NUL"
    assert _safe("com1.png") == "_com1.png"
    assert _safe("LPT9") == "_LPT9"
    assert _safe("CONSOLE") == "CONSOLE"
    long_name = "a" * 150
    expected_len = 80 if sys.platform == "win32" else 120
    assert len(_safe(long_name)) == expected_len
    assert _safe("   ...  ") == "file"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all account offline tests passed")
