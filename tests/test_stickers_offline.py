"""Offline tests: sticker descriptions (src/common/stickers.py) and the Android sticker CDN URL
(src/android/sticker_cdn.py). No network."""
import _isolate  # noqa: F401
import io
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.account.account import Account, format_message
from src.android import sticker_cdn as C
from src.common import stickers as S
from src.common.pacing import Pacer


def sticker(pkg="1070", sid="17839", ver="100", opt="", h=None):
    meta = {"STKPKGID": pkg, "STKID": sid, "STKVER": ver, "STKOPT": opt}
    if h:
        meta["STKHASH"] = h
    return {"id": "9", "from": "u1", "contentType": 7, "contentMetadata": meta, "createdTime": 1}


def test_urls():
    url = lambda **k: C.sticker_url(sticker(**k)["contentMetadata"])
    assert url(ver="1002003") == (f"{C.HOST}/products/1/1002/3/1070/android/stickers/17839.png", False)
    assert url(opt="A") == (f"{C.HOST}/products/0/0/100/1070/android/animation/17839.png", True)
    assert url(opt="AS")[1] and not url(opt="S")[1] and not url(opt="P")[1] and not url(opt="XX")[1]
    assert url(h="abc") == (f"{C.HOST}/stickershop/v2/sticker/17839/abc/android/sticker.png?v=100", False)
    assert url(h="abc", opt="A")[0].endswith("/android/sticker_animation.png?v=100")
    for opt in ("T", "CT"):
        try:
            url(opt=opt)
            raise AssertionError("text sticker fetched")
        except NotImplementedError:
            pass
    assert C.user_agent().startswith("Dalvik/2.1.0 (Linux; U; Android ")


def test_descriptions_replace_the_ids():
    m = sticker()
    assert format_message(m, {}, "me")["text"] == "[sticker 1070/17839]"
    assert format_message(m, {}, "me")["sticker"]["described"] is False
    assert S.STORE.describe("1070", "17839", "  熊大  鞠躬\n謝謝 ") == "熊大 鞠躬 謝謝"
    out = format_message(m, {}, "me")
    assert out["text"] == "[sticker: 熊大 鞠躬 謝謝]" and out["sticker"]["description"] == "熊大 鞠躬 謝謝"
    other = S.StickerStore()                      # another MCP process sees it, and its update
    other.describe("1070", "17839", "x" * 500)
    assert len(format_message(m, {}, "me")["sticker"]["description"]) == S.MAX_DESCRIPTION
    if sys.platform != "win32":
        assert oct(S.db_file().stat().st_mode & 0o777) == "0o600"


class Backend:
    platform = "android"

    def __init__(self, with_cdn=True):
        self.calls = 0
        if with_cdn:
            self.download_sticker = self._dl

    def _dl(self, meta):
        self.calls += 1
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGBA", (4, 4)).save(b, "PNG")
        return b.getvalue(), False


def account(backend, msg):
    a = Account.__new__(Account)
    import threading
    a.b, a.pacer, a._lock = backend, Pacer(enabled=False), threading.RLock()
    a.find_message = lambda chat, mid: msg if mid == msg["id"] else None
    return a


def test_image_fetched_once():
    b = Backend()
    a = account(b, sticker(sid="5"))
    r1 = a.get_sticker_image("u1", "9")
    r2 = a.get_sticker_image("u1", "9")
    assert b.calls == 1 and not r1["cached"] and r2["cached"] and r1["data"] == r2["data"]
    assert (Path.home() / ".line-client" / "stickers" / "1070" / "5.png").exists()
    try:
        account(Backend(with_cdn=False), sticker(sid="6")).get_sticker_image("u1", "9")
        raise AssertionError("fetched without evidence")
    except NotImplementedError:
        pass


# ── owned list, package ids, sending ──

from test_android_offline import ME, TO, FakeSend, android  # noqa: E402
from test_native_offline import Resp, read_call, reply  # noqa: E402

from src.account.backend import LineError  # noqa: E402
from src.native.transport import NativeError  # noqa: E402


