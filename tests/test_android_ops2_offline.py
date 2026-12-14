"""LINE for Android push operations, second set (src/android/push.py): FAILED_DELIVERY_MESSAGE 142
(kk8.w), FAILED_SEND_MESSAGE 54 (kk8.x + kk8.p4), FORCE_KEY_BACKUP_HEADER_VALIDATION 153
(kk8.y → qm3.o0.F), offline against a fake client."""
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.android import push as PU  # noqa: E402
from src.native.transport import NativeError  # noqa: E402
from test_android_ops_offline import GROUP, ME, PEER, ROOM, m, op, setup  # noqa: E402

PEER2 = "u" + "b" * 32


# ── 142 FAILED_DELIVERY_MESSAGE ──

def test_failed_delivery_replaces_own_message_with_failed_copy():
    """kk8.w: own message (sender me), resendable "1" → deleted, a FAILED copy with the
    FAILED_MESSAGE_* parameters and created time Date(2999, 12, 31); the chat's last message is
    recomputed from the remaining normal messages (the FAILED copy is not one). No request."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("10", PEER, ME, "hi", 100), count_unread=True)
        db.add_message(PEER, m("11", ME, PEER, "mine", 200), count_unread=False)
        ev = proc.apply([op(1, 142, PEER, "11", "1")])
        assert ev == [{"type": "message_failed", "chat_id": PEER, "message_id": "11", "resendable": False}]
        assert db.row("11") is None
        cp = db.row("failed:11")
        assert cp["status"] == "FAILED" and cp["from_mid"] == ME and cp["content"] == "mine"
        assert cp["created_time"] == PU.FAILED_COPY_CREATED_MS
        msg = db.message("failed:11")
        meta = msg["contentMetadata"]
        assert meta["FAILED_MESSAGE_ID"] == "11" and meta["FAILED_MESSAGE_RESENDABLE"] == "1"
        assert meta["FAILED_MESSAGE_CREATED_TIME_MILLIS"] == "200" and "OBSCOPY_ID" not in meta
        assert msg["_status"] == "FAILED" and msg["id"] is None
        chat = db.chat(PEER)
        assert chat["last_message_id"] == "10" and chat["last_message"] == "hi"
        assert c.calls == []
        assert db.messages(PEER)[0]["_status"] == "FAILED"          # sorted last in time (year 4900)


def test_failed_delivery_media_sets_obscopy_and_read_up():
    """Image (content type 1): OBSCOPY_ID = server id, OBSCOPY_FROM = LINE; when the deleted
    message was the chat's read_up it moves to the newest earlier message of someone else."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("10", PEER, ME, "a", 100), count_unread=True)
        img = {**m("12", ME, PEER, None, 300), "contentType": 1}
        db.add_message(PEER, img, count_unread=False)
        db.clear_unread(PEER, "12")
        proc.apply([op(1, 142, PEER, "12", "2")])
        meta = db.message("failed:12")["contentMetadata"]
        assert meta["OBSCOPY_ID"] == "12" and meta["OBSCOPY_FROM"] == "LINE"
        assert meta["FAILED_MESSAGE_RESENDABLE"] == "2"
        assert db.chat(PEER)["read_up"] == "10"


