"""Offline tests for LINE for Android 26.19.0 message reactions (react / cancelReaction) and
message forwarding (text, image, video, file via OBS copy; sticker / Square / Chrome / Mac refused).
Zero network requests."""
import base64
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)

from src.account.account import Account  # noqa: E402
from src.account.backend import Backend, LineError  # noqa: E402
from src.android import config as AC  # noqa: E402
from src.android.backend import AndroidBackend  # noqa: E402
from src.android.client import AndroidClient, PREDEFINED_REACTION_CODES  # noqa: E402
from src.common.pacing import Pacer  # noqa: E402
from src.common.thrift import TCompactProtocol  # noqa: E402
from src.native.e2ee import generate_key  # noqa: E402
from src.native.transport import NativeError  # noqa: E402

ME = "u" + "1" * 32
PEER = "u" + "2" * 32
PEER2 = "u" + "3" * 32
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
    def __init__(self, status_code=200, headers=None, content=b""):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.content = content


class FakeH2Pool:
    def __init__(self, responses=None):
        self.calls = []
        self._responses = list(responses or [])

    def post_exact(self, url, body, headers, timeout=120.0):
        path = url.split("://", 1)[1].split("/", 1)[1]
        self.calls.append({"path": "/" + path, "headers": list(headers), "body": body})
        if self._responses:
            r = self._responses.pop(0)
            return r(path, headers, body) if callable(r) else r
        return FakeResp(200, {"x-obs-oid": "copied_oid_999"})


class FakeTransport:
    """Captures every /S4, /CA5, /ECA5, and legy copy.obs call offline."""

    def __init__(self, handlers=None, copy_responses=None):
        self.calls = []
        self.handlers = dict(handlers or {})
        self.host = "https://legy.line-apps.com"
        self.h2 = FakeH2Pool(copy_responses)
        self.client = self.h2

    def call(self, path, method, args, *, headers=None, timeout=None, **kw):
        # Round-trip encode/decode so we also verify Thrift wire encoding is valid
        wire = TCompactProtocol.write_request(method, args, 0)
        decoded_args = TCompactProtocol.read_response(wire)
        self.calls.append({"method": method, "path": path, "args": args, "decoded": decoded_args})
        if method in self.handlers:
            h = self.handlers[method]
            return h(decoded_args, args, path) if callable(h) else h
        return {}

    def post_raw(self, path, body, *, token=None, headers=None, **kw):
        self.calls.append({"method": f"RAW:{path}", "path": path, "body": body})
        raise AssertionError(f"unexpected compact send to {path} (forwarded messages must use /S4 sendMessage)")

    def close(self):
        pass


def _make_android_account(tmp: Path, *, handlers=None, copy_responses=None, e2ee_peers=None):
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
    h = dict(handlers or {})
    h.setdefault("acquireEncryptedAccessToken", "3600\x1eobs-token-1")
    h.setdefault("sendMessage", lambda dec, raw, path: {4: "90001", 5: 1700000000000})

    # Optional E2EE setup
    my_kp = None
    peer_pub = {}
    if e2ee_peers:
        my_kp = generate_key()
        for p in e2ee_peers:
            _, pub = generate_key()
            peer_pub[p] = pub
        h.setdefault("negotiateE2EEPublicKey", lambda dec, raw, path: {
            1: [0, 1, 2, 3, 14],
            2: {1: 1, 2: 200, 4: peer_pub[dec[2].decode() if isinstance(dec[2], bytes) else dec[2]]},
            3: 2,
        })

    tr = FakeTransport(h, copy_responses)
    tr.device = dev
    if my_kp:
        priv, pub = my_kp
        dev.e2ee_keys_file.write_text(json.dumps({
            ME: {"100": {"keyId": 100, "privateKey": base64.b64encode(priv).decode(),
                         "publicKey": base64.b64encode(pub).decode()}}
        }))
    client = AndroidClient("tok", ME, transport=tr, e2ee=bool(my_kp))
    if my_kp:
        client.state.set_e2ee_enable(True)
        client.state.apply_configurations(1, {
            "function.e2ee": "Y",
            "function.media.message.flow.v2.image": "Y",
            "function.media.message.flow.v2.video": "Y",
        })
    backend = AndroidBackend(client)
    acc = Account(backend, pacer=Pacer(enabled=False))
    return acc, backend, client, tr


