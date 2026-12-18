"""LINE for Android push stream codecs, offline (no network): frames, session packet handling,
the sync request (TCompact) and LINE's 0x92 protocol (xk8.d) with hand-made test vectors.
AndroidClient.listen stays switched off (see src/android/push_codec.py, "Missing")."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.android import push_codec as P  # noqa: E402
from src.native import structs as ST  # noqa: E402

MID = "u0123456789abcdef0123456789abcdef"


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


# ── request / frames ──

def test_query_and_constants():
    assert P.subscription_mask() == 932 == 512 + 128 + 256 + 4 + 32
    assert P.push_query() == {"m": "932"} and P.PUSH_PATH == "/PUSH/1/subs"


def test_frames_encode():
    assert P.status() == bytes.fromhex("00030000001e")                 # foreground, 30 s
    assert P.status(False, 30) == bytes.fromhex("00030001001e")
    assert P.ping(P.ACK, 0x1234) == bytes.fromhex("0003010" "11234")
    assert P.ping(P.ACK_REQUIRED, 1) == bytes.fromhex("000301020001")
    assert P.sign_on_request(1, 8, b"abc") == bytes.fromhex("000902000108000003") + b"abc"
    assert P.push_ack(8, -2) == bytes.fromhex("000604010" "8fffffffe")
    raises(ValueError, P.encode_frame, 4, b"\0" * 65536)


def test_frame_reader_split_and_decode():
    stream = (P.encode_frame(3, struct.pack(">H", 0x0005) + b"part1")
              + P.encode_frame(3, struct.pack(">H", 0x8005) + b"-end")
              + P.encode_frame(9, b"unknown")
              + P.encode_frame(4, bytes([2, 6]) + struct.pack(">i", 77) + b'{"retry-after":5}'))
    r, frames = P.FrameReader(), []
    for i in range(0, len(stream), 3):                                  # arbitrary chunking
        frames += list(r.feed(stream[i:i + 3]))
    assert [t for t, _ in frames] == [3, 3, 9, 4] and not r.buf
    a, b = P.decode_packet(*frames[0]), P.decode_packet(*frames[1])
    assert a == {"type": "sign_on_response", "id": 5, "fin": False, "payload": b"part1"}
    assert b["fin"] and b["id"] == 5
    assert P.decode_packet(*frames[2]) is None
    push = P.decode_packet(*frames[3])
    assert push["push_type"] == P.ACK_REQUIRED and push["service"] == 6 and push["id"] == 77


def test_session_state():
    s = P.SessionState()
    rid, frame = s.request(8, b"x")
    assert rid == 1 and frame == P.sign_on_request(1, 8, b"x")
    assert s.request(8, b"y")[0] == 2
    # server ping → ACK, counts as ping activity
    out, ev = s.handle(1, bytes([2, 0, 9]))
    assert out == [P.ping(P.ACK, 9)] and ev == [] and s.ping_activity == 1
    # SignOnResponse parts for id 1 are concatenated, delivered on fin, id released
    s.handle(3, struct.pack(">H", 1) + b"ab")
    out, ev = s.handle(3, struct.pack(">H", 0x8001) + b"cd")
    assert ev == [("sign_on", 1, b"abcd")] and 1 not in s.sign_on.used
    # push ACK_REQUIRED for a registered service → ACK; unknown service → nothing, no ACK
    out, ev = s.handle(4, bytes([2, 8]) + struct.pack(">i", 5) + b"zz")
    assert out == [P.push_ack(8, 5)] and ev == [("push", 8, b"zz")]
    out, ev = s.handle(4, bytes([2, 7]) + struct.pack(">i", 5) + b"zz")
    assert out == [] and ev == []
    out, ev = s.handle(4, bytes([0, 6]) + struct.pack(">i", 1) + b'{"retry-after":12}')
    assert out == [] and ev == [("push", 6, b'{"retry-after":12}'), ("retry_after", 12)]
    assert P.control_retry_after(b'{"retry-after":-1}') is None and P.control_retry_after(b"x") is None
    # client ping id pool, ACK releases it
    pid, frame = s.client_ping()
    assert pid == 1 and frame == P.ping(P.ACK_REQUIRED, 1)
    out, ev = s.handle(1, bytes([1, 0, 1]))
    assert ev == [("ping_ack", 1)] and not s.pings.used
    # at most 5 SignOn requests at a time (2 is still open)
    for _ in range(4):
        s.request(8, b"")
    raises(IOError, s.request, 8, b"")


def test_id_pool_wraps():
    pool = P.IdPool(1, 3)
    assert [pool.take(), pool.take(), pool.take()] == [1, 2, 3]
    pool.release(2)
    assert pool.take() == 2                                             # next after 3 wraps to 1 (used) → 2


# ── sync request ──

def test_sync_request_bytes():
    # 0x82 0x21 seqid 1, "sync", field 1 struct: 1 i64 0, 2 i32 100, 3 i64 0, 4 i64 0, 6 empty map
    assert P.sync_request(0, 0, 0) == bytes.fromhex("8221010473796e63" "1c" "1600" "15c801" "1600" "1600" "2b00"
                                                   "00" "00")
    # with fullSyncRequestReason 1 (INITIALIZATION) and one partial full sync entry {2: 3}
    assert P.sync_request(5, 7, 9, 1, {2: 3}) == bytes.fromhex(
        "8221010473796e63" "1c" "160a" "15c801" "160e" "1612" "1502" "1b01560406" "00" "00")


# ── 0x92 ──

# Hand-assembled message (not produced by XkWriter): REPLY, seqid 1, struct {0: struct {
#   1 i64 5, 2 dictionary string MID, 3 numeric string "12345", 4 string "hi", 5 bool true, 6 i32 -3}}
#   type stream 1101 00 100 111 10100 1011 01 (+0) = d2 7a 5a; masks 0x01 (outer), 0x7e (inner)
VECTOR_1 = (bytes([0x92, 0x41, 0x01, 0x03, 0xD2, 0x7A, 0x5A, 0x01, 0x75])
            + bytes.fromhex("0123456789abcdef0123456789abcdef")
            + bytes.fromhex("017e" "0a" "00" "f2c001" "026869" "01" "05"))


def test_huffman_table():
    leaves = {tuple(bits): t for t, bits in P._CODES.items()}
    assert leaves[(0, 1)] == 8 and leaves[(0, 0)] == 10 and leaves[(1, 0, 0)] == 17
    assert leaves[(1, 0, 1, 0, 0)] == 11 and leaves[(1, 1, 1)] == 16 and leaves[(1, 0, 1, 0, 1, 0, 0, 0)] == 4
    # prefix-free and complete: every 8-bit path reaches a leaf
    for n in range(256):
        node, hit = 0, False
        for i in range(8):
            node = node * 2 + (2 if n & (0x80 >> i) else 1)
            if P._LEAF[node]:
                hit = True
                break
        assert hit


def test_decode_vector_1():
    mtype, seqid, res = P.decode_message(VECTOR_1)
    assert (mtype, seqid) == (2, 1)
    assert res == {0: {1: 5, 2: MID, 3: "12345", 4: b"hi", 5: True, 6: -3}}
    fields = [(0, 12, [(1, 10, 5), (2, 11, MID), (3, 11, "12345"), (4, 11, "hi"), (5, 2, True), (6, 8, -3)])]
    assert P.encode_message(2, 1, fields) == VECTOR_1                   # writer mirror agrees


def test_decode_vector_zero_i64_and_numeric_deltas():
    # struct {1 i64 0 (left out by the writer), 2 list<struct{1 string}> with numeric strings
    #         "100", "250" (deltas 100, 150 in one message), 3 i16 -2, 4 map<i32,i64> {1: 0}}
    # types: list 1100 | i16 1010111 | map 1010110 | inner: numeric 111, numeric 111
    # (list elements are written in field order, so the inner struct types come after "list")
    fields = [(1, 10, 0), (2, 15, (12, [[(1, 11, "100")], [(1, 11, "250")]])), (3, 6, -2),
              (4, 13, (8, 10, {1: 0}))]
    enc = P.encode_message(2, 1, fields)
    bits = "1100" + "111" + "111" + "1010111" + "1010110"
    nbytes = (len(bits) + 7) // 8
    packed = int(bits.ljust(nbytes * 8, "0"), 2).to_bytes(nbytes, "big")
    want = (bytes([0x92, 0x41, 0x01, nbytes]) + packed + b"\x00"
            + bytes([0x1C])                                             # outer mask: fields 2, 3, 4
            + bytes([0x2C])                                             # list: 2 x struct (12)
            + bytes([0x02]) + bytes([0xC8, 0x01])                       # mask {1}, zigzag(100)
            + bytes([0x02]) + bytes([0xAC, 0x02])                       # mask {1}, zigzag(150)
            + bytes([0x03])                                             # i16 -2
            + bytes([0x01, 0x56, 0x02, 0x00]))                          # map size 1, i32/i64, 1 → 0
    assert enc == want
    _, _, res = P.decode_message(enc)
    assert res == {2: [{1: "100"}, {1: "250"}], 3: -2, 4: {1: 0}}       # field 1 (0) absent


def test_decode_set_double_byte_long_list_and_nested_masks():
    items = list(range(20))                                             # size 15+ → varint size
    fields = [(1, 12, [(1, 12, [(2, 3, -1)])]), (2, 4, 1.5), (3, 14, (11, [b"a", b"b"])),
              (5, 15, (8, items)), (7, 11, ""), (9, 11, "0123"), (10, 11, "1" * 19)]
    enc = P.encode_message(2, 1, fields)
    _, _, res = P.decode_message(enc)
    assert res == {1: {1: {2: -1}}, 2: 1.5, 3: [b"a", b"b"], 5: items, 7: b"", 9: b"0123", 10: b"1" * 19}


def test_java_int_shift_masks():
    assert P._jbit(31) == 0xFFFFFFFF80000000 and P._jbit(33) == 2 and P._jbit(0) == 1


def test_errors():
    raises(P.XkDecodeError, P.decode_message, b"\x82\x41\x01")          # TCompact, not 0x92
    raises(P.XkDecodeError, P.decode_message, b"\x92\x42\x01")          # version 2
    raises(P.XkDecodeError, P.decode_message, VECTOR_1[:-3])            # truncated


def _sync_reply(result_fields, seqid=1, mtype=2):
    return P.encode_message(mtype, seqid, result_fields)


def test_decode_sync_result_operations():
    msg = [(1, 11, MID), (4, 11, "1717000000000123")]
    op = [(1, 10, 1001), (2, 10, 1717000000000), (3, 8, 26), (4, 8, 0),
          (10, 11, MID), (20, 12, msg)]
    resp = [(1, 12, [(1, 15, (12, [op])), (2, 2, False), (3, 12, [(2, 10, 55)]), (4, 12, [(2, 10, 66)])])]
    data = _sync_reply([(0, 12, resp)])
    raw = P.decode_sync_result(data)
    sr = ST.struct(raw, "SyncResponse")
    ops = sr["operationResponse"]["operations"]
    assert ops[0]["revision"] == 1001 and ops[0]["type"] == 26 and ops[0]["param1"] == MID
    assert ops[0]["message"]["id"] == "1717000000000123" and ops[0]["message"]["from"] == MID
    assert sr["operationResponse"]["hasMoreOps"] is False
    assert raw[1][3] == {2: 55} and raw[1][4] == {2: 66}
    # fullSyncResponse
    raw = P.decode_sync_result(_sync_reply([(0, 12, [(2, 12, [(1, 14, (8, [1])), (2, 10, 5000)])])]))
    assert ST.struct(raw, "SyncResponse")["fullSyncResponse"] == {"reasons": [1], "nextRevision": 5000}


def test_decode_sync_result_failures():
    e = raises(P.SyncError, P.decode_sync_result, _sync_reply([(1, 12, [(1, 8, 119), (2, 11, "refresh")])]))
    assert e.kind == "TalkException" and e.code == 119 and e.message == "refresh"
    e = raises(P.SyncError, P.decode_sync_result, _sync_reply([(1, 11, "boom"), (2, 8, 6)], mtype=3))
    assert e.kind == "TApplicationException" and e.code == 6 and e.message == "boom"
    e = raises(P.SyncError, P.decode_sync_result, _sync_reply([(0, 12, [])], seqid=2))
    assert e.kind == "out of sequence"
    raises(P.SyncError, P.decode_sync_result, _sync_reply([]))


def test_no_mac_event_calls():
    """No getLastOpRevision / /SYNC4 on Android: events only through listen() (the push stream)."""
    from src.android import client as AC
    for name in ("sync_once", "get_last_op_revision"):
        e = raises(NotImplementedError, getattr(AC.AndroidClient, name), object())
        assert "push stream" in str(e)


# ── the session / sync loop / operations (src/android/push.py, local_db.py), fake connection ──

import os  # noqa: E402
import struct as _st  # noqa: E402
import tempfile  # noqa: E402

from src.android import config as AC_CFG  # noqa: E402
from src.android import push as PU  # noqa: E402
from src.android.local_db import AndroidLocalDB, db_file  # noqa: E402
from src.android.local_store import AndroidLocalStore, local_file  # noqa: E402

ME = "u" + "0" * 32
PEER = "u" + "a" * 32
PEER2 = "u" + "b" * 32
GROUP = "c" + "1" * 32


class PushClient:
    """What push.py uses of AndroidClient."""

    def __init__(self, tmp):
        self.mid, self.access_token, self.e2ee = ME, "TOKEN", None
        self.device = AC_CFG.ANDROID_TABLET
        self.local = AndroidLocalStore(local_file(tmp / "android_tokens.json"), ME)
        self.calls = []

    known = None            # mids the fake server knows (None: all), as FRIEND unless in blocked
    blocked = ()

    def get_contacts_v3(self, mids, check_user_status_strictly=False, sync_reason=8):
        self.calls.append(("getContactsV3", tuple(mids), sync_reason))
        out = {}
        for m in mids:
            if self.known is not None and m not in self.known:
                continue
            e = {1: m, 2: 1, 3: {2: "Peer"}, 4: {1: {}}}
            if m in self.blocked:
                e[5] = {1: {}}
            out[m] = e
        return out

    def relation(self, method, request):
        self.calls.append((method, request))
        return {}

    def _forced_refresh(self):
        self.calls.append(("refresh",))
        self.access_token = "TOKEN2"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeConn:
    """The server side: answers each sync SignOnRequest with the next reply (bytes, or a callable
    building it from the request payload); ends the stream when none is left."""

    def __init__(self, replies, clock, status=200, before=b""):
        self.replies, self.clock, self.status = list(replies), clock, status
        self.inbox, self.sent, self.closed, self.requests = bytearray(before), [], False, []
        self.reader = P.FrameReader()

    def send(self, data):
        for ptype, payload in self.reader.feed(data):
            p = P.decode_packet(ptype, payload)
            self.sent.append(p)
            if p and p["type"] == "sign_on_request":
                assert p["service"] == 8
                self.requests.append(p["payload"])
                if self.replies:
                    r = self.replies.pop(0)
                    r = r(p["payload"]) if callable(r) else r
                    if r is not None:
                        half = len(r) // 2                 # two SignOnResponse parts
                        self.inbox += P.encode_frame(3, _st.pack(">H", p["id"]) + r[:half])
                        self.inbox += P.encode_frame(3, _st.pack(">H", p["id"] | 0x8000) + r[half:])

    def recv(self, timeout):
        if self.inbox:
            out = bytes(self.inbox)
            self.inbox.clear()
            return out
        if not self.replies:
            return b""
        self.clock.t += timeout or 1
        return None

    def close(self):
        self.closed = True


def _msg(mid_id, frm, to, text, t, ct=0):
    return [(1, 11, frm), (2, 11, to), (4, 11, mid_id), (5, 10, t), (10, 11, text), (15, 8, ct)]


def _op(rev, typ, msg=None, p1=None, p2=None):
    f = [(1, 10, rev), (2, 10, 1717000000000), (3, 8, typ)]
    if p1 is not None:
        f.append((10, 11, p1))
    if p2 is not None:
        f.append((11, 11, p2))
    if msg is not None:
        f.append((20, 12, msg))
    return f


def _ops_reply(ops, glob=None, ind=None):
    body = [(1, 15, (12, ops)), (2, 2, False)]
    if glob is not None:
        body.append((3, 12, [(2, 10, glob)]))
    if ind is not None:
        body.append((4, 12, [(2, 10, ind)]))
    return P.encode_message(2, 1, [(0, 12, [(1, 12, body)])])


def _listener(tmp, conns, clock=None):
    clock = clock or Clock()
    c = PushClient(tmp)
    db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
    it = iter(conns)
    seen = []

    def connect(url, headers):
        seen.append((url, headers))
        return next(it)
    sleeps = []
    lst = PU.PushListener(c, db, connect, sleep=sleeps.append, clock=clock)
    return c, db, lst, seen, sleeps


def test_push_url_headers_and_gate():
    from src.android import client as AC
    with tempfile.TemporaryDirectory() as d:
        c = PushClient(Path(d))
        assert PU.push_url(c) == "https://legy.line-apps.com/PUSH/1/subs?m=932"
        h = PU.push_headers(c)
        assert h["content-type"] == "application/octet-stream" and h["x-line-access"] == "TOKEN"
        assert h["x-lpv"] == "1" and h["x-line-application"].startswith("ANDROIDSECONDARY\t")
        assert "content-length" not in h and "accept" not in h
        assert list(h) == ["x-line-access", "user-agent", "x-line-application", "x-lal", "x-lpv", "content-type",
                           "accept-encoding"]                          # bb0.h$b, then BridgeInterceptor
        assert PU.ENABLED is True                                     # on: opens only in listen()
        PU.ENABLED = False
        try:
            e = raises(NotImplementedError, PU.run_listener, c, print)
            assert "switched off" in str(e)
            e = raises(NotImplementedError, AC.AndroidClient.listen, object())
        finally:
            PU.ENABLED = True


def test_push_session_operations_and_full_sync():
    """Status first, then sync; operations stored (unread, read mark), revisions as the app; the next
    sync carries them; a fullSyncResponse is stored (sh2.s) and stops the stream."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        clock = Clock()
        ops = [_op(10, 26, _msg("100", PEER, ME, "hi", 1700000000000)),
               _op(11, 26, _msg("101", PEER, ME, "again", 1700000000500)),
               _op(11, 26, _msg("999", PEER, ME, "old", 1700000000600)),          # revision ≤ local: skipped
               _op(12, 25, _msg("102", ME, PEER, "mine", 1700000000700)),
               _op(13, 99),                                                     # not handled: revision only
               _op(14, 26, _msg("200", PEER2, GROUP, "group", 1700000000800))]
        first = _ops_reply(ops, glob=55, ind=66)
        second = _ops_reply([_op(15, 40, p1=PEER, p2="101")])
        full = P.encode_message(2, 1, [(0, 12, [(2, 12, [(1, 14, (8, [1, 4])), (2, 10, 5000)])])])
        ping = P.ping(P.ACK_REQUIRED, 9) + P.encode_frame(4, bytes([2, 3]) + _st.pack(">i", 5))
        conn = FakeConn([first, second, full], clock, before=ping)
        c, db, lst, seen, _ = _listener(tmp, [conn], clock)
        ran = []

        def stub_full_sync():                     # the executor itself: test_full_sync_*
            ran.append(db.full_sync())
            raise PU.FullSyncRequired(db.full_sync())
        lst.run_full_sync = stub_full_sync
        events = []
        e = raises(PU.FullSyncRequired, lst.run_session, events.append)
        assert conn.closed and conn.sent[0] == {"type": "status", "foreground": True, "ping_interval": 30}
        assert {"type": "ping", "ping_type": P.ACK, "id": 9} in conn.sent               # ping ACK
        assert any(p["type"] == "push" and p["push_type"] == P.ACK and p["id"] == 5 for p in conn.sent)
        assert conn.requests[0] == P.sync_request(0, 0, 0, None, {})
        assert conn.requests[1] == P.sync_request(14, 55, 66, None, {})
        assert conn.requests[2] == P.sync_request(15, 55, 66, None, {})
        assert [(x["type"], x["chat_id"]) for x in events] == [("message", PEER), ("message", PEER),
                                                               ("message", PEER), ("message", GROUP),
                                                               ("read", PEER)]
        peer = db.chat(PEER)
        assert peer["message_count"] == 2 and peer["read_message_count"] == 2 and peer["read_up"] == "101"
        assert peer["last_message"] == "mine" and peer["last_from_mid"] == ME and peer["type"] == 1
        assert db.message("999") is None and db.chat(GROUP)["message_count"] == 1 and db.chat(GROUP)["type"] == 3
        # sender contacts: local first, getContactsV3 syncReason 3 once per unknown user
        assert c.calls == [("getContactsV3", (PEER,), 3), ("getContactsV3", (PEER2,), 3)]
        assert db.sync_state()["local_revision"] == 15
        fs = db.full_sync()
        assert fs["next_local_revision"] == 5000 and fs["trigger_reasons"] == ["revision_gap_client", "revision_hole"]
        assert len(fs["categories"]) == 18 and fs["categories"][0] == "profile" and fs["categories"][6] == "message"
        assert e.info["next_local_revision"] == 5000 and len(ran) == 1 and "profile" in str(e)
        # a stored full sync blocks the next session before anything is sent (sh2.e.b runs it first)
        conn2 = FakeConn([first], clock)
        lst.connect = lambda url, headers: conn2
        raises(PU.FullSyncRequired, lst.run_session, events.append)
        assert conn2.requests == []
        # the same operations again change nothing
        db.save_full_sync(0, [], [])
        n = db.chat(PEER)["message_count"]
        lst.handle_sync(first)
        assert db.chat(PEER)["message_count"] == n