def test_failed_delivery_skips():
    """kk8.w skips: someone else's normal message (ne8.b.d(myMid)); type UNSENT (ne8.g.s.h0);
    content type not in nk8.f.c (HTML 4); CALL only with resendable "2"; resendable not 1 / 2;
    blank params; unknown message; a 1:1 chat with an UNREGISTERED or BUDDY contact; a group we are
    not a member of; a room without members. A chat with no chat row goes on."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("20", PEER, ME, "theirs", 100), count_unread=True)
        db.add_message(PEER, m("21", ME, PEER, "x", 110), count_unread=False)
        db.unsend_message("21", "UNSENT")
        db.add_message(PEER, {**m("22", ME, PEER, None, 120), "contentType": 4}, count_unread=False)
        db.add_message(PEER, {**m("23", ME, PEER, None, 130), "contentType": 6}, count_unread=False)
        proc.apply([op(1, 142, PEER, "20", "1"), op(2, 142, PEER, "21", "1"), op(3, 142, PEER, "22", "1"),
                    op(4, 142, PEER, "23", "1"), op(5, 142, PEER, "23", "3"), op(6, 142, " ", "23", "2"),
                    op(7, 142, PEER, "99", "2")])
        assert all(db.row(x) is not None for x in ("20", "21", "22", "23"))
        proc.apply([op(8, 142, PEER, "23", "2")])                   # CALL + resendable 2 → done
        assert db.row("23") is None and db.row("failed:23")["status"] == "FAILED"
        # chat checks
        db.add_message(PEER2, m("30", ME, PEER2, "y", 100), count_unread=False)
        c.local.put("unregistered", PEER2, True)
        proc.apply([op(9, 142, PEER2, "30", "1")])
        assert db.row("30") is not None
        c.local.put("unregistered", PEER2, None)
        c.local.put("contacts", PEER2, {"mid": PEER2, "capableBuddy": True})
        proc.apply([op(10, 142, PEER2, "30", "1")])
        assert db.row("30") is not None
        db.add_message(GROUP, m("40", ME, GROUP, "g", 100, to_type=2), count_unread=False)
        c.local.put("groups", GROUP, {"chatMid": GROUP, "_membership": "INVITED"})
        proc.apply([op(11, 142, GROUP, "40", "1")])
        assert db.row("40") is not None
        c.local.put("groups", GROUP, {"chatMid": GROUP, "_membership": "MEMBER"})
        proc.apply([op(12, 142, GROUP, "40", "1")])
        assert db.row("40") is None
        db.add_message(ROOM, m("50", ME, ROOM, "r", 100, to_type=1), count_unread=False)
        proc.apply([op(13, 142, ROOM, "50", "1")])
        assert db.row("50") is not None
        c.local.put("rooms", ROOM, {"mid": ROOM, "memberMids": [PEER]})
        proc.apply([op(14, 142, ROOM, "50", "1")])
        assert db.row("50") is None
        assert c.calls == []


# ── 54 FAILED_SEND_MESSAGE ──

def test_failed_send_needs_android_and_inflight_entry():
    """kk8.x: param1 must be ANDROID (any case); no send of this process in flight with that
    reqSeq → nothing (c(true)); the op 54 code is unrelated to the globalEvents id 54."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c._handle_e2ee_error = lambda code, to: (_ for _ in ()).throw(AssertionError("not called"))
        o = {**op(1, 54, "IOS", "82"), "reqSeq": 7}
        assert proc.apply([o]) == []
        o = {**op(2, 54, "android", "82"), "reqSeq": 7}
        assert proc.apply([o]) == [] and db.sync_state()["local_revision"] == 2