def product(pid, name, ver, rtype, h=""):
    st = [[8, 5, rtype], [8, 9, 100]] + ([[11, 3, h]] if h else [])
    return [[11, 1, pid], [11, 11, name], [8, 21, ver], [2, 32, False], [12, 93, [[12, 1, st]]],
            [10, 94, 0], [8, 97, 1]]


class FakeShop(FakeSend):
    """/TSHOP4 answers: pages = {offset: (products, answered offset, totalSize)}; sendMessage as FakeSend."""

    def __init__(self, pages, **kw):
        super().__init__(**kw)
        self.pages = pages

    def post(self, url, content=None, headers=None, timeout=None):
        if url.endswith("/TSHOP4"):
            name, args = read_call(content)
            self.calls.append(("/TSHOP4", name, args, dict(headers or {})))
            items, off, total = self.pages[args[3]]
            return Resp(reply(name, [[12, 0, [[15, 1, [12, items]], [8, 2, off], [8, 3, total]]]]))
        return super().post(url, content, headers, timeout)


def test_owned_paging():
    with tempfile.TemporaryDirectory() as d:
        # the next offset is the number of items received so far (yb7/b.java:303-308), not answered + 100
        fake = FakeShop({0: ([product("1070", "Bear", 1002003, 2, "abc")], 0, 101),
                         1: ([product("2", "Cat", 7, 1)], 1, 101)})
        c = android(fake, Path(d))
        c.profile_region_code = "TW"
        got = c.get_owned_product_summaries()
        assert [g["package_id"] for g in got] == ["1070", "2"]
        assert got[0] == {"package_id": "1070", "name": "Bear", "version": 1002003, "hash": "abc",
                          "resource_type": 2, "granted_by_default": False, "valid_until": 0, "availability": 1}
        shop = [x for x in fake.calls if x[0] == "/TSHOP4"]
        assert [x[2][3] for x in shop] == [0, 1]
        req = shop[0][2]                                              # flat args {2 shopId, 3, 4, 5 locale}
        assert set(req) == {2, 3, 4, 5} and req[2] == b"stickershop" and req[4] == 100
        assert req[5] == {1: b"zh_TW", 2: b"TW"}                     # country = profile regionCode
        assert shop[0][1] == "getOwnedProductSummaries"
        one = FakeShop({0: ([product("5", "X", 1, 1)], 0, 100)})        # 100 - 0 > 100 is false: one page
        assert len(android(one, Path(d)).get_owned_product_summaries()) == 1 and len(one.calls) == 1


def test_owned_split_by_owner():
    from src.common.stickers import StickerStore
    with tempfile.TemporaryDirectory() as d:
        st = StickerStore(Path(d) / "s.db")
        st.save_owned("Ua", [{"package_id": "1", "name": "A"}, {"package_id": "2", "name": "B"}])
        st.save_owned("Ub", [{"package_id": "2", "name": "B"}, {"package_id": "3", "name": "C"}])
        st.save_package_stickers("1", ["9"])
        st.save_package_stickers("2", ["7", "8"])
        assert [p["package_id"] for p in st.owned("Ua")] == ["1", "2"]
        assert [p["package_id"] for p in st.owned("Ub")] == ["2", "3"]
        st.save_owned("Ub", [{"package_id": "3", "name": "C"}])           # Ub's refresh leaves Ua alone
        assert [p["package_id"] for p in st.owned("Ua")] == ["1", "2"]
        assert st.package("Ub", "2") is None and st.package("Ua", "2")["name"] == "B"
        assert st.package_stickers("2") == ["7", "8"] and st.package_stickers("1") == ["9"]   # still owned by Ua
        st.save_owned("Ua", [])
        assert st.package_stickers("2") == [] and st.package_stickers("1") == []              # nobody owns them


def test_shop_language():
    from src.android import config as A
    assert [A.shop_language(x) for x in ("zh_TW", "zh_CN", "ja_JP", "en_US", "zh_HK", "pt_BR", "es_ES", "es_MX")] \
        == ["zh_TW", "zh_CN", "ja", "en", "zh_HK", "pt_BR", "es_ES", "es"]