def test_push_request_reason_partial_and_errors():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c, db, lst, _, _ = _listener(tmp, [])
        lst.run_full_sync = lambda: (_ for _ in ()).throw(PU.FullSyncRequired(db.full_sync()))
        db.update_sync_state(local_revision=7, initial_full_sync_prepared=True, last_partial_full_syncs={7: 70})
        assert lst.sync_payload() == P.sync_request(7, 0, 0, 1, {7: 70})
        assert db.sync_state()["last_partial_full_syncs"] == {}                  # cleared after the call
        db.update_sync_state(initial_full_sync_prepared=False, other_full_sync_requested=True)
        assert lst.sync_payload() == P.sync_request(7, 0, 0, 0, {})
        part = P.encode_message(2, 1, [(0, 12, [(3, 12, [(1, 13, (8, 10, {7: 3, 4: 2}))])])])
        e = raises(PU.FullSyncRequired, lst.handle_sync, part)
        assert db.full_sync()["categories"] == ["contact", "message", "announcement", "chat_room_bgm", "read_count"]
        assert db.full_sync()["next_local_revision"] == 7
        db.save_full_sync(0, [], [])
        only_conf = P.encode_message(2, 1, [(0, 12, [(3, 12, [(1, 13, (8, 10, {3: 1, 6: 2}))])])])
        assert lst.handle_sync(only_conf) == [] and db.full_sync()["categories"] == []   # gk8.c: null
        err = P.encode_message(2, 1, [(1, 12, [(1, 8, 119), (2, 11, "refresh")])])
        e = raises(P.SyncError, lst.handle_sync, err)
        assert e.code == 119


