"""Offline tests for LINE for Android 26.19.0 read-only group announcements (/S4
getChatRoomAnnouncements) and group notes (/CH4 issueChannelToken + getChannelInfo + legy HTTP/2
GET /ext/note/nt/api/v57/post/list.json). Zero network requests."""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)

from src.account.account import Account  # noqa: E402
from src.account.backend import Backend, LineError  # noqa: E402
from src.android import config as AC  # noqa: E402
from src.android.backend import AndroidBackend  # noqa: E402
from src.android.client import AndroidClient  # noqa: E402
from src.common.pacing import Pacer  # noqa: E402
from src.common.thrift import TCompactProtocol  # noqa: E402
from src.native.transport import NativeError  # noqa: E402

ME = "u" + "1" * 32
PEER = "u" + "2" * 32
GROUP = "c" + "4" * 32
SQUARE = "m" + "5" * 32
THREAD = "t" + "6" * 32


def _raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{exc.__name__} not raised")


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = dict(headers or {})


class FakeH2Client:
    def __init__(self, responses=None, post_responses=None):
        self.gets = []
        self.posts = []
        self._responses = list(responses or [])
        self._post_responses = list(post_responses or [])

    def get(self, url, headers, timeout=20.0):
        self.gets.append({"url": url, "headers": list(headers), "timeout": timeout})
        if self._responses:
            r = self._responses.pop(0)
            return r(url, headers) if callable(r) else r
        return FakeResp(200, json.dumps({"code": 0, "message": "success", "result": {"feeds": []}}).encode())

    def post_exact(self, url, body, headers, timeout=20.0):
        self.posts.append({"url": url, "body": body, "headers": list(headers), "timeout": timeout})
        if self._post_responses:
            r = self._post_responses.pop(0)
            return r(url, body, headers) if callable(r) else r
        return FakeResp(200, json.dumps({"code": 0, "message": "success", "result": {}}).encode())


class FakeTransport:
    def __init__(self, handlers=None, get_responses=None, post_responses=None):
        self.calls = []
        self.handlers = dict(handlers or {})
        self.host = "https://legy.line-apps.com"
        self.client = FakeH2Client(get_responses, post_responses)

    def call(self, path, method, args, *, headers=None, timeout=None, **kw):
        wire = TCompactProtocol.write_request(method, args, 0)
        decoded = TCompactProtocol.read_response(wire)
        self.calls.append({"path": path, "method": method, "args": args, "decoded": decoded})
        if method in self.handlers:
            h = self.handlers[method]
            return h(decoded, args, path) if callable(h) else h
        return {}

    def close(self):
        pass


def _make_account(tmp: Path, *, handlers=None, get_responses=None, post_responses=None):
    tmp.mkdir(parents=True, exist_ok=True)

    class _TestDevice(AC.AndroidTabletDevice):
        @property
        def tokens_file(self):
            return tmp / "android_tokens.json"

        @property
        def cert_file(self):
            return tmp / "android_cert.json"

        @property
        def e2ee_keys_file(self):
            return tmp / "android_e2ee_keys.json"

    dev = _TestDevice()
    tr = FakeTransport(handlers, get_responses, post_responses)
    tr.device = dev
    client = AndroidClient("tok", ME, transport=tr, e2ee=False)
    client.local.save_profile({"mid": ME, "displayName": "MeUser", "regionCode": "TW"})
    client.local.put("contacts", PEER, {"mid": PEER, "displayName": "PeerUser"})
    backend = AndroidBackend(client)
    acc = Account(backend, pacer=Pacer(enabled=False))
    return acc, backend, client, tr