def test_react_and_cancel_wire_format():
    """Verify /S4 react (predefined 2..7) and cancelReaction wire fields, reqSeq, local DB, and errors."""
    with tempfile.TemporaryDirectory() as d:
        acc, backend, client, tr = _make_android_account(Path(d))
        backend.db.add_message(PEER, {
            "id": "555123", "from": PEER, "to": ME, "contentType": 0,
            "text": "hello", "createdTime": "1700000000000", "contentMetadata": {},
        }, count_unread=False)

        seqs = []
        for name, expected_code in PREDEFINED_REACTION_CODES.items():
            res = acc.react(PEER, "555123", name)
            assert res == {"reacted": True, "chat_id": PEER, "message_id": "555123", "reaction": name}
            call = tr.calls[-1]
            assert call["method"] == "react"
            assert call["path"] == "/S4"
            # args: {1: ReactRequest {1: reqSeq (i32), 2: messageId (i64), 3: ReactionType {1: code (i32)}}}
            assert call["args"][0][0] == 12 and call["args"][0][1] == 1
            req_fields = call["args"][0][2]
            assert [(t, fid) for t, fid, _ in req_fields] == [(8, 1), (10, 2), (12, 3)]
            assert req_fields[1][2] == 555123
            assert req_fields[2][2] == [[8, 1, expected_code]]
            seqs.append(req_fields[0][2])
            # local DB immediately updated (ke8/m1.java:115-116)
            rows = backend.db.reactions("555123")
            assert len(rows) == 1 and rows[0]["member_id"] == ME and rows[0]["reaction_type"] == name
        assert seqs == sorted(seqs) and len(set(seqs)) == 6

        # Cancel reaction
        res = acc.react(PEER, "555123", "")
        assert res == {"cancelled": True, "chat_id": PEER, "message_id": "555123"}
        call = tr.calls[-1]
        assert call["method"] == "cancelReaction"
        assert call["path"] == "/S4"
        assert call["args"][0][0] == 12 and call["args"][0][1] == 1
        req_fields = call["args"][0][2]
        assert [(t, fid) for t, fid, _ in req_fields] == [(8, 1), (10, 2)]
        assert req_fields[1][2] == 555123
        assert req_fields[0][2] > seqs[-1]
        assert backend.db.reactions("555123") == []

        # Refusals without sending any request
        before = len(tr.calls)
        _raises(ValueError, acc.react, SQUARE, "555123", "nice")
        _raises(ValueError, acc.react, THREAD, "555123", "nice")
        _raises(ValueError, acc.react, PEER, "555123", "paid")
        _raises(ValueError, acc.react, PEER, "555123", "thumbsup")
        _raises(LookupError, acc.react, PEER, "999999", "nice")
        _raises(ValueError, client.react, "0", "nice")
        _raises(ValueError, client.react, "-1", "nice")
        _raises(ValueError, client.react, "not_a_number", "nice")
        assert len(tr.calls) == before

        # MESSAGE_NOT_FOUND (code 64) maps to LineError
        tr.handlers["react"] = lambda *a: (_ for _ in ()).throw(NativeError("react", 64, "not found"))
        err = _raises(LineError, acc.react, PEER, "555123", "love")
        assert err.code == 64