def test_meta_url_and_headers():
    assert C.meta_url("1070", 1002003) == f"{C.HOST}/products/1/1002/3/1070/android/productInfo.meta"
    assert C.meta_url("1070", 100, "abc") == f"{C.HOST}/stickershop/v2/product/1070/abc/android/productInfo.meta?v=100"
    seen = []

    class R:
        def __init__(self, code, body):
            self.status_code, self.content = code, body

    answers = [R(200, ('{"stickers":[{"id":3,"width":1,"height":1},{"id":1},{"id":2}],'
                      '"title":{"en":"Bear","zh_TW":"熊"},"hasAnimation":true}').encode()), R(404, b"")]
    C._http_get = lambda url, headers: (seen.append((url, headers)), answers.pop(0))[1]
    info = C.fetch_product_info("1070", 100)
    assert info["stickers"] == ["3", "1", "2"] and info["title"] == "熊" and info["has_animation"]
    assert seen[0][1] == {"User-Agent": f"Line/{C.config.APP_VERSION}", "Accept-Encoding": "gzip"}
    try:
        C.fetch_product_info("1070", 100)
        raise AssertionError("404 accepted")
    except LookupError:
        pass


def test_metadata_order_and_mute():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeShop({})
        c = android(fake, Path(d))
        acct = account(Backend(), sticker())
        for rt, h, want in ((1, "", ["STKPKGID", "STKVER", "STKID"]),
                            (2, "h1", ["STKPKGID", "STKVER", "STKID", "STKOPT", "STKHASH"])):
            meta = acct._sticker_meta({"package_id": "1070", "version": 9, "hash": h, "resource_type": rt}, "5")
            assert list(meta) == want and all(isinstance(v, str) for v in meta.values())
            c.send_message(TO, None, content_type=7, metadata=meta)
            sent = [x for x in fake.calls if x[1] == "sendMessage"][-1][2]       # /S4, not compact
            m = sent[2][18]
            assert [k.decode() for k in m] == want + ["NOTIFICATION_DISABLED"] and m[b"NOTIFICATION_DISABLED"] == b"null"
            assert m[b"STKVER"] == b"9"
            assert 10 not in sent[2] and sent[2][15] == 7            # no text, contentType 7
        meta = acct._sticker_meta({"package_id": "1", "version": 1, "hash": "", "resource_type": 2}, "5")
        assert meta["STKOPT"] == "A"
        assert [acct._sticker_meta({"package_id": "1", "version": 1, "resource_type": t}, "5").get("STKOPT")
                for t in (3, 4, 5, 6)] == ["S", "AS", "P", "PS"]
        c.send_message(TO, None, content_type=7, metadata=meta, reply_to="77")
        m = [x for x in fake.calls if x[1] == "sendMessage"][-1][2][2]
        assert m[21] == b"77" and m[22] == 3 and m[24] == 1


class FakeE2EEClient:
    platform = "android"

    def __init__(self):
        self.counter_calls = []

    def next_counter(self, name, lo, hi):
        self.counter_calls.append(name)
        return len(self.counter_calls)


def test_sticker_consumes_counter_without_encrypting():
    from src.android.e2ee import AndroidE2EE
    e = AndroidE2EE.__new__(AndroidE2EE)
    e.client, e.negotiated = FakeE2EEClient(), []
    for spec, calls in ((2, 1), (1, 0)):
        info = {"specVersion": spec, "allowedTypes": [0, 1, 2, 3, 14, 15], "keyId": 1}
        e.negotiate = lambda to, force=False, info=info: (e.negotiated.append(to), info)[1]
        e.client.counter_calls.clear()
        msg = {"to": TO, "from": ME, "contentType": 7, "text": None, "contentMetadata": {"STKID": "1"}}
        assert e.encrypt_message(msg) is msg and "chunks" not in msg
        assert len(e.client.counter_calls) == calls and e.negotiated[-1] == TO
    e.negotiate = lambda to, force=False: None                     # a chat without keys: no counter step
    e.client.counter_calls.clear()
    assert e.encrypt_message(msg) is msg and not e.client.counter_calls


