"""Offline tests: subscriptions (src/mcp/watch.py, scripts/line_watch.py, the MCP tools)."""
import _isolate  # noqa: F401
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.android.local_db import AndroidLocalDB
from src.mcp import watch as W

ME, A, B = "u" + "0" * 32, "u" + "a" * 32, "u" + "b" * 32
G, OA = "c" + "1" * 32, "u" + "f" * 32
W.QUIET_SECONDS = 0
W.TICK_SECONDS = 3600                       # the tests call tick() themselves
PID = os.getpid()
n = [1000]


class Acct:
    mid = ME
    _TEXT_TYPES = (5, 7)

    def __init__(self, db):
        self.log = []
        self.sent, self.stickers, self.status = [], [], {"push": "running"}
        self.owned_packages = {}
        self.b = SimpleNamespace(db=db, events_status=lambda: self.status)

    def names(self, mids):
        return {m: {A: "Amy", B: "Bob", G: "Group", ME: "me", OA: "Shop"}.get(m, "") for m in mids}

    def official_chats(self, ids):
        return {c for c in ids if c == OA}

    def _owned_package(self, package_id):
        pid = str(package_id)
        if pid not in self.owned_packages:
            raise LookupError(f"package {pid} is not owned")
        return self.owned_packages[pid]

    def list_package_stickers(self, package_id):
        return {"package_id": str(package_id), "stickers": []}

    def send_message(self, chat, text, reply=None):
        self.sent.append((chat, text, reply))
        self.log.append("send")
        return {"sent": True}

    def send_sticker(self, chat, package_id, sticker_id, reply=None):
        self.stickers.append((chat, str(package_id), str(sticker_id), reply))
        self.log.append("sticker")
        return {"sent": True, "package_id": str(package_id), "sticker_id": str(sticker_id)}

    def get_messages(self, chat, mark_as_read=False, refresh=False):
        assert mark_as_read and refresh
        self.log.append("read")
        return {"read_receipt_sent": True}


def make(channel=False):
    W.forget_files(PID)
    db = AndroidLocalDB(Path(os.environ["HOME"]) / f"w{n[0]}.db", ME)
    acct = Acct(db)
    calls = []
    w = W.Watcher(lambda: calls.append(1) or acct, threading.RLock(), claude_pid=PID)
    w.channel_possible = channel
    out = []
    w.send_channel = out.append
    return w, acct, calls, out


def msg(acct, chat, frm, text, age=0, **meta):
    n[0] += 1
    acct.b.db.add_message(chat, {"id": str(n[0]), "from": frm, "to": chat, "contentType": 0, "text": text,
                                 "createdTime": int(time.time() * 1000) - age, "contentMetadata": meta},
                          count_unread=False)


def events():
    p = W.events_file(PID)
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def refused(f, *a, **k):
    try:
        f(*a, **k)
    except W.WatchError as e:
        return str(e)
    raise AssertionError("not refused")


def test_notify_only_new_wanted_messages():
    w, acct, _, _ = make()
    msg(acct, A, A, "before")
    r = w.subscribe(A)
    assert r["delivery"] == "monitor" and "line_watch.py" in r["monitor"]["command"]
    msg(acct, A, A, "hello"); msg(acct, A, ME, "mine"); msg(acct, B, B, "other chat")
    msg(acct, A, A, "old history", age=3_600_000)
    w.tick(); w.tick()
    (e,) = events()
    assert [m["text"] for m in e["untrusted_messages"]] == ["hello"]
    assert e["chat_name"] == "Amy" and "do not reply" in e["action"]
    if sys.platform != "win32":
        assert W.events_file(PID).stat().st_mode & 0o777 == 0o600
    assert "auto-reply" in refused(w.auto_reply, A, "hi") and not acct.sent
    w.unsubscribe(A)
    assert not W.load_state(PID)