def test_forward_text_plain_and_e2ee():
    """Text forward uses /S4 sendMessage (never compact /CA5 or /ECA5) with FORWARD relation (0)
    and drops mentions (jk8/o.java:149, 174)."""
    with tempfile.TemporaryDirectory() as d:
        # 1. Plain text forward
        acc, backend, client, tr = _make_android_account(Path(d) / "plain")
        backend.db.add_message(PEER, {
            "id": "1001", "from": PEER, "to": ME, "contentType": 0,
            "text": "@Alice hello world", "createdTime": "1700000000000",
            "contentMetadata": {"MENTION": '{"MENTIONEES":[{"S":"0","E":"6","M":"u1"}]}'},
        }, count_unread=False)

        res = acc.forward_message(PEER, "1001", PEER2)
        assert res["forwarded"] is True and res["message_id"] == "90001" and res["content_type"] == "text"
        assert len(tr.calls) == 1
        call = tr.calls[0]
        assert call["method"] == "sendMessage" and call["path"] == "/S4"
        msg = call["decoded"][2]
        assert msg[2] == PEER2.encode()
        assert msg[10] == b"@Alice hello world"
        assert msg[15] == 0
        meta = {k.decode(): v.decode() for k, v in (msg.get(18) or {}).items()}
        assert "MENTION" not in meta
        assert meta["NOTIFICATION_DISABLED"] == "null"
        assert msg[21] == b"1001"          # relatedMessageId
        assert msg[22] == 0                # messageRelationType = FORWARD
        assert msg[24] == 1                # relatedMessageServiceCode = TALK
        # Saved to local DB
        assert backend.db.message_by_id(PEER2, "90001") is not None

        # 2. E2EE text forward
        acc2, backend2, client2, tr2 = _make_android_account(Path(d) / "e2ee", e2ee_peers=[PEER2])
        backend2.db.add_message(PEER, {
            "id": "1002", "from": PEER, "to": ME, "contentType": 0,
            "text": "secret note", "createdTime": "1700000000000", "contentMetadata": {},
        }, count_unread=False)

        res2 = acc2.forward_message(PEER, "1002", PEER2)
        assert res2["forwarded"] is True and res2["message_id"] == "90001"
        send_calls = [c for c in tr2.calls if c["method"] == "sendMessage"]
        assert len(send_calls) == 1 and send_calls[0]["path"] == "/S4"
        msg2 = send_calls[0]["decoded"][2]
        meta2 = {k.decode(): v.decode() for k, v in (msg2.get(18) or {}).items()}
        assert meta2["e2eeVersion"] == "2"
        assert len(msg2[20]) == 5          # encrypted chunks
        assert msg2[21] == b"1002"
        assert msg2[22] == 0
        assert msg2[24] == 1


def test_forward_sticker_square_and_platform_refusals():
    """Stickers, Square chats, and Chrome/Mac logins are refused with zero requests."""
    with tempfile.TemporaryDirectory() as d:
        acc, backend, _, tr = _make_android_account(Path(d))
        backend.db.add_message(PEER, {
            "id": "2001", "from": PEER, "to": ME, "contentType": 7,
            "text": None, "createdTime": "1700000000000",
            "contentMetadata": {"STKPKGID": "1", "STKID": "2", "STKVER": "1"},
        }, count_unread=False)

        _raises(ValueError, acc.forward_message, PEER, "2001", PEER2)
        _raises(ValueError, acc.forward_message, SQUARE, "2001", PEER2)
        _raises(ValueError, acc.forward_message, PEER, "2001", SQUARE)
        _raises(ValueError, acc.forward_message, PEER, "2001", THREAD)
        _raises(LookupError, acc.forward_message, PEER, "9999", PEER2)
        assert tr.calls == [] and tr.h2.calls == []

    # Non-Android platforms (Chrome / Mac)
    for plat in ("chrome", "mac"):
        class DummyBackend(Backend):
            platform = plat
            mid = ME
            profile = {}
        acc_other = Account(DummyBackend(), pacer=Pacer(enabled=False))
        _raises(NotImplementedError, acc_other.react, PEER, "100", "nice")
        _raises(NotImplementedError, acc_other.forward_message, PEER, "100", PEER2)


