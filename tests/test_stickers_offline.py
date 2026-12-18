"""Offline tests: sticker descriptions (src/common/stickers.py) and the Android sticker CDN URL
(src/android/sticker_cdn.py). No network."""
import _isolate  # noqa: F401
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
    print("all sticker offline tests passed")