def test_failed_send_decides_inflight_send():
    """An op 54 that takes the in-flight entry first decides the outcome: lh8.c.c code handled by
    lh8.k.c → resend (with its force flag); otherwise FAILED. The send thread's answer is then not
    used (kk8.e4.y with d set). A second op for the same entry does nothing. An answer that came
    first keeps its result. An op 25 echo that takes the entry leaves the answer in force."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        seen = []

        def handle(code, to):
            seen.append((code, to))
            return True if code == 82 else None
        c._handle_e2ee_error = handle
        reg = PU.INFLIGHT_SENDS
        e = reg.register(ME, 11, PEER)
        ev = proc.apply([{**op(1, 54, "ANDROID", "82"), "reqSeq": 11}])
        assert ev[0]["resend"] is True and seen == [(82, PEER)]
        assert proc.apply([{**op(2, 54, "ANDROID", "82"), "reqSeq": 11}]) == []     # c() false
        assert reg.respond(ME, 11, e) == ("resend", True, 82) and reg.get(ME, 11) is None
        e = reg.register(ME, 12, PEER)
        proc.apply([{**op(3, 54, "ANDROID", "10"), "reqSeq": 12}])
        assert seen[-1] == (82, PEER) and reg.respond(ME, 12, e) == ("failed", None, 10)
        e = reg.register(ME, 13, PEER)
        assert reg.respond(ME, 13, e) is None and reg.get(ME, 13) is None        # answer first
        assert proc.apply([{**op(4, 54, "ANDROID", "82"), "reqSeq": 13}]) == []
        e = reg.register(ME, 14, PEER)
        proc.apply([{**op(5, 25, msg=m("90", ME, PEER, "t", 1)), "reqSeq": 14}])     # op 25 echo
        assert reg.respond(ME, 14, e) is None


def test_failed_send_concurrent_with_send_thread():
    """The send thread waits (≤ 20 s) for the op that took its entry."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c._handle_e2ee_error = lambda code, to: None
        reg = PU.INFLIGHT_SENDS
        e = reg.register(ME, 21, PEER)
        assert e.claim()                                  # the op took it …
        out = []
        t = threading.Thread(target=lambda: out.append(reg.respond(ME, 21, e, wait_s=5)))
        t.start()
        e.decision = ("failed", None, 91)
        e.decided.set()                                   # … and decides while the answer waits
        t.join(5)
        assert out == [("failed", None, 91)]


# ── 153 FORCE_KEY_BACKUP_HEADER_VALIDATION ──

class _E2EE:
    def __init__(self, keys):
        self._my_keys, self.own_key_dropped = keys, False


def test_lifetime_key_backup_request_and_success():
    """qm3.o0.F with no lifetime master key / blob / initial backup key: validateLifetimeKeyBackup
    {2 {1 -1, 3 [bd{1 f9{1 keyId}} per own key]}} on /LKBS4; success → the error flags cleared
    (b2), then master key null → has_master_key_conflict true (n())."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.e2ee = _E2EE({1234: b"k", 1300: b"k2"})
        c.answers["validateLifetimeKeyBackup"] = {1: []}
        proc.apply([op(1, 153)])
        req = [[12, 2, [[10, 1, -1], [15, 3, [12, [[[12, 1, [[10, 1, 1234]]]], [[12, 1, [[10, 1, 1300]]]]]]]]]]
        assert c.calls == [("validateLifetimeKeyBackup", req, "/LKBS4")]
        st = c.local.section("lifetimeE2eeKeyStore")
        assert st["has_master_key_conflict"] is True and st["has_no_backup_error"] is False
        assert st["has_key_backup_header_mismatch"] is False
        assert st["last_master_key_conflict_ignored_timestamp"] == -1
        c.e2ee.own_key_dropped = True
        assert PU.lifetime_key_backup_request(c) == [[12, 2, [[10, 1, -1], [15, 3, [12, []]]]]]


def test_lifetime_key_backup_errors_and_retries():
    """sm3.b0.K: E2EEKeyBackupException 4 / 9 / 10 → no retry, the matching flag; anything else →
    1 s, 2 s, 4 s and a fourth call, no flag."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        c.e2ee = _E2EE({1: b"k"})
        sleeps = []
        c.answers["validateLifetimeKeyBackup"] = NativeError("validateLifetimeKeyBackup", 10, declared=True)
        assert PU.validate_lifetime_key_backup(c, sleep=sleeps.append) == "validate lifetime key backup failed"
        assert len(c.calls) == 1 and sleeps == []
        assert c.local.section("lifetimeE2eeKeyStore") == {"has_key_backup_header_mismatch": True}
        c.calls.clear()
        c.answers["validateLifetimeKeyBackup"] = NativeError("validateLifetimeKeyBackup", 2, declared=True)
        PU.validate_lifetime_key_backup(c, sleep=sleeps.append)
        assert len(c.calls) == 4 and sleeps == [1, 2, 4]
        assert c.local.section("lifetimeE2eeKeyStore") == {"has_key_backup_header_mismatch": True}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all android op (second set) offline tests passed")