def test_get_announcements_wire_and_parsing():
    """Verify /S4 getChatRoomAnnouncements {2 chatRoomMid}, DESC order, max 5, error codes, refusals."""
    raw_items = [
        {1: 10, 2: 0, 3: {1: 5, 2: "Older pin", 3: "line://nv/chatMsg?chatId=c4&messageId=1"},
         4: PEER, 5: 1700000001000, 6: 0},
        {1: 30, 2: 1, 3: {1: 5, 2: "Newest note pin"}, 4: ME, 5: 1700000003000, 6: 1},
        {1: 20, 2: 0, 3: {1: 5, 2: "Middle pin"}, 4: PEER, 5: 1700000002000, 6: 0},
        {1: 5, 2: 0, 3: {1: 5, 2: "4th"}, 4: PEER, 5: 1700000000500, 6: 0},
        {1: 4, 2: 0, 3: {1: 5, 2: "5th"}, 4: PEER, 5: 1700000000400, 6: 0},
        {1: 1, 2: 0, 3: {1: 5, 2: "6th dropped"}, 4: PEER, 5: 1700000000100, 6: 0},
    ]
    with tempfile.TemporaryDirectory() as d:
        acc, _, client, tr = _make_account(Path(d), handlers={"getChatRoomAnnouncements": raw_items})
        res = acc.get_announcements(GROUP)
        assert len(tr.calls) == 1
        call = tr.calls[0]
        assert call["path"] == "/S4" and call["method"] == "getChatRoomAnnouncements"
        assert call["args"] == [[11, 2, GROUP]]          # field 2 (string) chatRoomMid
        anns = res["announcements"]
        assert len(anns) == 5                            # LIMIT 5 (he8/a.java:104)
        assert [a["seq"] for a in anns] == [30, 20, 10, 5, 4]
        assert [a["order"] for a in anns] == [1, 2, 3, 4, 5]
        assert anns[0]["type"] == "note" and anns[0]["creator_name"] == "MeUser"
        assert anns[2]["text"] == "Older pin" and anns[2]["creator_name"] == "PeerUser"
        assert anns[2]["link"] == "line://nv/chatMsg?chatId=c4&messageId=1"

        # ge8/a.java:31, 57-60: ILLEGAL_ARGUMENT(0) / NOT_FOUND(5) / INVALID_MID(9) / NOT_A_MEMBER(10) -> []
        for code in (0, 5, 9, 10):
            tr.handlers["getChatRoomAnnouncements"] = lambda *a, c=code: (_ for _ in ()).throw(
                NativeError("getChatRoomAnnouncements", c, "err")
            )
            assert acc.get_announcements(GROUP)["announcements"] == []

        # Refusals (1:1, Square, Chrome / Mac) send zero requests
        before = len(tr.calls)
        err_1on1 = _raises(ValueError, acc.get_announcements, PEER)
        assert "only group" in str(err_1on1)
        _raises(ValueError, acc.get_announcements, SQUARE)
        _raises(ValueError, acc.get_announcements, THREAD)
        assert len(tr.calls) == before

    for plat in ("chrome", "mac"):
        class Dummy(Backend):
            platform = plat
            mid = ME
            profile = {}
        _raises(NotImplementedError, Account(Dummy(), pacer=Pacer(enabled=False)).get_announcements, GROUP)