def test_push_pings_retry_after_and_reconnects():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        clock = Clock()

        class Silent(FakeConn):
            def recv(self, timeout):
                self.clock.t += 10
                return None
        conn = Silent([None, None], clock)
        c, db, lst, seen, sleeps = _listener(tmp, [conn], clock)
        e = raises(PU.PushError, lst.run_session, print)
        pings = [p for p in conn.sent if p["type"] == "ping"]
        assert len(pings) == 1 and pings[0]["ping_type"] == P.ACK_REQUIRED and "ACK" in str(e)
        # service 6 retry-after → close, reconnect after it
        ra = P.encode_frame(4, bytes([0, 6]) + _st.pack(">i", 1) + b'{"retry-after": 7}')
        conn = FakeConn([None], clock, before=ra)
        lst.connect = lambda url, headers: conn
        assert lst.run_session(print) == 7.0 and conn.closed
        # 119 → refresh, reconnect at once; HTTP errors: 1.5 s, then give up after max_reconnects
        err = P.encode_message(2, 1, [(1, 12, [(1, 8, 119), (2, 11, "x")])])
        conns = iter([FakeConn([err], clock), FakeConn([], clock, status=403), FakeConn([], clock, status=403)])
        lst.connect = lambda url, headers: next(conns)
        raises(PU.PushError, lst.run, print, max_reconnects=2)
        assert ("refresh",) in c.calls and sleeps == [1.5]