def test_user_not_sticker_owner():
    from src.android.backend import AndroidBackend
    b = AndroidBackend.__new__(AndroidBackend)

    class Boom:
        def send_message(self, *a, **k):
            raise NativeError("sendMessage", 32, "USER_NOT_STICKER_OWNER")

    b.c = Boom()
    try:
        b.send_sticker(TO, {"STKID": "1"}, None)
        raise AssertionError("no error")
    except LineError as e:
        assert "USER_NOT_STICKER_OWNER" in str(e)
    try:
        b.send_sticker("m" + "0" * 32, {}, None)
        raise AssertionError("square")
    except LineError:
        pass


class ShopBackend(Backend):
    mid = ME

    def __init__(self, owned=None, with_shop=True):
        super().__init__()
        self.owned = owned if owned is not None else [
            {"package_id": "1070", "name": "Bear", "version": 100, "hash": "", "resource_type": 1},
            {"package_id": "2", "name": "Anim", "version": 7, "hash": "hh", "resource_type": 2},
            {"package_id": "3", "name": "Text", "version": 1, "hash": "", "resource_type": 7}]
        self.owned_calls, self.info_calls, self.sent = 0, 0, []
        if with_shop:
            self.fetch_owned_stickers = self._owned
            self.fetch_package_info = self._info
            self.send_sticker = self._send

    def _owned(self):
        self.owned_calls += 1
        return self.owned

    def _info(self, pkg, ver, h=""):
        self.info_calls += 1
        return {"stickers": ["30", "10", "20"], "title": "T"}

    def _send(self, chat, meta, reply_to):
        self.sent.append((chat, meta, reply_to))
        return {"id": "99", "createdTime": 1700000000000}


def shop_account(backend):
    a = account(backend, sticker())
    a._index, a._recent = {}, {}
    return a


def test_account_owned_list_and_package():
    b = ShopBackend()
    a = shop_account(b)
    a.list_owned_stickers(refresh=True)
    b.owned_calls = 0
    assert [p["package_id"] for p in a.list_owned_stickers()["packages"]] == ["1070", "2", "3"]
    a.list_owned_stickers()
    assert b.owned_calls == 0                                      # cached
    a.list_owned_stickers(refresh=True)
    assert b.owned_calls == 1
    assert a.list_owned_stickers()["packages"][2]["sendable"] is False
    S.STORE.describe("1070", "10", "bear waving")
    r = a.list_package_stickers("1070")
    assert [x["sticker_id"] for x in r["stickers"]] == ["30", "10", "20"]          # meta order kept
    assert r["stickers"][1]["description"] == "bear waving" and r["stickers"][0]["described"] is False
    a.list_package_stickers("1070")
    assert b.info_calls <= 1                                       # meta fetched once
    if sys.platform != "win32":
        assert oct(S.db_file().stat().st_mode & 0o777) == "0o600"


def test_account_send_sticker():
    b = ShopBackend()
    a = shop_account(b)
    a.list_owned_stickers(refresh=True)
    r = a.send_sticker("U" + "1" * 32, "1070", "10", "55")
    assert r["sent"] and r["message_id"] == "99"
    chat, meta, rep = b.sent[-1]
    assert list(meta) == ["STKPKGID", "STKVER", "STKID"] and meta["STKVER"] == "100" and rep == "55"
    a.send_sticker("C" + "1" * 32, "2", "30")
    assert list(b.sent[-1][1]) == ["STKPKGID", "STKVER", "STKID", "STKOPT", "STKHASH"]
    assert b.sent[-1][1]["STKOPT"] == "A" and b.sent[-1][1]["STKHASH"] == "hh"
    n = len(b.sent)
    for args, exc in ((("U" + "1" * 32, "3", "1"), ValueError),            # text sticker package
                      (("U" + "1" * 32, "999", "1"), LookupError),         # not owned
                      (("U" + "1" * 32, "1070", "77"), LookupError),       # not in the package
                      (("M" + "1" * 32, "1070", "10"), ValueError)):       # Square
        try:
            a.send_sticker(*args)
            raise AssertionError(args)
        except exc:
            pass
    assert len(b.sent) == n
    assert b.owned_calls == 2                                      # the unknown package refetched once
    for plain in (ShopBackend(with_shop=False),):
        try:
            shop_account(plain).send_sticker("U" + "1" * 32, "1", "1")
            raise AssertionError("sent without evidence")
        except NotImplementedError:
            pass