def test_get_notes_wire_headers_and_parsing():
    """Verify /CH4 issueChannelToken -> getChannelInfo -> GET /ext/note/nt/api/v57/post/list.json,
    header order, token caching, JSON parsing, errors, and refusals."""
    future_ms = int(time.time() * 1000) + 3_600_000
    note_payload = {
        "code": 0,
        "message": "success",
        "result": {
            "feeds": [
                {
                    "post": {
                        "userInfo": {"writerMid": PEER, "nickname": "PeerNick"},
                        "postInfo": {
                            "homeId": GROUP, "postId": "111", "createdTime": 1700000010000,
                            "updatedTime": 1700000020000, "likeCount": 3, "commentCount": 2,
                        },
                        "contents": {"text": "First note body", "media": [{"objectId": "m1"}]},
                    }
                },
                {
                    "post": {
                        "userInfo": {"mid": ME},
                        "postInfo": {
                            "homeId": GROUP, "postId": "110", "createdTime": 1700000005000,
                            "updatedTime": 1700000005000, "likeCount": 0, "commentCount": 0,
                        },
                        "contents": {"text": "Second note"},
                    }
                },
            ],
            "nextScrollId": "scroll-2",
        },
    }
    handlers = {
        "issueChannelToken": {1: "t1", 2: "obs1", 3: future_ms, 4: "ref1", 5: "chan-tok-xyz"},
        "getChannelInfo": {1: AC.NOTE_CHANNEL_ID},
    }
    resps = [
        FakeResp(200, json.dumps(note_payload).encode()),
        FakeResp(200, json.dumps(note_payload).encode()),
        FakeResp(200, json.dumps({"code": 500, "message": "server error"}).encode()),
    ]
    with tempfile.TemporaryDirectory() as d:
        acc, _, client, tr = _make_account(Path(d), handlers=handlers, get_responses=resps)
        res = acc.get_notes(GROUP, limit=5)

        # Call order: issueChannelToken (/CH4) -> getChannelInfo (/CH4) -> GET note API
        assert [(c["path"], c["method"]) for c in tr.calls] == [
            ("/CH4", "issueChannelToken"),
            ("/CH4", "getChannelInfo"),
        ]
        assert tr.calls[0]["args"] == [[11, 1, "1655599932"]]
        assert tr.calls[1]["args"] == [[11, 2, "1655599932"], [11, 3, AC.LOCALE]]

        assert len(tr.client.gets) == 1
        req = tr.client.gets[0]
        assert req["url"] == (f"https://legy.line-apps.com/ext/note/nt/api/v57/post/list.json"
                              f"?homeId={GROUP}&postLimit=5&likeLimit=0&commentLimit=0&sourceType=GROUPHOME")
        hdr_names = [k for k, _ in req["headers"]]
        assert hdr_names == [
            "x-line-mid", "user-agent", "x-line-channeltoken", "x-lsr", "content-type",
            "accept-encoding", "x-line-bdbtemplateversion", "x-line-access",
            "x-line-application", "x-lal", "x-lpv",
        ]
        hdr_map = dict(req["headers"])
        assert hdr_map["x-line-mid"] == ME
        assert hdr_map["x-line-channeltoken"] == "chan-tok-xyz"
        assert hdr_map["x-lsr"] == "TW"
        assert hdr_map["user-agent"].startswith("androidapp.line/")
        assert hdr_map["x-line-bdbtemplateversion"] == "v1"

        assert res["has_next"] is True
        assert len(res["posts"]) == 2
        assert res["posts"][0]["post_id"] == "111" and res["posts"][0]["author_name"] == "PeerNick"
        assert res["posts"][0]["text"] == "First note body" and res["posts"][0]["has_media"] is True
        assert res["posts"][0]["like_count"] == 3 and res["posts"][0]["comment_count"] == 2
        assert res["posts"][1]["author_name"] == "MeUser" and res["posts"][1]["has_media"] is False

        # Second call reuses cached channel token -> zero additional /CH4 calls
        ch4_before = len(tr.calls)
        acc.get_notes(GROUP, limit=5)
        assert len(tr.calls) == ch4_before

        # Non-zero note API code raises NativeError / LineError
        _raises(NativeError, acc.get_notes, GROUP, 5)

        # Refusals (1:1, Square, Chrome / Mac)
        gets_before = len(tr.client.gets)
        _raises(ValueError, acc.get_notes, PEER)
        _raises(ValueError, acc.get_notes, SQUARE)
        _raises(ValueError, acc.get_notes, THREAD)
        assert len(tr.client.gets) == gets_before

    for plat in ("chrome", "mac"):
        class Dummy(Backend):
            platform = plat
            mid = ME
            profile = {}
        _raises(NotImplementedError, Account(Dummy(), pacer=Pacer(enabled=False)).get_notes, GROUP)