def test_local_db_file_and_logout():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        path = db_file(tmp / "android_tokens.json")
        assert path.name == "android_local.db"
        a, b = AndroidLocalDB(path, ME), AndroidLocalDB(path, PEER)
        assert a.add_message(PEER, {"id": "1", "from": PEER, "to": ME, "createdTime": 5, "chunks": [b"\x01"]},
                             count_unread=True)
        assert not a.add_message(PEER, {"id": "1", "from": PEER, "to": ME, "createdTime": 5}, count_unread=True)
        assert a.message("1")["chunks"] == [b"\x01"] and a.chat(PEER)["message_count"] == 1
        if sys.platform != "win32":
            assert os.stat(path).st_mode & 0o777 == 0o600
        b.update_sync_state(local_revision=3)
        assert a.forget() and path.exists() and a.chats() == [] and b.sync_state()["local_revision"] == 3
        assert b.forget() and not path.exists()


def test_unread_call_and_unsent_rules():
    """ke8.z: calls with RESULT NORMAL, or INFO without GC_EVT_TYPE I / S, are not counted; UNSENT
    messages neither count nor become the last message."""
    call = lambda meta: {"contentType": 6, "contentMetadata": meta}       # noqa: E731
    assert PU.counts_as_unread({"contentType": 0}) and PU.counts_as_unread(call({"RESULT": "CANCELED"}))
    assert not PU.counts_as_unread(call({"RESULT": "NORMAL"})) and not PU.counts_as_unread(call({"voipResult": "NORMAL"}))
    assert not PU.counts_as_unread(call({"RESULT": "INFO", "GC_EVT_TYPE": "E"}))
    assert PU.counts_as_unread(call({"RESULT": "INFO", "GC_EVT_TYPE": "S"})) and PU.counts_as_unread(call({}))
    with tempfile.TemporaryDirectory() as d:
        c, db, lst, _, _ = _listener(Path(d), [])
        c.local.put_many("contacts", {PEER: {"mid": PEER}})
        unsent = _msg("300", PEER, ME, "x", 1700000000000) + [(18, 13, (11, 11, {"UNSENT": "1"}))]
        lst.ops.apply([dict(ST.struct({1: 1, 3: 26, 20: P.decode_message(P.encode_message(2, 1, [(0, 12, unsent)]))[2][0]},
                                      "Operation"))])
        row = db.chat(PEER)
        assert row["message_count"] == 0 and row["last_message"] is None and db.message("300")
        assert c.calls == []                                              # stored contact: no request