def test_forward_media_v1_copy():
    """V1 image, video (with duration), and file forward via /oa/r/talk/m/reqseq/copy.obs;
    no sendMessage RPC; 401 drops token and retries once."""
    with tempfile.TemporaryDirectory() as d:
        copy_resps = [
            FakeResp(401),                                      # first image attempt: 401 -> retry
            FakeResp(200, {"x-obs-oid": "70001"}),              # image retry succeeds
            FakeResp(200, {"x-obs-oid": "70002"}),              # video succeeds
            FakeResp(200, {"x-obs-oid": "70003"}),              # file succeeds
        ]
        acc, backend, _, tr = _make_android_account(Path(d), copy_responses=copy_resps)
        backend.db.add_message(PEER, {
            "id": "3001", "from": PEER, "to": ME, "contentType": 1,
            "createdTime": "1700000000000", "contentMetadata": {},
        }, count_unread=False)
        backend.db.add_message(PEER, {
            "id": "3002", "from": PEER, "to": ME, "contentType": 2,
            "createdTime": "1700000000001", "contentMetadata": {"DURATION": "12345"},
        }, count_unread=False)
        backend.db.add_message(PEER, {
            "id": "3003", "from": PEER, "to": ME, "contentType": 14,
            "createdTime": "1700000000002", "contentMetadata": {"FILE_NAME": "doc.pdf", "FILE_SIZE": "4096"},
        }, count_unread=False)

        r_img = acc.forward_message(PEER, "3001", PEER2)
        assert r_img["forwarded"] and r_img["message_id"] == "70001" and r_img["encrypted_media"] is False
        r_vid = acc.forward_message(PEER, "3002", PEER2)
        assert r_vid["forwarded"] and r_vid["message_id"] == "70002" and r_vid["content_type"] == "video"
        r_fil = acc.forward_message(PEER, "3003", PEER2)
        assert r_fil["forwarded"] and r_fil["message_id"] == "70003" and r_fil["content_type"] == "file"

        # No sendMessage calls for V1 copy
        assert [c for c in tr.calls if c["method"] == "sendMessage"] == []
        # 4 copy.obs calls (1 failed 401 + 3 succeeded)
        assert len(tr.h2.calls) == 4
        for idx, (src_oid, expected_type, expected_dur) in (
            (1, ("3001", "image", None)),
            (2, ("3002", "video", "12345")),
            (3, ("3003", "file", None)),
        ):
            c = tr.h2.calls[idx]
            assert c["path"] == "/oa/r/talk/m/reqseq/copy.obs"
            body = json.loads(c["body"])
            assert body["src"]["svcCode"] == "talk" and body["src"]["sid"] == "m"
            assert body["src"]["oid"] == src_oid
            dp = body["dst"]["relay"]["params"]
            assert dp["oid"] == "reqseq" and dp["tomid"] == PEER2 and dp["type"] == expected_type
            if expected_dur:
                assert dp["duration"] == expected_dur
            else:
                assert "duration" not in dp