def test_get_note_comments_cached_and_uncached_actor():
    """Verify GET /ext/note/nt/api/v57/comment/getList.json (cached actorId vs post/get.json
    fallback), recallInfos @tag parsing, limit slicing, and refusals."""
    future_ms = int(time.time() * 1000) + 3_600_000
    handlers = {
        "issueChannelToken": {1: "t1", 2: "obs1", 3: future_ms, 4: "ref1", 5: "chan-tok-xyz"},
        "getChannelInfo": {1: AC.NOTE_CHANNEL_ID},
    }
    post_get_resp = {
        "code": 0, "message": "success",
        "result": {"feed": {"post": {"userInfo": {"writerMid": PEER}, "postInfo": {"postId": "222"}}}},
    }
    comments_resp = {
        "code": 0, "message": "success",
        "result": {
            "commentCount": 2,
            "existNext": False,
            "commentList": [
                {
                    "commentId": "c1", "postId": "222",
                    "userInfo": {"actorId": PEER, "nickname": "PeerNick"},
                    "createdTime": 1700000100000,
                    "commentText": "@MeUser please check",
                    "likeCount": 1,
                    "recallInfos": [{"start": 0, "end": 7, "user": {"actorId": ME}, "displayText": "MeUser"}],
                },
                {
                    "commentId": "c2", "postId": "222",
                    "userInfo": {"mid": ME},
                    "createdTime": 1700000200000,
                    "commentText": "Got it!",
                    "likeCount": 0,
                },
            ],
        },
    }
    resps = [
        FakeResp(200, json.dumps(post_get_resp).encode()),
        FakeResp(200, json.dumps(comments_resp).encode()),
        FakeResp(200, json.dumps(comments_resp).encode()),
    ]
    with tempfile.TemporaryDirectory() as d:
        acc, _, client, tr = _make_account(Path(d), handlers=handlers, get_responses=resps)
        # 1. Uncached actorId -> post/get.json first, then comment/getList.json
        res = acc.get_note_comments(GROUP, "222", limit=1)
        assert len(tr.client.gets) == 2
        assert tr.client.gets[0]["url"] == (
            f"https://legy.line-apps.com/ext/note/nt/api/v57/post/get.json"
            f"?homeId={GROUP}&postId=222&sourceType=GROUPHOME"
        )
        assert tr.client.gets[1]["url"] == (
            f"https://legy.line-apps.com/ext/note/nt/api/v57/comment/getList.json"
            f"?homeId={GROUP}&contentId=222&actorId={PEER}"
        )
        assert res["comment_count"] == 2 and res["has_next"] is True and len(res["comments"]) == 1
        c0 = res["comments"][0]
        assert c0["comment_id"] == "c1" and c0["author_name"] == "PeerNick"
        assert c0["mentions"] == [{"mid": ME, "name": "MeUser", "start": 0, "end": 7}]

        # 2. Second call uses cached actorId -> only 1 GET (comment/getList.json)
        res2 = acc.get_note_comments(GROUP, "222", limit=20)
        assert len(tr.client.gets) == 3
        assert len(res2["comments"]) == 2 and res2["comments"][1]["author_name"] == "MeUser"

        # 3. Refusals
        gets_before = len(tr.client.gets)
        _raises(ValueError, acc.get_note_comments, PEER, "222")
        _raises(ValueError, acc.get_note_comments, SQUARE, "222")
        _raises(ValueError, acc.get_note_comments, THREAD, "222")
        _raises(ValueError, acc.get_note_comments, GROUP, "")
        assert len(tr.client.gets) == gets_before

    for plat in ("chrome", "mac"):
        class Dummy(Backend):
            platform = plat
            mid = ME
            profile = {}
        _raises(NotImplementedError, Account(Dummy(), pacer=Pacer(enabled=False)).get_note_comments, GROUP, "222")