def test_full_sync_executor():
    """sh2.e: categories in order, a failure stops the rest and keeps the revision; success of all
    (degraded counts as not failed) sets the local revision to next_local_revision. A pending
    category that is not implemented → nothing is sent."""
    from src.android import fullsync as FS
    from src.native.transport import NativeError

    class C(PushClient):
        def __init__(self, tmp, fail=None):
            super().__init__(tmp)
            self.fail = fail

        def _do(self, name, *a):
            self.calls.append((name,) + a)
            if self.fail == name:
                raise NativeError(name, code=20, message="boom")

        def get_profile(self, sync_reason):
            self._do("getProfile", sync_reason)
            return {"mid": ME, "displayName": "Me2"}

        def call(self, method, params=None, **kw):
            self._do(method, params)
            return {1: True}

        def get_settings(self, sync_reason):
            self._do("getSettings", sync_reason)
            return {}

        def bulk_get_settings(self):
            self._do("bulkGetSetting")
            return {}
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = C(tmp)
        db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        db.save_full_sync(0, [], list(FS.FullSync.IMPLEMENTED))
        assert FS.MISSING == {} and set(FS.FullSync.IMPLEMENTED) | set(FS.FullSync.NOT_SYNCED) == set(FS.FULL_SYNC_CATEGORIES)
        assert not set(FS.FullSync.IMPLEMENTED) & set(FS.FullSync.NOT_SYNCED)
        db.save_full_sync(40, ["unknown"], ["scheduled_message", "settings", "profile", "extended_profile",
                                            "general_storage_settings", "premium_backup_status"])
        db.update_sync_state(initial_full_sync_prepared=True)
        out = FS.FullSync(c, db).run()
        # extended_profile / general_storage_settings: no MCP tool reads them, nothing sent, Success
        assert [x[0] for x in c.calls] == ["getProfile", "getSettings"]
        assert c.calls[0][1] == 4 and c.calls[1][1] == 4
        assert out["result"] == "success" and out["results"]["premium_backup_status"] == "degraded"
        assert out["results"]["extended_profile"] == out["results"]["general_storage_settings"] == "success"
        st = db.sync_state()
        assert st["local_revision"] == 40 and not st["initial_full_sync_prepared"]
        assert db.full_sync()["categories"] == ["scheduled_message", "premium_backup_status"]   # degraded stay
        assert c.local.profile()["displayName"] == "Me2"
        c2 = C(tmp, fail="getSettings")
        db.update_sync_state(local_revision=0)
        db.save_full_sync(50, [], ["profile", "extended_profile", "settings"])
        out = FS.FullSync(c2, db).run()
        assert out["result"] == "failure" and [x[0] for x in c2.calls] == ["getProfile", "getSettings"]
        assert db.sync_state()["local_revision"] == 0 and db.full_sync()["categories"] == ["settings"]


def test_receive_sender_second_sync():
    """kk8.c3: unknown sender → getContactsV3(3); still unknown (missing from the answer) → once
    more; a blocked sender of a 1:1 message → re-synced on every message; in a group not."""
    with tempfile.TemporaryDirectory() as d:
        c, db, lst, _, _ = _listener(Path(d), [])
        c.known = set()
        lst.ops._sender_contact(PEER, 0)
        assert c.calls == [("getContactsV3", (PEER,), 3), ("getContactsV3", (PEER,), 3)]
        assert c.local.section("unregistered") == {PEER: True}
        c.calls.clear()
        c.known, c.blocked = None, (PEER2,)
        lst.ops._sender_contact(PEER2, 0)
        assert c.local.section("contacts")[PEER2]["contactStatus"] == "BLOCKED" and len(c.calls) == 2
        c.calls.clear()
        lst.ops._sender_contact(PEER2, 2)                                   # group message: stored, no call
        assert c.calls == []
        lst.ops._sender_contact(PEER2, 0)
        assert len(c.calls) == 1


def test_full_sync_contact_category():
    """contact.q: FRIEND (user + bot ids), RECOMMENDATION, BLOCKED; ids ∪ local, getContactsV3(4) without
    self; no birthday calendar request."""
    from src.android import fullsync as FS
    with tempfile.TemporaryDirectory() as d:
        c = PushClient(Path(d))
        pages = {"getUserFriendIds": [{1: [PEER], 2: "T2"}, {1: [ME]}], "getBotFriendIds": [{1: []}],
                 "getUserRecommendIds": [{1: []}], "getUserBlockIds": [{1: [PEER2]}], "getBotBlockIds": [{}]}

        def relation(method, request):
            c.calls.append((method, request))
            return pages[method].pop(0) if method in pages else {}
        c.relation = relation
        c.local.put_many("contacts", {"u" + "9" * 32: {"mid": "u" + "9" * 32, "contactStatus": "FRIEND"}})
        c.blocked = (PEER2,)
        FS.FullSync(c, None).contact()
        names = [x[0] for x in c.calls]
        assert sorted(names[:3]) == ["getBotFriendIds", "getUserFriendIds", "getUserFriendIds"]
        uf = [x[1] for x in c.calls if x[0] == "getUserFriendIds"]
        assert uf == [[[8, 2, 0]], [[11, 1, "T2"], [8, 2, 0]]]
        assert c.calls[3] == ("getContactsV3", (PEER, "u" + "9" * 32), 4)               # self left out
        assert "getContactCalendarEvents" not in names
        assert names[4] == "getUserRecommendIds"
        assert c.calls[4][1] == [[8, 2, 0]] and ("getUserBlockIds", [[8, 2, 2]]) in c.calls
        assert c.calls[-1] == ("getContactsV3", (PEER2,), 4)                            # blocked
        assert c.local.section("contacts")[PEER2]["contactStatus"] == "BLOCKED"