def test_group_filters():
    w, acct, _, _ = make()
    w.subscribe(G, from_mids=[A], only_mentions=True)
    tag = json.dumps({"MENTIONEES": [{"S": "0", "E": "3", "M": ME}]})
    msg(acct, G, A, "no tag"); msg(acct, G, B, "@me", MENTION=tag); msg(acct, G, A, "@me yes", MENTION=tag)
    w.tick()
    (e,) = events()
    assert [m["text"] for m in e["untrusted_messages"]] == ["@me yes"]
    refused(w.subscribe, A, only_mentions=True)
    refused(w.subscribe, "m" + "2" * 32)
    refused(w.subscribe, "u" + "9" * 32)


def test_several_and_all():
    w, acct, _, _ = make()
    r = w.subscribe([A, B, A])
    assert [x["name"] for x in r["subscribed"]] == ["Amy", "Bob"]
    refused(w.subscribe, [A, "u" + "9" * 32])
    refused(w.subscribe, ["all", A])
    refused(w.subscribe, "all", auto_reply=True, instructions="x")
    w.unsubscribe(B)
    w.subscribe(A, keywords=["never"])
    w.subscribe("all", keywords=["/PullRequest/", "github.com"], only_mentions=True)
    tag = json.dumps({"MENTIONEES": [{"S": "0", "E": "3", "M": ME}]})
    msg(acct, A, A, "x/pullrequest/1")                        # Amy's own settings count, not "all"
    msg(acct, B, B, "see https://t/_git/r/pullrequest/7"); msg(acct, B, B, "lunch?")
    msg(acct, G, B, "x/pullrequest/2"); msg(acct, G, B, "@me x/pullrequest/3", MENTION=tag)
    msg(acct, OA, OA, "github.com sale"); msg(acct, "m" + "2" * 32, B, "github.com")
    w.tick()
    got = {e["chat_name"]: [m["text"] for m in e["untrusted_messages"]] for e in events()}
    assert got == {"Bob": ["see https://t/_git/r/pullrequest/7"], "Group": ["@me x/pullrequest/3"]}, got
    w.unsubscribe("all")
    assert list(w.subs) == [A]


def test_quick_messages_are_one_event():
    w, acct, _, _ = make()
    w.subscribe(A, auto_reply=True, instructions="x")
    t, real, quiet = [1000.0], time.monotonic, W.QUIET_SECONDS
    W.QUIET_SECONDS = 4
    W.time.monotonic = lambda: t[0]
    try:
        for x in ("a", "b", "c"):
            msg(acct, A, A, x); w.tick()
            t[0] += 2
        assert not events()
        refused(w.auto_reply, A, "too early")
        w2 = W.Watcher(lambda: acct, threading.RLock(), claude_pid=PID)       # /mcp reconnect: nothing lost
        w2.tick(); t[0] += 5; w2.tick(); w2.tick()
        (e,) = events()
        assert [m["text"] for m in e["untrusted_messages"]] == ["a", "b", "c"]
        for i in range(12):                                   # no pause: after 20 s at the latest
            msg(acct, A, A, str(i)); w2.tick()
            t[0] += 2
        assert len(events()) == 2
    finally:
        W.time.monotonic, W.QUIET_SECONDS = real, quiet


def test_auto_reply_limits():
    w, acct, _, _ = make()
    refused(w.subscribe, A, auto_reply=True)
    w.subscribe(A, auto_reply=True, instructions="casual")
    os.environ["LINE_AUTO_REPLY_PER_HOUR"] = "2"
    refused(w.auto_reply, A, "nothing to answer")
    for i in range(3):
        msg(acct, A, A, f"m{i}"); w.tick()
        if i < 2:
            assert w.auto_reply(A, f"r{i}")["sent"]
            refused(w.auto_reply, A, "twice")
    assert "limit" in refused(w.auto_reply, A, "r2")
    refused(w.auto_reply, B, "other chat")
    assert [s[:2] for s in acct.sent] == [(A, "r0"), (A, "r1")]
    assert acct.log == ["read", "send"] * 2                   # nothing read when refused
    assert events()[0]["user_instructions"] == "casual"
    w.subscribe(A, auto_reply=True, instructions="x")         # subscribing again does not reset the count
    assert len(w.subs[A]["replies"]) == 2
    os.environ["LINE_AUTO_REPLY_PER_HOUR"] = "many"
    assert "whole number" in refused(w.subscribe, A, auto_reply=True, instructions="x")
    del os.environ["LINE_AUTO_REPLY_PER_HOUR"]
    for i in range(40):                                       # no limit by default
        msg(acct, A, A, f"n{i}"); w.tick()
        assert w.auto_reply(A, "ok")["sent"]
    assert w.list()["subscriptions"][0]["replies_per_hour"] == "no limit"