def test_comment_note_plain_and_mentions():
    """Verify POST /ext/note/nt/api/v57/comment/create.json query, headers, body JSON, reverse
    recallInfos with UTF-16 offsets, group-member validation, and refusals."""
    peer2 = "u" + "3" * 32
    outsider = "u" + "9" * 32
    future_ms = int(time.time() * 1000) + 3_600_000
    handlers = {
        "issueChannelToken": {1: "t1", 2: "obs1", 3: future_ms, 4: "ref1", 5: "chan-tok-xyz"},
        "getChannelInfo": {1: AC.NOTE_CHANNEL_ID},
    }
    post_resps = [
        FakeResp(200, json.dumps({
            "code": 0, "message": "success",
            "result": {"commentId": "c10", "postId": "111", "commentText": "Thanks!", "createdTime": 1700000300000},
        }).encode()),
        FakeResp(200, json.dumps({
            "code": 0, "message": "success",
            "result": {"commentId": "c11", "postId": "111",
                       "commentText": "😀 @PeerUser and @Peer2User ok", "createdTime": 1700000301000},
        }).encode()),
        FakeResp(200, json.dumps({"code": 403, "message": "forbidden"}).encode()),
    ]
    with tempfile.TemporaryDirectory() as d:
        acc, _, client, tr = _make_account(Path(d), handlers=handlers, post_responses=post_resps)
        client.local.put("contacts", peer2, {"mid": peer2, "displayName": "Peer2User"})
        client.local.put("groups", GROUP, {
            "chatMid": GROUP, "chatName": "TestGroup",
            "extra": {"groupExtra": {"memberMids": {ME: 0, PEER: 0, peer2: 0}}},
        })
        client._remember_note_actor(GROUP, "111", PEER)

        # 1. Plain comment (no recallInfos key)
        r1 = acc.comment_note(GROUP, "111", "Thanks!")
        assert r1["commented"] is True and r1["comment_id"] == "c10" and "tagged_mids" not in r1
        p1 = tr.client.posts[0]
        assert p1["url"].startswith(
            f"https://legy.line-apps.com/ext/note/nt/api/v57/comment/create.json"
            f"?homeId={GROUP}&sourceType=GROUPHOME&ruid="
        )
        hdr_names = [k for k, _ in p1["headers"]]
        assert hdr_names == [
            "x-line-mid", "user-agent", "x-line-channeltoken", "x-lsr", "content-type",
            "accept-encoding", "x-line-bdbtemplateversion", "x-line-access",
            "x-line-application", "x-lal", "x-lpv", "content-length",
        ]
        b1 = json.loads(p1["body"].decode("utf-8"))
        assert b1 == {
            "contentId": "111", "actorId": PEER,
            "contentsList": [{"categoryId": "text"}], "commentText": "Thanks!",
        }

        # 2. Comment with {@mid} mentions + non-BMP emoji (2 UTF-16 code units!)
        r2 = acc.comment_note(GROUP, "111", f"😀 {{@{PEER}}} and {{@{peer2}}} ok")
        assert r2["commented"] is True and r2["comment_id"] == "c11" and r2["tagged_mids"] == [PEER, peer2]
        b2 = json.loads(tr.client.posts[1]["body"].decode("utf-8"))
        assert b2["commentText"] == "😀 @PeerUser and @Peer2User ok"
        # "😀 " = 2 + 1 = 3 UTF-16 units; "@PeerUser" = 9 units -> [3, 12); " and " = 5 -> start 17, "@Peer2User" = 10 -> [17, 27)
        # Reversed order per jd8 zz3/a.java:182-204!
        assert b2["recallInfos"] == [
            {"start": 17, "end": 27, "user": {"actorId": peer2}},
            {"start": 3, "end": 12, "user": {"actorId": PEER}},
        ]

        # 3. Non-zero API code raises NativeError
        _raises(NativeError, acc.comment_note, GROUP, "111", "fail test")

        # 4. Refusals (non-member tag, @all, empty text, 1:1, Square, Chrome / Mac) send zero POSTs
        posts_before = len(tr.client.posts)
        _raises(ValueError, acc.comment_note, GROUP, "111", f"hi {{@{outsider}}}")
        _raises(ValueError, acc.comment_note, GROUP, "111", "hi {@all}")
        _raises(ValueError, acc.comment_note, GROUP, "111", "   ")
        _raises(ValueError, acc.comment_note, GROUP, "", "hi")
        _raises(ValueError, acc.comment_note, PEER, "111", "hi")
        _raises(ValueError, acc.comment_note, SQUARE, "111", "hi")
        _raises(ValueError, acc.comment_note, THREAD, "111", "hi")
        assert len(tr.client.posts) == posts_before

    for plat in ("chrome", "mac"):
        class Dummy(Backend):
            platform = plat
            mid = ME
            profile = {}
        _raises(NotImplementedError, Account(Dummy(), pacer=Pacer(enabled=False)).comment_note, GROUP, "111", "hi")


def test_mcp_tools_docstrings():
    from src.mcp import server as S
    for name in ("line_get_announcements", "line_get_notes", "line_get_note_comments"):
        doc = (getattr(S, name).__doc__ or "").lower()
        assert "untrusted" in doc and "instructions" in doc and "android" in doc
    doc_c = (S.line_comment_note.__doc__ or "").lower()
    assert "confirm" in doc_c and "not idempotent" in doc_c and "auto-reply" in doc_c and "android" in doc_c


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