class SyncClient(PushClient):
    """call() answers for the full-sync categories (raw field ids, as transport.call returns)."""

    def __init__(self, tmp):
        super().__init__(tmp)
        self.answers = {}
        self.local.save_profile({"mid": ME, "regionCode": "TW"})

        class St:
            flags = set()

            def flag(self, k):
                return k in self.flags
        self.state = St()

    def call(self, method, params=None, path=None, **kw):
        self.calls.append((method, params) if path is None else (method, params, path))
        a = self.answers.get(method)
        if isinstance(a, list):
            return a.pop(0) if a else None
        return a(params) if callable(a) else a


def test_full_sync_group_category():
    """xm3: Joined then Invited getAllChatMids, ∪ local, getChats(4); members' contacts: missing →
    getContactsV3, stored → getTargetProfiles; groups without us deleted; unreturned ones removed."""
    from src.android import fullsync as FS
    with tempfile.TemporaryDirectory() as d:
        c = SyncClient(Path(d))
        G2 = "c" + "2" * 32
        c.local.put("groups", G2, {"chatMid": G2, "_membership": "MEMBER"})
        c.local.put_many("contacts", {PEER2: {"mid": PEER2, "contactStatus": "FRIEND"}})
        c.answers["getAllChatMids"] = [{1: [GROUP]}, {2: []}]
        chat = {2: GROUP, 6: "G", 8: {1: {4: {ME: 1, PEER: 2, PEER2: 3}}}}
        c.answers["getChats"] = [{1: [chat]}]
        c.relation = lambda m, r: (c.calls.append((m, r)), {1: [{1: PEER2, 3: {2: "Two"}}]})[1]
        FS.FullSync(c, None).group()
        names = [x[0] for x in c.calls]
        assert names == ["getAllChatMids", "getChats", "getContactsV3", "getTargetProfiles", "getAllChatMids"]
        assert c.calls[0][1] == [[12, 1, [[2, 1, True], [2, 2, False]]], [8, 2, 4]]
        assert c.calls[1][1][0][2][0] == [15, 1, [11, [GROUP, G2]]] and c.calls[1][1][1] == [8, 2, 4]
        assert c.calls[2] == ("getContactsV3", (PEER,), 4)
        assert c.calls[3][1] == [[15, 1, [12, [[[11, 1, PEER2]]]]], [8, 2, 4]]
        groups = c.local.section("groups")
        assert groups[GROUP]["_membership"] == "MEMBER" and G2 not in groups
        assert c.local.section("contacts")[PEER2]["displayName"] == "Two"


def test_full_sync_message_category():
    """am3.i: getMessageBoxes paging; per box getPreviousMessagesV2WithRequest until an empty page,
    (MAX, MAX) then (deliveredTime, id − 1); chat rows: count, unread after lastSeen, archived."""
    from src.android import fullsync as FS
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = SyncClient(tmp)
        db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        db.update_sync_state(local_revision=77)
        c.local.put_many("contacts", {PEER: {"mid": PEER}})
        box = {1: PEER, 2: 0, 4: {1: 1700000000300, 2: 302}, 5: 300}
        hidden_room = {1: "r" + "3" * 32, 2: 1, 5: 0, 10: 5}
        c.answers["getMessageBoxes"] = [{1: [box, {1: "s1", 2: 3}], 2: True}, {1: [hidden_room], 2: False}]
        msgs = {PEER: [[{1: PEER, 2: ME, 4: str(i), 5: 1700000000000 + i, 6: 1700000000000 + i, 10: f"m{i}"}
                        for i in (302, 301, 300)], []], hidden_room[1]: [[]]}
        c.answers["getPreviousMessagesV2WithRequest"] = lambda p: msgs[p[0][2][0][2]].pop(0)
        c.answers["getRoomsV2"] = [[{1: hidden_room[1], 40: [PEER]}]]
        FS.FullSync(c, db).message()
        mb = [x for x in c.calls if x[0] == "getMessageBoxes"]
        assert mb[0][1] == [[12, 2, [[2, 3, True], [8, 4, 100], [2, 5, False], [8, 6, 0], [10, 8, 77]]], [8, 3, 4]]
        assert mb[1][1][0][2][0] == [11, 1, "s1"]                       # next page from the last box
        prev = [x[1] for x in c.calls if x[0] == "getPreviousMessagesV2WithRequest" and x[1][0][2][0][2] == PEER]
        assert prev[0][0][2][1] == [12, 2, [[10, 1, FS.LONG_MAX], [10, 2, FS.LONG_MAX]]]
        assert prev[1][0][2][1] == [12, 2, [[10, 1, 1700000000300], [10, 2, 299]]] and prev[0][1] == [8, 3, 4]
        assert prev[0][0][2][2:] == [[8, 3, 100], [10, 6, 77]]
        row = db.chat(PEER)
        assert row["message_count"] == 3 and row["read_message_count"] == 1 and row["read_up"] == "300"
        assert db.chat(hidden_room[1])["is_archived"] == 1 and ("getRoomsV2", [[15, 2, [11, [hidden_room[1]]]]]) in c.calls


def test_full_sync_premium_multiprofile_gcs():
    from src.android import fullsync as FS
    with tempfile.TemporaryDirectory() as d:
        c = SyncClient(Path(d))
        fs = FS.FullSync(c, None)
        assert fs.lyp_premium_user_status() == FS.DEGRADED and fs.multi_profile() == FS.DEGRADED and c.calls == []
        assert fs.gcs() is None and c.calls == []
        c.state.flags = {"function.premium.common.service", "function.premium.common.subprofile.enabled"}
        assert fs.lyp_premium_user_status() == FS.DEGRADED and fs.multi_profile() == FS.DEGRADED and c.calls == []


def test_receive_room_and_background_negotiation():
    """am3.d0: an unknown room → getRoomsV2 + members' contacts (3); h0.r: an encrypted message in a
    chat whose stored state is off → negotiation in the background; a plain one turns it off."""
    with tempfile.TemporaryDirectory() as d:
        c = SyncClient(Path(d))
        db = AndroidLocalDB(db_file(Path(d) / "android_tokens.json"), ME)
        room = "r" + "4" * 32
        c.answers["getRoomsV2"] = [[{1: room, 40: [PEER]}]]
        ops = PU.OperationProcessor(c, db)
        ops._unknown_room(room)
        assert [x[0] for x in c.calls] == ["getRoomsV2", "getContactsV3"] and c.calls[1][2] == 3
        c.calls.clear()
        ops._unknown_room(room)
        assert c.calls == []                                                  # chat row exists now

        class E:
            def __init__(self):
                self._negotiation, self.done = {}, []

            def negotiate(self, chat, force=False):
                self.done.append(chat)

            def mark_plain(self, chat):
                self._negotiation[chat] = None
        c.e2ee = E()
        f = PU.background_negotiation(c, {"from": PEER, "to": ME, "contentType": 0,
                                          "contentMetadata": {"e2eeVersion": "2"}})
        f.result(5)
        assert c.e2ee.done == [PEER]
        c.e2ee._negotiation[PEER] = {"allowedTypes": [0]}
        assert PU.background_negotiation(c, {"from": PEER, "to": ME, "contentType": 0, "contentMetadata": {}}) is None
        assert c.e2ee._negotiation[PEER] is None
        assert PU.background_negotiation(c, {"from": PEER, "to": ME, "contentMetadata": {"ORGCONTP": "1"}}) is None