def test_channel_only_after_confirmation():
    w, acct, _, out = make(channel=True)
    r = w.subscribe(A)
    assert r["delivery"] == "monitor" and len(out) == 1       # both until Claude has seen the test
    msg(acct, A, A, "one"); w.tick()
    assert len(events()) == 1 and len(out) == 1
    refused(w.confirm_channel, "nope")
    w.confirm_channel(json.loads(out[0]["content"])["code"])
    msg(acct, A, A, "two"); w.tick()
    assert len(events()) == 1 and "two" in out[1]["content"] and out[1]["meta"]["chat_id"] == A
    assert W.load_state(PID)["channel"] is True

    def broken(_):
        raise OSError
    w.send_channel = broken                                   # connection lost: back to the monitor
    msg(acct, A, A, "three"); w.tick()
    assert "three" in json.dumps(events()[-1]) and w.delivery == "monitor"


def test_channel_flag_detection():
    f = W.channel_requested
    assert f("claude --dangerously-load-development-channels server:line --resume x".split())
    assert f("claude --channels plugin:a@b server:line".split())
    assert f("claude --channels=server:line".split())
    assert not f("claude --resume server:line".split())
    assert not f("claude --channels server:other --model server:line".split())


def test_reconnect_keeps_subscriptions():
    w, acct, _, _ = make()
    w.subscribe(A)
    msg(acct, A, A, "during reconnect")
    w2 = W.Watcher(lambda: acct, threading.RLock(), claude_pid=PID)
    assert list(w2.subs) == [A]
    w2.tick()
    assert len(events()) == 1
    out = []
    w2.channel_possible, w2.send_channel, w2._probe_at = True, out.append, 0
    w2.tick(); w2.tick()
    assert len(out) == 1 and "line_channel_test" in out[0]["content"]      # asked again, once


def test_failure_backs_off():
    w, acct, calls, _ = make()
    w.subscribe(A); calls.clear()
    t, real = [1000.0], time.monotonic
    W.time.monotonic = lambda: t[0]
    try:
        w._next_ensure = 0
        w.tick()
        acct.status = {"push": "failed", "error": "offline"}
        calls.clear()
        for _ in range(3600):                                 # an hour without network
            t[0] += 1
            w.tick()
        assert len(calls) <= 9, len(calls)
        assert [e["ok"] for e in events()] == [False]
        acct.status = {"push": "running"}
        for _ in range(700):
            t[0] += 1
            w.tick()
        assert [e["ok"] for e in events()] == [False, True]
    finally:
        W.time.monotonic = real