def test_forward_media_v2_copy_and_cross_flow_refusal():
    """V2 image/video/file forward: determineMediaMessageFlow -> copy.obs (/oa/r/talk/emi|emv|emf/
    reqid-<uuid>/copy.obs with X-Talk-Meta = source server id) -> E2EE /S4 sendMessage with
    FORWARD relation (0). Cross-flow (V1->V2 or V2->V1) is refused before any copy.obs."""
    with tempfile.TemporaryDirectory() as d:
        km = base64.b64encode(b"\x11" * 32).decode()
        handlers = {
            "determineMediaMessageFlow": {1: {1: 2, 2: 2, 3: 2, 14: 2}, 2: 60000},
        }
        copy_resps = [
            FakeResp(200, {"x-obs-oid": "new_emi_oid"}),
            FakeResp(200, {"x-obs-oid": "new_emv_oid"}),
            FakeResp(200, {"x-obs-oid": "new_emf_oid"}),
        ]
        acc, backend, client, tr = _make_android_account(
            Path(d) / "v2", handlers=handlers, copy_responses=copy_resps, e2ee_peers=[PEER2]
        )
        backend.db.add_message(PEER, {
            "id": "4001", "from": PEER, "to": ME, "contentType": 1,
            "createdTime": "1700000000000",
            "contentMetadata": {"SID": "emi", "OID": "src_emi_oid", "ENC_KM": km, "FILE_SIZE": "1234",
                                "MEDIA_CONTENT_INFO": '{"category":"original"}'},
        }, count_unread=False)
        backend.db.add_message(PEER, {
            "id": "4002", "from": PEER, "to": ME, "contentType": 2,
            "createdTime": "1700000000001",
            "contentMetadata": {"SID": "emv", "OID": "src_emv_oid", "ENC_KM": km, "FILE_SIZE": "5678",
                                "DURATION": "9000"},
        }, count_unread=False)
        backend.db.add_message(PEER, {
            "id": "4003", "from": PEER, "to": ME, "contentType": 14,
            "createdTime": "1700000000002",
            "contentMetadata": {"SID": "emf", "OID": "src_emf_oid", "ENC_KM": km, "FILE_SIZE": "9999",
                                "FILE_NAME": "report.pdf"},
        }, count_unread=False)
        # Plain V1 image in an E2EE destination chat -> cross-flow must be refused!
        backend.db.add_message(PEER, {
            "id": "4004", "from": PEER, "to": ME, "contentType": 1,
            "createdTime": "1700000000003", "contentMetadata": {},
        }, count_unread=False)

        for msg_id, sid, src_oid, new_oid, ct in (
            ("4001", "emi", "src_emi_oid", "new_emi_oid", 1),
            ("4002", "emv", "src_emv_oid", "new_emv_oid", 2),
            ("4003", "emf", "src_emf_oid", "new_emf_oid", 14),
        ):
            r = acc.forward_message(PEER, msg_id, PEER2)
            assert r["forwarded"] is True and r["encrypted_media"] is True and r["message_id"] == "90001"
            copy_call = tr.h2.calls[-1]
            assert copy_call["path"].startswith(f"/oa/r/talk/{sid}/reqid-") and copy_call["path"].endswith("/copy.obs")
            body = json.loads(copy_call["body"])
            assert body["src"]["oid"] == src_oid and body["src"]["sid"] == sid
            assert body["dst"]["relay"]["params"]["dstSid"] == sid
            # X-Talk-Meta carries source server_message_id (h51.h.b / u41.a.a)
            from src.native.media import talk_meta
            talk_meta_hdr = dict(copy_call["headers"]).get("x-talk-meta")
            assert talk_meta_hdr == talk_meta(msg_id, "android")

            send_call = [c for c in tr.calls if c["method"] == "sendMessage"][-1]
            assert send_call["path"] == "/S4"
            msg = send_call["decoded"][2]
            assert msg[15] == ct
            meta = {k.decode(): v.decode() for k, v in (msg.get(18) or {}).items()}
            assert meta["OID"] == new_oid and meta["SID"] == sid and meta["e2eeVersion"] == "2"
            assert "ENC_KM" not in meta               # encrypted into chunks
            if ct == 14:
                assert "FILE_NAME" not in meta        # encrypted into chunks for File
            assert len(msg[20]) == 5
            assert msg[21] == msg_id.encode()         # relatedMessageId
            assert msg[22] == 0                       # FORWARD
            assert msg[24] == 1                       # TALK

        # Cross-flow: V1 source -> V2 destination refused before copy.obs
        h2_before = len(tr.h2.calls)
        _raises(LineError, acc.forward_message, PEER, "4004", PEER2)
        assert len(tr.h2.calls) == h2_before

        # Cross-flow: V2 source -> V1 destination refused before copy.obs
        acc_v1, backend_v1, _, tr_v1 = _make_android_account(Path(d) / "v1_dst")
        backend_v1.db.add_message(PEER, {
            "id": "5001", "from": PEER, "to": ME, "contentType": 1,
            "createdTime": "1700000000000",
            "contentMetadata": {"SID": "emi", "OID": "src_emi_oid", "ENC_KM": km},
        }, count_unread=False)
        _raises(LineError, acc_v1.forward_message, PEER, "5001", PEER2)
        assert tr_v1.h2.calls == [] and tr_v1.calls == []


def test_mcp_tools_registered():
    """Both MCP tools are registered with user-confirmation instructions in their docstrings."""
    from src.mcp import server as S
    for name in ("line_react", "line_forward_message"):
        fn = getattr(S, name)
        doc = (fn.__doc__ or "").lower()
        assert "confirm" in doc and "android" in doc and "square" in doc


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