def test_image_by_package_id():
    b = ShopBackend()
    a = shop_account(b)
    S.STORE.describe("2", "30", "cat")
    r1 = a.get_sticker_image(package_id="2", sticker_id="30")
    r2 = a.get_sticker_image(package_id="2", sticker_id="30")
    assert b.calls == 1 and not r1["cached"] and r2["cached"] and r1["description"] == "cat"
    for kw in ({}, {"chat_id": "U1"}, {"package_id": "2"}, {"chat_id": "U1", "message_id": "9", "package_id": "2",
                                                            "sticker_id": "1"}):
        try:
            a.get_sticker_image(**kw)
            raise AssertionError(kw)
        except ValueError:
            pass
    try:
        a.get_sticker_image(package_id="3", sticker_id="1")
        raise AssertionError("text sticker fetched")
    except NotImplementedError:
        pass


def test_frequent_stickers():
    from src.android.local_db import AndroidLocalDB
    db = AndroidLocalDB(Path(tempfile.mkdtemp()) / "a.db", ME)
    n = [0]

    def add(pkg, sid, who=ME, t=1000, ct=7):
        n[0] += 1
        db.add_message("U" + "2" * 32, {"id": str(n[0]), "from": who, "contentType": ct, "createdTime": t,
                                        "contentMetadata": {"STKPKGID": pkg, "STKID": sid}}, count_unread=False)
    for t in (1, 2, 3):
        add("1070", "10", t=t * 1000)
    add("1070", "20", t=9000)
    add("2", "30", t=5000)
    add("2", "30", t=4000)
    add("2", "99", who="u1")                      # someone else's
    add("2", "98", ct=1)                          # not a sticker
    add("2", "97", t=7000)
    db.unsend_message(str(n[0]), "UNSENT")        # unsent
    assert db.own_sticker_usage(10) == [("1070", "10", 3, 3000), ("2", "30", 2, 5000), ("1070", "20", 1, 9000)]
    assert db.own_sticker_usage(1) == [("1070", "10", 3, 3000)]
    assert db.own_sticker_usage(10, since_ms=4500) == [("1070", "20", 1, 9000), ("2", "30", 1, 5000)]
    b = ShopBackend()
    b.db = db
    a = shop_account(b)
    S.STORE.describe("1070", "10", "bear waving")
    r = a.list_frequent_stickers(limit=2)["stickers"]
    assert [(x["package_id"], x["sticker_id"], x["count"]) for x in r] == [("1070", "10", 3), ("2", "30", 2)]
    assert r[0]["description"] == "bear waving" and r[1].get("description") in (None, "cat")
    a.list_owned_stickers(refresh=True)
    r = a.list_frequent_stickers()["stickers"]
    assert r[0]["owned"] and r[0]["package_name"] == "Bear"
    try:
        shop_account(ShopBackend(with_shop=False)).list_frequent_stickers()
        raise AssertionError("listed without evidence")
    except NotImplementedError:
        pass


def test_sticker_image_from_local_db():
    from src.android.local_db import AndroidLocalDB
    db = AndroidLocalDB(Path(tempfile.mkdtemp()) / "b.db", ME)
    chat = "U" + "3" * 32
    meta = {"STKPKGID": "1070", "STKID": "10"}
    db.add_message(chat, {"id": "501", "from": "u1", "contentType": 7, "createdTime": 1, "contentMetadata": meta},
                   count_unread=False)
    db.add_message(chat, {"id": "502", "from": "u1", "contentType": 7, "createdTime": 2, "contentMetadata": meta},
                   count_unread=False)
    db.unsend_message("502", "UNSENT")
    assert db.message_by_id(chat, "501")["contentMetadata"]["STKID"] == "10"
    assert db.message_by_id(chat, "502") is None and db.message_by_id("U" + "4" * 32, "501") is None
    b = ShopBackend()
    b.db = db
    a = shop_account(b)
    S.STORE.save_image("1070", "10", b"PNG", ".png")
    assert a.get_sticker_image(chat, "501")["data"] == b"PNG"
    try:
        a.get_sticker_image(chat, "502")
        raise AssertionError("unsent found")
    except LookupError:
        pass


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
    print("all sticker offline tests passed")