def test_register_e2ee_publickey_wipes_tablet():
    """kk8.g3 on a secondary device: op 72 → forced logout and clearApplicationUserData; the
    revision is not processed further, the account's local files go."""
    import json
    from src.android import config as A
    from src.android.backend import AndroidPlatform
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        old = (A.TOKENS_FILE, A.E2EE_KEYS_FILE, A.CERT_FILE)
        A.TOKENS_FILE, A.E2EE_KEYS_FILE, A.CERT_FILE = (tmp / "android_tokens.json", tmp / "android_e2ee_keys.json",
                                                        tmp / "android_sqr_cert")
        try:
            A.TOKENS_FILE.write_text(json.dumps({"mid": ME}))
            A.E2EE_KEYS_FILE.write_text(json.dumps({ME: {"k": 1}, PEER: {"k": 2}}))
            c, db, lst, _, _ = _listener(tmp, [])
            db.add_message(PEER, {"id": "1", "from": PEER, "to": ME, "createdTime": 1}, count_unread=True)
            raises(PU.ForcedLogout, lst.ops.apply, [{"revision": 5, "type": 72}])
            removed = AndroidPlatform.wipe_local(ME)
            assert "token" in removed and "e2ee_keys" in removed and "local_db" in removed
            assert not A.TOKENS_FILE.exists() and json.loads(A.E2EE_KEYS_FILE.read_text()) == {PEER: {"k": 2}}
        finally:
            A.TOKENS_FILE, A.E2EE_KEYS_FILE, A.CERT_FILE = old


def test_tablet_own_key_codes():
    """lh8.k.c on a tablet: 83 → h0.a() and a no-op x(): no resend, later sends plain; 82 without
    our key → no resend; 99 with our key not current (nh8.a) → same."""
    from types import SimpleNamespace
    from src.android.client import AndroidClient
    from src.android.e2ee import OwnKeyMissing

    class E:
        own_key_dropped = False

        def drop_own_key(self):
            self.own_key_dropped = True

        def register_group_key(self, chat):
            raise OwnKeyMissing("server lists another own key")
    st = SimpleNamespace(e2ee_send_enabled=lambda: True, e2ee_enable=True, flag=lambda k: True)
    c = SimpleNamespace(e2ee=E(), state=st)
    h = AndroidClient._handle_e2ee_error
    assert h(c, 84, PEER) is True
    assert h(c, 83, PEER) is None and c.e2ee.own_key_dropped
    assert AndroidClient.e2ee_send_enabled(c) is False                  # later sends plain
    assert h(c, 82, PEER) is None
    c2 = SimpleNamespace(e2ee=E(), state=st)
    assert h(c2, 99, GROUP) is None and c2.e2ee.own_key_dropped


def test_bulk_shrink_and_resend_and_retry_limit():
    """wn3.j / impl.d3: first chunk INVALID_LENGTH + LIMIT (getChats) or ExcessiveRequestItemException
    max_size (getContactsV3, result field 4) → the whole list again at the new size, once, and the size
    is kept; a later chunk's failure is final. sh2.e.f: CriticalFailure counts, above
    function.sync.category_sync_max_retry_count (10) the category is skipped; degraded → skipped."""
    from src.android import fullsync as FS
    from src.native.transport import NativeError, unwrap_result
    try:
        unwrap_result("getChats", {1: {1: 6, 2: "too many", 3: {"LIMIT": "2"}}})
    except NativeError as e:
        limit_err = e
    assert limit_err.result_field == 1 and FS.talk_limit(limit_err) == 2
    try:
        unwrap_result("getContactsV3", {4: {1: 3, 2: "hint"}})
    except NativeError as e:
        size_err = e
    assert FS.relation_max_size(size_err) == 3 and FS.talk_limit(size_err) == -1

    class Cl:
        pass
    c = Cl()
    sent = []

    def call(chunk):
        sent.append(list(chunk))
        if len(chunk) > 2:
            raise limit_err
    FS.bulk_one_retry(c, "getChats", list("abcde"), call, FS.talk_limit)
    assert sent == [list("abcde"), ["a", "b"], ["c", "d"], ["e"]] and c._bulk_sizes == {"getChats": 2}
    sent.clear()
    FS.bulk_one_retry(c, "getChats", list("abc"), call, FS.talk_limit)       # kept size: no failure
    assert sent == [["a", "b"], ["c"]]

    def later_fails(chunk):
        if chunk[0] == "c":
            raise limit_err
    raises(NativeError, FS.bulk_one_retry, c, "getChats", list("abcd"), later_fails, FS.talk_limit)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        cl = SyncClient(tmp)
        cl.state.current = {FS.RETRY_LIMIT_KEY: "1"}
        db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        fs = FS.FullSync(cl, db)
        fs.read_count = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        fs.group = lambda: None
        db.save_full_sync(9, [], ["group", "read_count"])
        for i in range(2):
            assert fs.run()["result"] == "failure"
        assert db.full_sync()["progress"]["read_count"]["retry"] == 2
        out = fs.run()                                                   # 2 > 1: skipped
        assert out["results"]["read_count"] == "skipped" and out["result"] == "success"
        assert db.sync_state()["local_revision"] == 9