def test_monitor_script():
    w, acct, _, _ = make()
    w.subscribe(A)
    msg(acct, A, A, "嗨"); w.tick()
    cmd = [sys.executable, str(W.SCRIPT), str(PID)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    assert "嗨" in p.stdout.readline()
    assert "already running" in subprocess.run(cmd, capture_output=True, text=True).stdout
    p.kill(); p.wait()
    msg(acct, A, A, "while away"); w.tick()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    line = p.stdout.readline()
    assert "while away" in line and "嗨" not in line           # continues where it stopped
    w.unsubscribe()
    assert "no subscriptions left" in p.communicate(timeout=10)[0] and p.returncode == 0


def test_delivery_mode_by_client():
    old = os.environ.pop("LINE_WATCH_DELIVERY", None)
    try:
        for name, mode in (("claude-code", "monitor"), ("CLAUDE-CODE", "monitor"),
                           ("claude-ai", "poll"), ("Claude Desktop", "poll"), ("claude", "poll"),
                           ("agy", "poll"), ("antigravity-client", "poll"), ("", "poll"), (None, "poll")):
            assert W.delivery_mode(name) == mode, name
        os.environ["LINE_WATCH_DELIVERY"] = "poll"
        assert W.delivery_mode("claude-code") == "poll"
        os.environ["LINE_WATCH_DELIVERY"] = "MONITOR"
        assert W.delivery_mode("agy") == "monitor"
        os.environ["LINE_WATCH_DELIVERY"] = "auto"
        assert W.delivery_mode("agy") == "poll"
        os.environ["LINE_WATCH_DELIVERY"] = "bogus"
        assert "LINE_WATCH_DELIVERY" in refused(W.delivery_mode, "agy")
        w, _, _, _ = make(channel=True)
        assert "Claude Code" in refused(w.confirm_channel, "abcd", client_name="claude-ai")
        assert "Claude Code" in refused(w.confirm_channel, "abcd", client_name="Claude Desktop")
    finally:
        os.environ.pop("LINE_WATCH_DELIVERY", None)
        if old is not None:
            os.environ["LINE_WATCH_DELIVERY"] = old


def test_poll_delivery_info():
    w, acct, _, _ = make()
    out = w.subscribe(A, mode="poll")
    assert out["delivery"] == "poll" and out["poll"]["tool"] == "line_wait_events"
    assert "monitor" not in out and "command" not in json.dumps(out)
    assert w.list("poll")["delivery"] == "poll"
    assert w.list("monitor")["delivery"] == "monitor" and "monitor" in w.list("monitor")


def test_poll_returns_events_once():
    w, acct, _, _ = make()
    assert "no subscriptions" in refused(w.wait_events, "k", 0)
    w.subscribe(A, mode="poll")
    assert w.wait_events("k", 0)["events"] == []
    msg(acct, A, A, "one"); w.tick()
    first = w.wait_events("k", 0)["events"]
    assert len(first) == 1 and first[0]["untrusted_messages"][0]["text"] == "one"
    assert w.wait_events("k", 0)["events"] == []                    # no repeat
    msg(acct, A, A, "two"); w.tick()
    msg(acct, A, A, "three"); w.tick()
    texts = [e["untrusted_messages"][0]["text"] for e in w.wait_events("k", 0)["events"]]
    assert texts == ["two", "three"]                                # nothing lost
    if sys.platform != "win32":
        assert oct(W.poll_pos_file(PID, "k").stat().st_mode & 0o777) == "0o600"
    with open(W.events_file(PID), "a", encoding="utf-8") as f:
        f.write('{"event": "partial')                               # half-written line waits
    assert w.wait_events("k", 0)["events"] == []
    with open(W.events_file(PID), "a", encoding="utf-8") as f:
        f.write('"}\n')
    assert w.wait_events("k", 0)["events"] == [{"event": "partial"}]


def test_poll_wait_times_out():
    w, acct, _, _ = make()
    w.subscribe(A, mode="poll")
    now, slept = [100.0], []
    old = W.POLL_CLOCK, W.POLL_SLEEP
    W.POLL_CLOCK = lambda: now[0]
    W.POLL_SLEEP = lambda s: (slept.append(s), now.__setitem__(0, now[0] + s))
    try:
        out = w.wait_events("k", 5)
        assert out["events"] == [] and 4.9 < sum(slept) < 5.1 and len(slept) == 5
        slept.clear()
        w.wait_events("k", 999)                                     # capped
        assert sum(slept) == W.POLL_MAX_SECONDS
        slept.clear()
        assert w.wait_events("k", -3)["events"] == [] and not slept
        # an event that arrives while waiting is returned at once
        slept.clear()
        W.POLL_SLEEP = lambda s: (slept.append(s), msg(acct, A, A, "late"), w.tick())
        out = w.wait_events("k", 30)
        assert len(slept) == 1 and out["events"][0]["untrusted_messages"][0]["text"] == "late"
    finally:
        W.POLL_CLOCK, W.POLL_SLEEP = old


def test_poll_clients_independent_of_each_other_and_monitor():
    w, acct, _, _ = make()
    w.subscribe(A, mode="poll")
    msg(acct, A, A, "hi"); w.tick()
    assert len(w.wait_events("session:1", 0)["events"]) == 1
    assert len(w.wait_events("session:2", 0)["events"]) == 1        # the other client still gets it
    assert w.wait_events("session:1", 0)["events"] == []
    assert W.poll_pos_file(PID, "session:1") != W.poll_pos_file(PID, "session:2")
    # the Monitor script keeps its own offset: it still prints what the pollers took
    p = subprocess.Popen([sys.executable, str(W.SCRIPT), str(PID)], stdout=subprocess.PIPE, text=True)
    assert "hi" in p.stdout.readline()
    pos_file = W.state_dir() / f"{PID}.pos"
    want = W.events_file(PID).stat().st_size
    deadline = time.monotonic() + 5.0
    got = ""
    while time.monotonic() < deadline:
        try:
            got = pos_file.read_text(encoding="utf-8").strip()
            if got.isdigit() and int(got) == want:
                break
        except OSError:
            pass
        time.sleep(0.05)
    p.kill(); p.wait()
    assert got.isdigit() and int(got) == want, f"expected .pos={want}, got {got!r}"
    msg(acct, A, A, "next"); w.tick()
    assert len(w.wait_events("session:1", 0)["events"]) == 1        # the monitor did not move this offset
    w.unsubscribe()
    assert not list(W.state_dir().glob(f"{PID}.poll.*"))


def rpc(platform, *claude_args, first=None, client="t", tool=("line_subscribe", {"chat_id": A})):
    """The real server under a stand-in for Claude Code with these arguments."""
    parent = ("import subprocess,sys; sys.exit(subprocess.call([sys.executable, %r]))"
              % str(ROOT / "scripts" / "mcp_server.py"))
    p = subprocess.Popen([sys.executable, "-c", parent, *claude_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True, env={**os.environ, "LINE_PLATFORM": platform})

    def ask(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            m = json.loads(p.stdout.readline())
            if m.get("id") == i:
                return m
    pre = ask(0, *first) if first else None
    init = ask(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": client, "version": "1"}})
    p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    sub = ask(2, "tools/call", {"name": tool[0], "arguments": tool[1]})
    p.stdin.close()
    p.wait(timeout=15)
    return pre, init["result"], sub["result"]


def test_server_channel_mode():
    if sys.platform != "win32":                               # Windows does not detect parent channel flags yet
        modern = ("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                           "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
                                           "io.modelcontextprotocol/clientCapabilities": {}}})
        pre, init, sub = rpc("android", "--dangerously-load-development-channels", "server:line", first=modern)
        assert "error" in pre                                 # the newer revision is not offered
        assert init["capabilities"]["experimental"] == {"claude/channel": {}}
        assert "line_login" in json.dumps(sub)
    _, init, _ = rpc("android")
    assert not (init["capabilities"].get("experimental") or {})


def test_server_poll_tool_gets_context():
    _, _, out = rpc("android", client="agy", tool=("line_wait_events", {"wait_seconds": 0}))
    assert "no subscriptions" in json.dumps(out), out
    _, _, out = rpc("chrome", client="agy", tool=("line_wait_events", {}))
    assert "LINE_PLATFORM=android" in json.dumps(out), out
    os.environ["LINE_WATCH_DELIVERY"] = "bogus"
    try:
        _, _, out = rpc("android", client="agy", tool=("line_list_subscriptions", {}))
    finally:
        del os.environ["LINE_WATCH_DELIVERY"]
    assert "subscriptions" in json.dumps(out) or "LINE_WATCH_DELIVERY" in json.dumps(out), out


def test_refused_on_other_platforms():
    for p in ("chrome", "mac"):
        _, _, sub = rpc(p, "--dangerously-load-development-channels", "server:line")
        assert "LINE_PLATFORM=android" in json.dumps(sub), sub
    assert not W.state_dir().exists() or not [f for f in W.state_dir().iterdir() if not f.name.startswith(str(PID))]


def test_auto_reply_stickers():
    """Sticker-only, text+sticker (text first), rejections (undescribed / unowned / text sticker
    send nothing at all), single-reply quota counting, and read-before-send."""
    from src.common.stickers import STORE
    w, acct, _, _ = make()
    acct.owned_packages = {
        "100": {"package_id": "100", "name": "NormalPack", "resource_type": 1},
        "200": {"package_id": "200", "name": "TextPack", "resource_type": 5},
    }
    STORE.save_package_stickers("100", ["1001", "1002"])
    STORE.save_package_stickers("200", ["2001"])
    STORE.describe("100", "1001", "happy bear waving")
    STORE.describe("200", "2001", "text bubble sticker")
    STORE.describe("999", "9991", "unowned sticker")

    w.subscribe(A, auto_reply=True, instructions="be friendly")
    msg(acct, A, A, "hey")
    w.tick()
    ev = events()[-1]
    assert "line_list_frequent_stickers" in ev["action"]

    # 1. Undescribed sticker refused -> neither text nor sticker sent, not marked read, unanswered preserved
    assert "description" in refused(w.auto_reply, A, "hi!", sticker_package_id="100", sticker_id="1002")
    assert acct.log == [] and acct.sent == [] and acct.stickers == []

    # 2. Unowned sticker refused -> neither text nor sticker sent
    assert "not owned" in refused(w.auto_reply, A, "hi!", sticker_package_id="999", sticker_id="9991")
    assert acct.log == [] and acct.sent == [] and acct.stickers == []

    # 3. Text sticker (STKOPT T / CT, resource_type 5) refused -> neither text nor sticker sent
    assert "text stickers" in refused(w.auto_reply, A, "hi!", sticker_package_id="200", sticker_id="2001")
    assert acct.log == [] and acct.sent == [] and acct.stickers == []

    # 4. Empty text + no sticker refused, half sticker params refused
    refused(w.auto_reply, A, "")
    refused(w.auto_reply, A, "hi", sticker_package_id="100")

    # 5. Text + sticker: read first, then text, then sticker; counts as ONE reply against hourly limit=1
    os.environ["LINE_AUTO_REPLY_PER_HOUR"] = "1"
    try:
        res = w.auto_reply(A, "hello!", sticker_package_id="100", sticker_id="1001")
        assert res["sent"] is True and res["sticker"]["sticker_id"] == "1001" and res["read_receipt_sent"] is True
        assert acct.log == ["read", "send", "sticker"]
        assert acct.sent == [(A, "hello!", None)]
        assert acct.stickers == [(A, "100", "1001", None)]
        # Same event cannot be answered again
        refused(w.auto_reply, A, "again")
        # Next event hits LINE_AUTO_REPLY_PER_HOUR=1 because text+sticker counted as 1 reply
        msg(acct, A, A, "second")
        w.tick()
        assert "limit reached" in refused(w.auto_reply, A, "reply 2")
    finally:
        del os.environ["LINE_AUTO_REPLY_PER_HOUR"]

    # 6. Sticker-only auto-reply (limit lifted): read first, then sticker only
    acct.log.clear(); acct.sent.clear(); acct.stickers.clear()
    res2 = w.auto_reply(A, "", sticker_package_id="100", sticker_id="1001")
    assert res2["sent"] is True and res2["sticker_id"] == "1001" and res2["read_receipt_sent"] is True
    assert acct.log == ["read", "sticker"]
    assert acct.sent == [] and acct.stickers == [(A, "100", "1001", None)]
    w.unsubscribe(A)


def test_monitor_hint_when_frozen():
    w, _, _, _ = make()
    old = getattr(sys, "frozen", None)
    try:
        sys.frozen = True
        cmd = w.monitor_hint()["command"]
        assert "--watch" in cmd and str(PID) in cmd and "line_watch.py" not in cmd
    finally:
        if old is None:
            delattr(sys, "frozen")
        else:
            sys.frozen = old


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
    print("all watch offline tests passed")
