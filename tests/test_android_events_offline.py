"""Offline tests: the MCP server's background push stream on Android (src/android/events.py)."""
import _isolate  # noqa: F401
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.android import config, events, push as PU
from src.common import token_store

F = config.ANDROID_TABLET.tokens_file


class FakeDB:
    pending, rev = None, 0

    def full_sync(self):
        return self.pending

    def sync_state(self):
        return {"local_revision": self.rev}


def make(listen=None, token="tok"):
    started = []

    def default(check):
        started.append(1)
        while True:
            check()
            time.sleep(0.01)
    c = SimpleNamespace(device=config.ANDROID_TABLET, access_token=token, local_db=FakeDB(),
                        listen=lambda check: (listen or default)(check), adopt_saved_token=lambda: False)
    c.saved_state = lambda: "same" if token_store.load(F).get("auth_token") == c.access_token else "other"
    return events.EventsThread(c), started


def wait(cond, s=5):
    end = time.monotonic() + s
    while not cond():
        assert time.monotonic() < end, "timeout"
        time.sleep(0.01)


def test_one_stream_and_takeover():
    token_store.save({"auth_token": "tok", "mid": "u1"}, F)
    a, sa = make()
    b, sb = make()
    a.ensure(); a.ensure()
    wait(lambda: sa)
    b.ensure()
    assert b.state == "running in another process" and not sb and len(sa) == 1
    a.stop()
    assert a.state == "stopped"
    b.ensure()                                             # the other process takes over
    wait(lambda: sb)
    b.stop()
    a.ensure()                                             # a stopped one stays stopped
    assert len(sa) == 1


def test_stops_when_login_changes():
    token_store.save({"auth_token": "tok", "mid": "u1"}, F)
    a, sa = make()
    a.ensure()
    wait(lambda: sa)
    token_store.save({"auth_token": "other", "mid": "u1"}, F)
    wait(lambda: a.state == "stopped")
    assert a.fatal


def test_errors():
    def boom(exc):
        def f(check):
            raise exc
        return f
    gave_up = PU.PushError("gave up", io=True)
    gave_up.__cause__ = PU.PushError("HTTP 403", status=403)
    net = PU.PushError("gave up", io=True)
    net.__cause__ = OSError("down")
    for exc, fatal in ((gave_up, True), (net, False), (PU.FullSyncFailed({}), False),
                       (PU.FullSyncRequired({"categories": ["x"]}), True), (PU.ForcedLogout("x"), True)):
        a, _ = make(boom(exc))
        a.ensure()
        wait(lambda: a.state == "failed")
        a._thread.join(5)                                  # the lock is released after the state is set
        assert a.fatal is fatal, exc
        assert a.status()["error"]
        t = a._thread
        a.ensure()                                         # not before RESTART_SECONDS
        assert a._thread is t


def test_listener_check_ends_stream():
    class Conn:
        status, closed = 200, False
        def send(self, b): pass
        def recv(self, s): return None
        def close(self): self.closed = True
    conn, n = Conn(), []

    def check():
        n.append(1)
        if len(n) > 5:
            raise events.Stopped()
    lst = PU.PushListener.__new__(PU.PushListener)
    lst.client, lst.check, lst.connect = None, check, lambda u, h: conn
    lst.clock, lst.sleep, lst.ping_cycle, lst.recv_slice, lst.sent_syncs = time.monotonic, None, 200, 0.01, 0
    lst.sync_payload = lambda: b""
    old = PU.push_url, PU.push_headers
    PU.push_url = PU.push_headers = lambda c: ""
    try:
        lst.run(lambda e: None)
        raise AssertionError("not stopped")
    except events.Stopped:
        pass
    finally:
        PU.push_url, PU.push_headers = old
    assert conn.closed


def test_status():
    a, _ = make()
    db, done = a.client.local_db, {}
    a.client.local = SimpleNamespace(section=lambda n: done)
    assert a.status()["full_sync"] == "not started"
    db.pending = {"categories": ["contact", "message"], "next_local_revision": 9, "requested_at": 100}
    done.update(contact=150, message=50)                   # message: from an earlier full sync
    assert a.status()["remaining"] == ["message"]
    db.rev = 9                                             # finished; refused categories stay stored
    assert a.status()["full_sync"] == "done"