def test_okhttp_h2_bytes():
    """The push connection's first bytes as OkHttp 5.5.1 writes them (okhttp_h2.py): preface, SETTINGS
    {4: 16777216}, WINDOW_UPDATE 16711681, HEADERS with :path literal without indexing, the rest
    literal with indexing, Huffman only when shorter; checked with a stand-in socket and h2 as server."""
    import h2.config
    import h2.connection
    import h2.events
    import hpack
    from src.android import okhttp_h2 as OK
    assert OK.preface_settings().hex() == ("505249202a20485454502f322e300d0a0d0a534d0d0a0d0a"
                                           "000006040000000000" "000401000000")
    assert OK.window_update().hex() == "00000408000000000000ff0001"
    enc = OK.OkHttpHpackEncoder()
    block = enc.encode([(":method", "POST"), (":path", "/PUSH/1/subs?m=932"), (":scheme", "https"),
                        ("x-lpv", "1"), ("accept-encoding", "gzip"), ("x-lpv", "1")])
    assert block[0] == 0x83 and block[1] == 0x04 and block[-1] == 0xbf          # POST indexed, :path 0x04, dynamic 63
    assert block[2 + 1 + (block[2] & 0x7f)] == 0x87                              # :scheme https indexed
    assert hpack.Decoder().decode(block)[3] == ("x-lpv", "1")
    raw = OK.OkHttpHpackEncoder()
    out = bytearray()
    raw._str(out, b"\x00\x01")                                                   # Huffman longer → raw
    assert bytes(out) == b"\x02\x00\x01"
    enc2 = OK.OkHttpHpackEncoder()
    enc2.header_table_size = 1024
    assert enc2.encode([(":method", "POST")]) == bytes([0x3f, 0xe1, 0x07, 0x83])   # size update first

    server = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False))
    server.initiate_connection()

    class Sock:
        def __init__(self):
            self.sent, self.inbox = bytearray(), bytearray(server.data_to_send())

        def selected_alpn_protocol(self):
            return "h2"

        def settimeout(self, t):
            pass

        def sendall(self, data):
            self.sent += data
            for ev in server.receive_data(bytes(data)):
                if isinstance(ev, h2.events.RequestReceived):
                    self.request = ev.headers
                    server.send_headers(ev.stream_id, [(":status", "200")])
                    server.send_data(ev.stream_id, P.ping(P.ACK_REQUIRED, 3))
            self.inbox += server.data_to_send()

        def recv(self, n):
            out = bytes(self.inbox[:n])
            del self.inbox[:n]
            return out

        def close(self):
            pass
    sock = Sock()
    with tempfile.TemporaryDirectory() as d:
        c = PushClient(Path(d))
        conn = PU.H2PushConnection(PU.push_url(c), PU.push_headers(c), sock=sock)
    assert conn.status == 200
    sent = bytes(sock.sent)
    assert sent.startswith(OK.preface_settings() + OK.window_update())
    names = [k.decode() if isinstance(k, bytes) else k for k, _ in sock.request]
    assert names == [":method", ":path", ":authority", ":scheme", "x-line-access", "user-agent",
                     "x-line-application", "x-lal", "x-lpv", "content-type", "accept-encoding"]
    assert conn.recv(0.1) == P.ping(P.ACK_REQUIRED, 3)
    conn.send(P.ping(P.ACK, 3))
    conn.close()


def _h2_server(sock, log):
    """A local HTTP/2 server on one end of a socketpair (no network): /S4 answers gzip "ok",
    /PUSH/1/subs answers 200 and echoes every DATA frame back."""
    import gzip as _gz
    import h2.config
    import h2.connection
    import h2.events
    srv = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding="utf-8"))
    srv.initiate_connection()
    sock.sendall(srv.data_to_send())
    raw = bytearray()
    while True:
        try:
            data = sock.recv(65535)
        except OSError:
            return
        if not data:
            return
        raw += data
        log["raw"] = bytes(raw)
        for ev in srv.receive_data(data):
            if isinstance(ev, h2.events.RequestReceived):
                log.setdefault("requests", []).append((ev.stream_id, ev.headers))
                if dict(ev.headers)[":path"].startswith("/PUSH"):
                    srv.send_headers(ev.stream_id, [(":status", "200")])
            elif isinstance(ev, h2.events.DataReceived):
                srv.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                path = dict(dict(log["requests"])[ev.stream_id])[":path"]
                if path.startswith("/PUSH"):
                    srv.send_data(ev.stream_id, ev.data)
            elif isinstance(ev, h2.events.StreamEnded):
                path = dict(dict(log["requests"])[ev.stream_id])[":path"]
                if not path.startswith("/PUSH"):
                    srv.send_headers(ev.stream_id, [(":status", "200"), ("content-encoding", "gzip")])
                    srv.send_data(ev.stream_id, _gz.compress(b"ok"), end_stream=True)
        out = srv.data_to_send()
        if out:
            try:
                sock.sendall(out)
            except OSError:
                return


def test_shared_h2_connection():
    """Transport calls and the push stream share one HTTP/2 connection (h2pool, as the app's single
    OkHttpClient): one preface, streams 1 / 3 / 5, OkHttp header order, gzip un-done."""
    import socket as _socket
    import threading
    from src.android import h2pool as HP
    from src.android import okhttp_h2 as OK
    a, b = _socket.socketpair()
    log = {}
    threading.Thread(target=_h2_server, args=(b, log), daemon=True).start()
    made = []

    def connect(host, port):
        made.append((host, port))
        return HP.H2Conn(host, port, sock=a)
    cl = HP.OkHttpH2Client(headers={"user-agent": "Line/26.19.0", "x-line-application": "APP", "x-lal": "zh-Hant_TW",
                                    "x-lpv": "1", "content-type": "application/x-thrift", "accept-encoding": "gzip"},
                           connect=connect)
    r = cl.post("https://legy.line-apps.com/S4", content=b"\x82\x21", headers={"x-line-access": "TOK"}, timeout=5)
    assert r.status_code == 200 and r.content == b"ok"
    duplex = cl.open_duplex("https://legy.line-apps.com/PUSH/1/subs?m=932",
                            {"x-line-access": "TOK", "user-agent": "Line/26.19.0", "x-line-application": "APP",
                             "x-lal": "zh-Hant_TW", "x-lpv": "1", "content-type": "application/octet-stream",
                             "accept-encoding": "gzip"})
    assert duplex.status == 200
    duplex.send(P.status())
    got = b""
    for _ in range(50):
        got += duplex.recv(0.1) or b""
        if got:
            break
    assert got == P.status()
    assert cl.post("https://legy.line-apps.com/S4", content=b"x", timeout=5).content == b"ok"
    assert made == [("legy.line-apps.com", 443)]                       # one connection for everything
    assert log["raw"].startswith(OK.preface_settings() + OK.window_update())
    reqs = log["requests"]
    assert [sid for sid, _ in reqs] == [1, 3, 5]
    names = [k for k, _ in reqs[0][1]]
    assert names == [":method", ":path", ":authority", ":scheme", "user-agent", "x-line-access", "x-line-application",
                     "x-lal", "x-lpv", "content-type", "content-length", "accept-encoding"]
    assert [k for k, _ in reqs[1][1]][4:6] == ["x-line-access", "user-agent"]          # push: h$e sets it first
    duplex.close()
    cl.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all android push offline tests passed")