def test_tools_wait_for_the_first_sync():
    from src.account import Account
    from src.android.backend import AndroidBackend
    from src.mcp import server as S
    a, _ = make()
    db = a.client.local_db
    a.client.local = SimpleNamespace(section=lambda n: {"contact": 150})
    db.pending = {"categories": ["contact", "message"], "next_local_revision": 9, "requested_at": 100}
    a.state = "running"
    b = AndroidBackend.__new__(AndroidBackend)
    b._events = a
    sent = []
    acct = SimpleNamespace(b=b, translate=lambda e: e)
    real, S.account, old_acct, S._account = S.account, lambda: acct, S._account, acct
    real_send, real_who = Account.send_message, Account.whoami
    Account.send_message = lambda self, *x: sent.append(x) or {"sent": True}
    Account.whoami = lambda self: {"mid": "u1"}
    try:
        r = S.line_send_message("u2", "hi")
        assert "still running" in r["error"] and "left: message" in r["error"] and not sent, r
        assert "login_required" not in r
        assert S.line_whoami() == {"mid": "u1"}
        a.state = "failed"                                 # no sync is running: not blocked for ever
        assert S.line_send_message("u2", "hi") == {"sent": True}
        a.state = "running in another process"
        assert "error" in S.line_send_message("u2", "hi")
        a._waiting_since -= events.FIRST_SYNC_WAIT_SECONDS + 1
        assert S.line_send_message("u2", "hi") == {"sent": True}
        a._waiting_since, db.rev = 0.0, 5                  # a later full sync: sending goes on
        assert S.line_send_message("u2", "hi") == {"sent": True} and len(sent) == 3
    finally:
        S.account, S._account = real, old_acct
        Account.send_message, Account.whoami = real_send, real_who


def test_send_while_syncing_keeps_order():
    """The server's box was read before the send; the chat keeps the time of the sent message."""
    import os
    from src.android.local_db import AndroidLocalDB
    db = AndroidLocalDB(Path(os.environ["HOME"]) / "order.db", "u1")

    def m(i, frm, t):
        return {"id": str(i), "from": frm, "to": "u2", "text": "x", "contentType": 0, "createdTime": t}
    db.add_message("u2", m(10, "u2", 1000), count_unread=False)
    db.add_message("u2", m(20, "u1", 5000), count_unread=False)    # sent here during the sync
    db.add_message("u2", m(20, "u1", 5000), count_unread=False)    # and fetched again
    db.write_synced_chat("u2", 1, 10, 1000, False)
    db.write_synced_chat("u3", 1, 0, 3000, False)
    rows = db.chats()
    assert [r["chat_id"] for r in rows] == ["u2", "u3"] and rows[0]["last_created_time"] == 5000
    assert rows[0]["last_message_id"] == "20" and rows[0]["message_count"] == 2


def test_cache_note():
    from src.android.backend import AndroidBackend
    b = AndroidBackend.__new__(AndroidBackend)
    db = FakeDB()
    db.pending, db.rev = {"categories": ["multi_profile"], "next_local_revision": 5, "requested_at": 1}, 7
    b.c = SimpleNamespace(local_db=db)
    b._events = None
    info = b.cache_info()
    assert "switched off" not in info["source"] and info["local_revision"] == 7 and "sync" not in info
    b._events = events.EventsThread(SimpleNamespace(device=config.ANDROID_TABLET, local_db=db))
    assert b.cache_info()["sync"] == {"push": "not started", "full_sync": "done"}


def test_server_closed_stream_is_a_lost_connection():
    from h2.exceptions import StreamClosedError
    from src.android.h2pool import DuplexStream

    class Conn:
        def send(self, sid, data): raise StreamClosedError(sid)
    try:
        DuplexStream(Conn(), 1, 200).send(b"x")
        raise AssertionError("no error")
    except OSError as e:                                   # PushListener.run reconnects on OSError
        assert "StreamClosedError" in str(e)


def test_mcp_wiring():
    from src.mcp import server as S
    log = []
    backend = SimpleNamespace(ensure_events=lambda: log.append("ensure"), stop_events=lambda: log.append("stop"),
                              events_status=lambda: {"push": "running", "full_sync": "done"})
    S._account = SimpleNamespace(b=backend)
    S.account(); S.account()
    assert log == ["ensure", "ensure"]
    assert S.line_login_status()["sync"]["full_sync"] == "done"
    S._reset_session()
    assert log[-1] == "stop" and S._account is None
    S._account = SimpleNamespace(b=SimpleNamespace())      # Chrome / Mac: nothing
    S.account(); S._reset_session()
    assert "sync" not in S.line_login_status()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all android events offline tests passed")
