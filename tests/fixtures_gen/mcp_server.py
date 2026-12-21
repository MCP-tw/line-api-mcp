"""MCP server parity: stdio transcripts (handshake era, 2026-07-28 era, channel mode), every tool against a
recording fake account, subscription scenarios, the HTTP transports' refusals and the login page.

    mcp_server.py <out-dir>          writes mcp.json, mcp_watch.json, mcp_http.json
    mcp_server.py --child <cfg.json>   one stdio server (used by the transcripts)
"""
import base64
import inspect
import io
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

if sys.argv[1] != "--child":
    for k in list(os.environ):
        if k.startswith("LINE_"):
            del os.environ[k]
    from _out import write
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ["LINE_PLATFORM"] = "android"

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve()
PY = sys.executable

ME, A, B = "u" + "0" * 32, "u" + "a" * 32, "u" + "b" * 32
G, OA = "c" + "1" * 32, "u" + "f" * 32


def png(w, h, mode="RGB"):
    from PIL import Image
    buf = io.BytesIO()
    Image.new(mode, (w, h), (10, 200, 30) if mode == "RGB" else (10, 200, 30, 128)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


# ── child: one stdio server with a recording fake account ──

def child(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text())
    from types import SimpleNamespace
    from src.account import Account, LineError
    from src.mcp import server as S
    calls = []

    def record(name):
        real = getattr(Account, name)
        sig = inspect.signature(real)

        def fake(self, *a, **kw):
            bound = sig.bind(self, *a, **kw)
            bound.apply_defaults()
            args = {k: v for k, v in bound.arguments.items() if k != "self"}
            calls.append({"method": name, "args": args})
            Path(cfg["calls"]).write_text(json.dumps(calls, ensure_ascii=False))
            r = cfg["fake"][name]
            if "raise" in r:
                raise LineError(r["raise"], need_login=r.get("need_login", False))
            out = json.loads(json.dumps(r["return"]))
            if "data_b64" in out:
                out["data"] = base64.b64decode(out.pop("data_b64"))
            return out
        return fake

    if cfg.get("fake") is not None:
        for name in cfg["fake"]:
            if name.startswith("_"):
                continue
            setattr(Account, name, record(name))
        S.PLATFORM.open = lambda: SimpleNamespace(events_status=lambda: None, translate=lambda e: e)

        def logout(backend, forget_certificate=False):
            calls.append({"method": "logout", "args": {"forget_certificate": forget_certificate}})
            Path(cfg["calls"]).write_text(json.dumps(calls, ensure_ascii=False))
            return cfg["fake"]["_logout"]
        S.PLATFORM.logout = logout

        def login_flow():
            def run(on_qr, on_pin, on_status):
                on_qr(cfg["fake"]["_login_url"])
                threading.Event().wait()
            return run
        S.PLATFORM.login_flow = login_flow
    S.main([])


# ── stdio transcripts ──

def server(cfg, env=None, parent_args=None):
    cfg_file = Path(os.environ["HOME"]) / "cfg.json"
    cfg = {**cfg, "calls": str(Path(os.environ["HOME"]) / "calls.json")}
    Path(cfg["calls"]).write_text("[]")
    cfg_file.write_text(json.dumps(cfg, ensure_ascii=False))
    cmd = [PY, str(HERE), "--child", str(cfg_file)]
    if parent_args:
        cmd = [PY, "-c", "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:-%d]))" % len(parent_args),
               *cmd, *parent_args]
    e = {**os.environ, "LINE_PACING": "0", **(env or {})}
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=e,
                            cwd=str(ROOT)), cfg["calls"]


def transcript(lines, cfg=None, env=None, parent_args=None):
    p, calls_file = server(cfg or {"fake": None}, env, parent_args)
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(x.decode()) for x in iter(p.stdout.readline, b"")], daemon=True).start()
    steps = []
    for line in lines:
        text = line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)
        before = len(json.loads(Path(calls_file).read_text()))
        p.stdin.write(text.encode() + b"\n")
        p.stdin.flush()
        out = []
        want = line.get("id") if isinstance(line, dict) and "method" in line and "id" in line else None
        end = time.monotonic() + (20 if want is not None else 0.5)
        while time.monotonic() < end:
            try:
                got = q.get(timeout=0.1)
            except queue.Empty:
                continue
            out.append(got.rstrip("\n"))
            if want is not None and json.loads(got).get("id") == want:
                break
        calls = json.loads(Path(calls_file).read_text())[before:]
        step = {"in": text, "out": out}
        if calls:
            step["calls"] = calls
        steps.append(step)
    p.stdin.close()
    p.wait(timeout=15)
    return steps


def req(i, method, params=None):
    m = {"jsonrpc": "2.0", "id": i, "method": method}
    if params is not None:
        m["params"] = params
    return m


def call(i, name, args=None, meta=None):
    params = {"name": name}
    if args is not None:
        params["arguments"] = args
    if meta:
        params["_meta"] = meta
    return req(i, "tools/call", params)


def init(i, version="2025-06-18", client="claude-code"):
    return req(i, "initialize", {"protocolVersion": version, "capabilities": {},
                                 "clientInfo": {"name": client, "version": "1"}})


INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
MODERN = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
          "io.modelcontextprotocol/clientInfo": {"name": "claude-code", "version": "1"},
          "io.modelcontextprotocol/clientCapabilities": {}}

SMALL_PNG = png(4, 3)
BIG_PNG = png(2000, 1000)
ALPHA_PNG = png(1600, 20, "RGBA")
FAKE = {
    "whoami": {"return": {"mid": ME, "display_name": "我", "region": "TW", "e2ee_keys_loaded": True}},
    "search_contacts": {"return": {"contacts": [{"mid": A, "name": "Amy", "nickname": None}], "total": 1}},
    "search_groups": {"return": {"groups": [{"chat_id": G, "name": "Group", "members": 3}]}},
    "list_recent_chats": {"return": {"chats": [], "ratio": 0.5}},
    "get_messages": {"return": {"messages": [{"id": "1", "text": "嗨 \u2028 \"q\""}], "read_receipt_sent": False}},
    "send_message": {"return": {"sent": True, "message_id": "123"}},
    "unsend_message": {"raise": "message is too old to unsend"},
    "list_unread": {"raise": "LINE session expired (getChats: 119 x)", "need_login": True},
    "get_group_members": {"raise": "Not logged in: call line_login first", "need_login": True},
    "search_messages": {"return": {"matches": [], "pages": 4}},
    "get_read_status": {"return": {"messages": []}},
    "send_media": {"return": {"sent": True}},
    "send_images": {"return": {"sent": 2}},
    "get_media": {"return": {"type": "image", "data_b64": SMALL_PNG, "inline_image": True, "saved": None}},
    "get_sticker_image": {"return": {"package_id": "1", "sticker_id": "2", "data_b64": BIG_PNG}},
    "list_frequent_stickers": {"return": {"stickers": [{"package_id": "1", "sticker_id": "2", "count": 3}]}},
    "list_owned_stickers": {"return": {"packages": []}},
    "list_package_stickers": {"return": {"package_id": "1", "stickers": []}},
    "send_sticker": {"return": {"sent": True}},
    "react": {"return": {"reacted": "nice"}},
    "forward_message": {"return": {"forwarded": True}},
    "get_announcements": {"return": {"announcements": [{"text": "x", "created": 1.5}]}},
    "get_notes": {"return": {"notes": []}},
    "get_note_comments": {"return": {"comments": []}},
    "comment_note": {"return": {"commented": True}},
    "_logout": {"logged_out_on_server": True, "removed": ["token", "e2ee_keys"]},
    "_login_url": "https://line.me/R/au/lgn/sq/SQ" + "s" * 30 + "?secret=x&e2eeVersion=1",
}


def tool_calls(start, meta=None):
    c = lambda i, n, a=None: call(i, n, a, meta)
    tests = [
        ("line_whoami", {}), ("line_search_contacts", None), ("line_search_contacts", {"query": "a", "limit": 5}),
        ("line_search_groups", {"include_invited": True}), ("line_list_recent_chats", {"exclude_official": "true"}),
        ("line_get_messages", {"chat_id": A}), ("line_get_messages", {"chat_id": A, "count": 5.0,
                                                                     "before_message_id": "9", "mark_as_read": 0}),
        ("line_send_message", {"chat_id": A, "text": "hi {@all}"}), ("line_unsend_message", {"chat_id": A,
                                                                                            "message_id": "1"}),
        ("line_list_unread", {}), ("line_get_group_members", {"chat_id": G}),
        ("line_search_messages", {"chat_id": G, "query": "x", "max_pages": "3"}),
        ("line_get_read_status", {"chat_id": G, "message_ids": '["1", "2"]'}),
        ("line_get_read_status", {"chat_id": G, "message_ids": ["3"], "mine_only": "no"}),
        ("line_send_media", {"chat_id": A, "file_path": "/tmp/x.png", "as_file": True}),
        ("line_send_images", {"chat_id": A, "file_paths": ["/a.png", "/b.png"]}),
        ("line_get_media", {"chat_id": A, "message_id": "5"}),
        ("line_get_sticker_image", {"chat_id": A, "message_id": "6"}),
        ("line_get_sticker_image", {"package_id": "1", "sticker_id": "2"}),
        ("line_get_sticker_image", {"package_id": "1", "message_id": "2"}),
        ("line_list_frequent_stickers", {"days": 7}), ("line_list_owned_stickers", {"refresh": True}),
        ("line_list_package_stickers", {"package_id": "11"}),
        ("line_send_sticker", {"chat_id": G, "package_id": "1", "sticker_id": "2", "reply_to_message_id": "4"}),
        ("line_describe_sticker", {"package_id": "1", "sticker_id": "2", "description": "  brown \n bear  bowing "}),
        ("line_describe_sticker", {"package_id": "1", "sticker_id": "2", "description": " \t"}),
        ("line_describe_sticker", {"package_id": "1", "sticker_id": "3", "description": "很" * 205}),
        ("line_describe_sticker", {"package_id": "x1", "sticker_id": "2", "description": "a"}),
        ("line_react", {"chat_id": G, "message_id": "1"}), ("line_forward_message", {"from_chat_id": A,
                                                                                   "message_id": "1", "to_chat_id": G}),
        ("line_get_announcements", {"chat_id": G}), ("line_get_notes", {"chat_id": G, "limit": 3}),
        ("line_get_note_comments", {"chat_id": G, "post_id": "p"}),
        ("line_comment_note", {"chat_id": G, "post_id": "p", "text": "t"}),
        ("line_logout", {"forget_certificate": True}),
        ("line_login", {"mode": "nope"}),
        ("line_login", {"mode": "terminal", "open_browser": False}),
        ("line_login", {"mode": "web"}),
        ("line_login_status", {"include_qr": True, "theme": "light"}),
        ("line_whoami", None),
        ("line_list_subscriptions", {}), ("line_wait_events", {"wait_seconds": 0}),
        ("line_unsubscribe", {"chat_id": A}), ("line_confirm_channel", {"code": "abcd"}),
        ("nope", {}), ("line_get_messages", {}), ("line_get_messages", {"chat_id": 5, "count": "x"}),
        ("line_get_messages", {"chat_id": A, "count": 1.5, "mark_as_read": "maybe", "refresh": None}),
        ("line_get_read_status", {"chat_id": [1], "message_ids": "nope", "count": True}),
        ("line_send_images", {"chat_id": A, "file_paths": "x"}),
        ("line_send_images", {"chat_id": A, "file_paths": [1, None]}),
        ("line_subscribe", {"chat_id": 5}),
        ("line_get_messages", {"chat_id": A, "before_message_id": "null", "count": " 7 "}),
        ("line_search_contacts", {"query": None, "limit": "", "extra": 1}),
        ("line_list_frequent_stickers", {"days": "7"}),
        ("line_search_contacts", {"query": {"a": [1, "b", None, True, 1.25]}}),
    ]
    return [c(start + i, n, a) for i, (n, a) in enumerate(tests)]


METHODS = [
    ("ping", [None, {}]), ("tools/list", [None, {}, {"cursor": "x"}]), ("tools/call", [None, {}, {"name": "nope"}]),
    ("resources/list", [None, {"cursor": 5}]), ("resources/templates/list", [None]),
    ("resources/read", [None, {"uri": "file:///x"}, {"uri": 5}]), ("resources/subscribe", [{"uri": "file:///x"}]),
    ("resources/unsubscribe", [{"uri": "file:///x"}]), ("prompts/list", [None]),
    ("prompts/get", [None, {"name": "x"}, {"name": "x", "arguments": {"a": "b"}}]),
    ("completion/complete", [{"ref": {"type": "ref/prompt", "name": "x"}, "argument": {"name": "a", "value": "b"}}]),
    ("logging/setLevel", [{"level": "info"}, {"level": "nope"}]), ("server/discover", [None, {}]),
    ("nope/nope", [None]),
]


def matrix(start, meta=None):
    out = []
    for method, variants in METHODS:
        for params in variants:
            if meta is not None:
                params = {**(params or {}), "_meta": meta}
            out.append(req(start + len(out), method, params))
    out.append({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    out.append({"id": start + len(out), "method": "ping"})
    out.append({"jsonrpc": "1.0", "id": start + len(out), "method": "ping"})
    out.append({"jsonrpc": "2.0", "id": True, "method": "ping"})
    out.append({"jsonrpc": "2.0", "id": 1.5, "method": "ping"})
    out.append({"jsonrpc": "2.0", "id": start + len(out), "method": "ping", "params": []})
    out.append({"jsonrpc": "2.0", "id": start + len(out), "result": {}})
    return out


def stdio():
    out = {"fake": FAKE}
    out["handshake"] = transcript([
        req(0, "ping"), req(1, "tools/list"), req(2, "nope"), "garbage", '{"jsonrpc":"2.0","id":3}',
        req(4, "tools/call", {"name": "line_whoami"}),
        init(5), INITIALIZED, req(6, "tools/list"), req(7, "ping", {}), req("s", "tools/list", {"cursor": None}),
        req(8, "tools/call", {}), req(9, "tools/call", {"name": 5}), req(10, "resources/list"),
        req(11, "prompts/list"), {"jsonrpc": "2.0", "method": "notifications/nope"},
        req(12, "tools/list", {"_meta": MODERN}), init(13), req(None, "ping"), [req(14, "ping")],
        req(15, "logging/setLevel", {"level": "info"}), req(16, "completion/complete", {}),
        req(17, "resources/templates/list"),
    ], {"fake": FAKE})
    out["tools"] = transcript([init(1, client="agy"), INITIALIZED, *tool_calls(100)], {"fake": FAKE})
    out["versions"] = [transcript([init(1, v)]) for v in ("2024-11-05", "2025-03-26", "2025-11-25", "2026-07-28",
                                                          "1999-01-01")]
    out["versions"].append(transcript([req(1, "initialize", {"capabilities": {}})]))
    out["versions"].append(transcript([req(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                             "clientInfo": {"name": "x", "version": "1"},
                                                             "_meta": MODERN})]))
    out["modern"] = transcript([
        req(1, "tools/list", {"_meta": MODERN}), req(2, "server/discover", {"_meta": MODERN}),
        req(3, "ping", {"_meta": MODERN}), init(4), req(5, "tools/list"), req(6, "nope", {"_meta": MODERN}),
        req(7, "tools/list", {"_meta": {**MODERN, "io.modelcontextprotocol/protocolVersion": "2027-01-01"}}),
        req(8, "tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}),
        req(9, "tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": 5,
                                        "io.modelcontextprotocol/clientCapabilities": {}}}),
        req(10, "tools/list", {"_meta": "x"}), INITIALIZED,
        *tool_calls(100, MODERN),
    ], {"fake": FAKE})
    out["modern_unknown_first"] = transcript([
        req(1, "tools/list", {"_meta": {**MODERN, "io.modelcontextprotocol/protocolVersion": "2027-01-01"}}),
        req(2, "tools/list", {"_meta": MODERN}), init(3)])
    out["not_logged_in"] = transcript([init(1, client="Claude Desktop"), INITIALIZED,
                                       call(2, "line_whoami", {}), call(3, "line_login_status", {}),
                                       call(4, "line_get_messages", {"chat_id": A}),
                                       call(5, "line_list_subscriptions", {}),
                                       call(6, "line_wait_events", {"wait_seconds": 0})])
    out["bad_delivery"] = transcript([init(1, client="agy"), INITIALIZED, call(2, "line_list_subscriptions", {}),
                                      call(3, "line_wait_events", {})], env={"LINE_WATCH_DELIVERY": "bogus"})
    out["matrix"] = {
        "legacy": transcript([*matrix(100), init(1), *matrix(200)]),
        "modern": transcript([*matrix(100, MODERN)]),
        "channel": transcript([*matrix(100), init(1), *matrix(200), *matrix(300, MODERN)],
                              parent_args=["--channels", "server:line"]),
    }
    out["channel"] = transcript([req(0, "tools/list", {"_meta": MODERN}), init(1), INITIALIZED,
                                 req(2, "tools/list"), call(3, "line_subscribe", {"chat_id": A}),
                                 req(4, "tools/list", {"_meta": MODERN}), init(5, "2026-07-28")],
                                parent_args=["--dangerously-load-development-channels", "server:line"])
    return out


# ── subscriptions ──

def watch():
    from src.android.local_db import AndroidLocalDB
    from src.account.account import format_message
    from src.common.stickers import STORE
    from src.mcp import watch as W
    from types import SimpleNamespace
    W.TICK_SECONDS = 3600
    sys.frozen = True
    pid = os.getpid()
    names = {A: "Amy", B: "Bob", G: "Group", ME: "me", OA: "Shop"}
    clock = [1000.0]
    W.time.monotonic = lambda: clock[0]
    poll_clock, slept = [100.0], []
    W.POLL_CLOCK = lambda: poll_clock[0]

    class Acct:
        mid = ME
        _TEXT_TYPES = (7, 8)

        def __init__(self, db):
            self.log, self.status, self.owned_packages = [], {"push": "running"}, {}
            self.b = SimpleNamespace(db=db, events_status=lambda: self.status)

        def names(self, mids):
            return {m: names.get(m, "") for m in mids}

        def official_chats(self, ids):
            return {c for c in ids if c == OA}

        def _owned_package(self, package_id):
            if str(package_id) not in self.owned_packages:
                raise LookupError(f"package {package_id} is not owned")
            return self.owned_packages[str(package_id)]

        def list_package_stickers(self, package_id):
            self.log.append(["list_package_stickers", package_id])
            return {"package_id": str(package_id), "stickers": []}

        def send_message(self, chat, text, reply=None):
            self.log.append(["send_message", chat, text, reply])
            return {"sent": True, "message_id": "900"}

        def send_sticker(self, chat, package_id, sticker_id, reply=None):
            self.log.append(["send_sticker", chat, package_id, sticker_id, reply])
            return {"sent": True, "package_id": package_id, "sticker_id": sticker_id}

        def get_messages(self, chat, mark_as_read=False, refresh=False):
            self.log.append(["get_messages", chat, mark_as_read, refresh])
            return {"read_receipt_sent": True}

    n = [5000]
    scenarios = {}

    def run(name, ops):
        state = {}
        clock[0] = 1000.0

        def make(channel=False, quiet=0):
            W.forget_files(pid)
            n[0] += 1
            db = AndroidLocalDB(Path(os.environ["HOME"]) / f"w{n[0]}.db", ME)
            acct = Acct(db)
            calls = []
            W.QUIET_SECONDS = quiet
            w = W.Watcher(lambda: calls.append(1) or acct, threading.RLock(), claude_pid=pid)
            w.channel_possible = channel
            out = []
            w.send_channel = out.append
            state.update(w=w, acct=acct, calls=calls, out=out)

        def attempt(f):
            try:
                return {"result": f()}
            except W.WatchError as e:
                return {"error": str(e)}

        for op in ops:
            kind = op["op"]
            w, acct = state.get("w"), state.get("acct")
            if kind == "make":
                make(op.get("channel", False), op.get("quiet", 0))
            elif kind == "msg":
                n[0] += 1
                m = {"id": str(n[0]), "from": op["from"], "to": op["chat"], "contentType": op.get("type", 0),
                     "text": op["text"], "createdTime": int(time.time() * 1000) - op.get("age", 0),
                     "contentMetadata": op.get("meta", {})}
                acct.b.db.add_message(op["chat"], m, count_unread=False)
                op["id"] = m["id"]
                op["formatted"] = format_message(m, acct.names([m["from"]]), ME)
            elif kind == "tick":
                for _ in range(op.get("times", 1)):
                    w.tick()
                    clock[0] += op.get("advance", 0)
            elif kind == "advance":
                clock[0] += op["seconds"]
            elif kind == "subscribe":
                op["expect"] = attempt(lambda: w.subscribe(**op["args"]))
            elif kind == "unsubscribe":
                op["expect"] = attempt(lambda: w.unsubscribe(op.get("chat_id", "")))
            elif kind == "list":
                op["expect"] = attempt(lambda: w.list(op.get("mode")))
            elif kind == "auto_reply":
                before = len(acct.log)
                op["expect"] = attempt(lambda: w.auto_reply(**op["args"]))
                op["log"] = acct.log[before:]
            elif kind == "wait":
                slept.clear()

                def sleep(s):
                    slept.append(s)
                    poll_clock[0] += s
                    if op.get("late"):
                        n[0] += 1
                        m = {"id": str(n[0]), "from": A, "to": A, "contentType": 0, "text": "late",
                             "createdTime": int(time.time() * 1000), "contentMetadata": {}}
                        acct.b.db.add_message(A, m, count_unread=False)
                        op["late_msg"] = {"id": m["id"], "formatted": format_message(m, acct.names([A]), ME)}
                        w.tick()
                W.POLL_SLEEP = sleep
                op["expect"] = attempt(lambda: w.wait_events(op["key"], op["wait"]))
                op["slept"] = list(slept)
            elif kind == "confirm":
                code = op.get("code")
                if code is None:
                    code = json.loads(state["out"][-1]["content"])["code"]
                op["expect"] = attempt(lambda: w.confirm_channel(code, client_name=op.get("client")))
            elif kind == "events":
                p = W.events_file(pid)
                op["expect"] = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
            elif kind == "channel":
                op["expect"] = [{**o, "content": re.sub(r'"code": "[0-9a-f]{8}"', '"code": "<code>"', o["content"])}
                                for o in state["out"]]
            elif kind == "reconnect":
                calls = []
                w2 = W.Watcher(lambda: calls.append(1) or acct, threading.RLock(), claude_pid=pid)
                w2.send_channel = state["out"].append
                w2.channel_possible = op.get("channel", False)
                if op.get("probe_now"):
                    w2._probe_at = 0
                state.update(w=w2, calls=calls)
                op["expect"] = list(w2.subs)
            elif kind == "env":
                for k, v in op["vars"].items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            elif kind == "status":
                acct.status = op["value"]
            elif kind == "break_channel":
                def broken(_):
                    raise OSError
                w.send_channel = broken
            elif kind == "state":
                s = W.load_state(pid)
                op["expect"] = {"exists": bool(s), "channel": s.get("channel"),
                                "subs": list(s.get("subs") or {}),
                                "replies": {c: len(v["replies"]) for c, v in (s.get("subs") or {}).items()}}
            elif kind == "delivery":
                op["expect"] = w.delivery
            elif kind == "calls":
                op["expect"] = len(state["calls"])
                state["calls"].clear()
            elif kind == "owned":
                acct.owned_packages = op["packages"]
            elif kind == "stickers":
                for pkg, ids in op.get("packages", {}).items():
                    STORE.save_package_stickers(pkg, ids)
                for pkg, sid, text in op.get("describe", []):
                    STORE.describe(pkg, sid, text)
            else:
                raise ValueError(kind)
        W.forget_files(pid)
        os.environ.pop("LINE_AUTO_REPLY_PER_HOUR", None)
        scenarios[name] = ops

    tag = json.dumps({"MENTIONEES": [{"S": "0", "E": "3", "M": ME}]})
    run("notify_only_new", [
        {"op": "make"}, {"op": "msg", "chat": A, "from": A, "text": "before"},
        {"op": "subscribe", "args": {"chat_id": A}},
        {"op": "msg", "chat": A, "from": A, "text": "hello"}, {"op": "msg", "chat": A, "from": ME, "text": "mine"},
        {"op": "msg", "chat": B, "from": B, "text": "other chat"},
        {"op": "msg", "chat": A, "from": A, "text": "old history", "age": 3_600_000},
        {"op": "msg", "chat": A, "from": A, "text": "x" * 1005},
        {"op": "tick"}, {"op": "tick"}, {"op": "events"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi"}},
        {"op": "list"}, {"op": "unsubscribe", "chat_id": B}, {"op": "unsubscribe", "chat_id": A}, {"op": "state"},
        {"op": "list"},
    ])
    run("group_filters", [
        {"op": "make"}, {"op": "subscribe", "args": {"chat_id": G, "from_mids": [A], "only_mentions": True}},
        {"op": "msg", "chat": G, "from": A, "text": "no tag"},
        {"op": "msg", "chat": G, "from": B, "text": "@me", "meta": {"MENTION": tag}},
        {"op": "msg", "chat": G, "from": A, "text": "@me yes", "meta": {"MENTION": tag}},
        {"op": "tick"}, {"op": "events"},
        {"op": "subscribe", "args": {"chat_id": A, "only_mentions": True}},
        {"op": "subscribe", "args": {"chat_id": "m" + "2" * 32}},
        {"op": "subscribe", "args": {"chat_id": "u" + "9" * 32}},
        {"op": "subscribe", "args": {"chat_id": []}},
        {"op": "subscribe", "args": {"chat_id": A, "from_mids": [B]}},
        {"op": "list", "mode": "monitor"},
    ])
    run("several_and_all", [
        {"op": "make"}, {"op": "subscribe", "args": {"chat_id": [A, B, A], "keywords": [" x ", " "]}},
        {"op": "subscribe", "args": {"chat_id": [A, "u" + "9" * 32]}},
        {"op": "subscribe", "args": {"chat_id": ["all", A]}},
        {"op": "subscribe", "args": {"chat_id": "all", "auto_reply": True, "instructions": "x"}},
        {"op": "subscribe", "args": {"chat_id": "all", "from_mids": [A]}},
        {"op": "unsubscribe", "chat_id": B},
        {"op": "subscribe", "args": {"chat_id": A, "keywords": ["never"]}},
        {"op": "subscribe", "args": {"chat_id": "all", "keywords": ["/PullRequest/", "github.com"],
                                     "only_mentions": True}},
        {"op": "msg", "chat": A, "from": A, "text": "x/pullrequest/1"},
        {"op": "msg", "chat": B, "from": B, "text": "see https://t/_git/r/pullrequest/7"},
        {"op": "msg", "chat": B, "from": B, "text": "lunch?"},
        {"op": "msg", "chat": G, "from": B, "text": "x/pullrequest/2"},
        {"op": "msg", "chat": G, "from": B, "text": "@me x/pullrequest/3", "meta": {"MENTION": tag}},
        {"op": "msg", "chat": OA, "from": OA, "text": "github.com sale"},
        {"op": "msg", "chat": "m" + "2" * 32, "from": B, "text": "github.com"},
        {"op": "tick"}, {"op": "events"}, {"op": "list"},
        {"op": "subscribe", "args": {"chat_id": "all", "include_official": True}},
        {"op": "msg", "chat": OA, "from": OA, "text": "sale 2"}, {"op": "tick"}, {"op": "events"},
        {"op": "unsubscribe", "chat_id": "all"}, {"op": "list"}, {"op": "unsubscribe"}, {"op": "state"},
    ])
    run("quick_messages", [
        {"op": "make", "quiet": 4}, {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True,
                                                                  "instructions": "x"}},
        {"op": "msg", "chat": A, "from": A, "text": "a"}, {"op": "tick", "advance": 2},
        {"op": "msg", "chat": A, "from": A, "text": "b"}, {"op": "tick", "advance": 2},
        {"op": "msg", "chat": A, "from": A, "text": "c"}, {"op": "tick", "advance": 2},
        {"op": "events"}, {"op": "auto_reply", "args": {"chat_id": A, "text": "too early"}},
        {"op": "reconnect"}, {"op": "tick"}, {"op": "advance", "seconds": 5}, {"op": "tick", "times": 2},
        {"op": "events"},
        *[x for i in range(12) for x in ({"op": "msg", "chat": A, "from": A, "text": str(i)},
                                        {"op": "tick", "advance": 2})],
        {"op": "events"},
        *[x for i in range(25) for x in ({"op": "msg", "chat": A, "from": A, "text": f"n{i}"},)],
        {"op": "advance", "seconds": 30}, {"op": "tick"}, {"op": "events"},
    ])
    run("auto_reply_limits", [
        {"op": "make"}, {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True}},
        {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True, "instructions": " casual "}},
        {"op": "env", "vars": {"LINE_AUTO_REPLY_PER_HOUR": "2"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "nothing to answer"}},
        {"op": "msg", "chat": A, "from": A, "text": "m0"}, {"op": "tick"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "r0", "reply_to_message_id": "77"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "twice"}},
        {"op": "msg", "chat": A, "from": A, "text": "m1"}, {"op": "tick"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "r1"}},
        {"op": "msg", "chat": A, "from": A, "text": "m2"}, {"op": "tick"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "r2"}},
        {"op": "auto_reply", "args": {"chat_id": B, "text": "other chat"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi {@" + B + "}"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": " "}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "x", "sticker_package_id": "1"}},
        {"op": "events"}, {"op": "list"},
        {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True, "instructions": "x"}}, {"op": "state"},
        {"op": "env", "vars": {"LINE_AUTO_REPLY_PER_HOUR": "many"}},
        {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True, "instructions": "x"}},
        {"op": "subscribe", "args": {"chat_id": A}},
        {"op": "env", "vars": {"LINE_AUTO_REPLY_PER_HOUR": None}},
        {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True, "instructions": "y"}},
        {"op": "msg", "chat": A, "from": A, "text": "n"}, {"op": "tick"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "ok"}}, {"op": "list"},
    ])
    run("auto_reply_stickers", [
        {"op": "make"},
        {"op": "owned", "packages": {"100": {"package_id": "100", "name": "NormalPack", "resource_type": 1},
                                     "200": {"package_id": "200", "name": "TextPack", "resource_type": 7}}},
        {"op": "stickers", "packages": {"100": ["1001", "1002"], "200": ["2001"]},
         "describe": [["100", "1001", "happy bear waving"], ["200", "2001", "text bubble"],
                      ["999", "9991", "unowned"], ["100", "1003", "described, not listed"]]},
        {"op": "subscribe", "args": {"chat_id": A, "auto_reply": True, "instructions": "be friendly"}},
        {"op": "msg", "chat": A, "from": A, "text": "hey"}, {"op": "tick"}, {"op": "events"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi!", "sticker_package_id": "100",
                                      "sticker_id": "1002"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi!", "sticker_package_id": "999",
                                      "sticker_id": "9991"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi!", "sticker_package_id": "200",
                                      "sticker_id": "2001"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi!", "sticker_package_id": "100",
                                      "sticker_id": "1003"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": ""}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hi", "sticker_package_id": "100"}},
        {"op": "env", "vars": {"LINE_AUTO_REPLY_PER_HOUR": "1"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "hello!", "sticker_package_id": "100",
                                      "sticker_id": "1001", "reply_to_message_id": "5"}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "again"}},
        {"op": "msg", "chat": A, "from": A, "text": "second"}, {"op": "tick"},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "reply 2"}},
        {"op": "env", "vars": {"LINE_AUTO_REPLY_PER_HOUR": None}},
        {"op": "auto_reply", "args": {"chat_id": A, "text": "", "sticker_package_id": " 100 ",
                                      "sticker_id": "1001", "reply_to_message_id": "6"}},
    ])
    run("channel", [
        {"op": "make", "channel": True}, {"op": "subscribe", "args": {"chat_id": A}}, {"op": "channel"},
        {"op": "msg", "chat": A, "from": A, "text": "one"}, {"op": "tick"}, {"op": "events"}, {"op": "channel"},
        {"op": "confirm", "code": "nope"}, {"op": "confirm", "code": "abcd", "client": "claude-ai"},
        {"op": "confirm"}, {"op": "confirm"}, {"op": "delivery"},
        {"op": "msg", "chat": A, "from": A, "text": "two"}, {"op": "tick"}, {"op": "events"}, {"op": "channel"},
        {"op": "state"}, {"op": "list"}, {"op": "subscribe", "args": {"chat_id": B}},
        {"op": "break_channel"}, {"op": "msg", "chat": A, "from": A, "text": "three"}, {"op": "tick"},
        {"op": "events"}, {"op": "delivery"}, {"op": "state"},
    ])
    run("reconnect", [
        {"op": "make"}, {"op": "subscribe", "args": {"chat_id": A}},
        {"op": "msg", "chat": A, "from": A, "text": "during reconnect"},
        {"op": "reconnect", "channel": True, "probe_now": True}, {"op": "tick"}, {"op": "events"},
        {"op": "tick"}, {"op": "channel"}, {"op": "list"},
    ])
    run("failure_backs_off", [
        {"op": "make"}, {"op": "subscribe", "args": {"chat_id": A}}, {"op": "calls"},
        {"op": "advance", "seconds": 20}, {"op": "tick"}, {"op": "calls"},
        {"op": "status", "value": {"push": "failed", "error": "offline"}},
        {"op": "tick", "times": 3600, "advance": 1}, {"op": "calls"}, {"op": "events"},
        {"op": "status", "value": {"push": "stopped"}},
        {"op": "tick", "times": 100, "advance": 1}, {"op": "calls"},
        {"op": "status", "value": {"push": "running"}},
        {"op": "tick", "times": 700, "advance": 1}, {"op": "calls"}, {"op": "events"},
    ])
    run("poll", [
        {"op": "make"}, {"op": "wait", "key": "k", "wait": 0},
        {"op": "subscribe", "args": {"chat_id": A, "mode": "poll"}}, {"op": "list", "mode": "poll"},
        {"op": "list", "mode": "monitor"}, {"op": "wait", "key": "k", "wait": 0},
        {"op": "msg", "chat": A, "from": A, "text": "one"}, {"op": "tick"},
        {"op": "wait", "key": "k", "wait": 0}, {"op": "wait", "key": "k", "wait": 0},
        {"op": "msg", "chat": A, "from": A, "text": "two"}, {"op": "tick"},
        {"op": "msg", "chat": A, "from": A, "text": "three"}, {"op": "tick"},
        {"op": "wait", "key": "k", "wait": 0}, {"op": "wait", "key": "session:2", "wait": 0},
        {"op": "wait", "key": "k", "wait": 5}, {"op": "wait", "key": "k", "wait": 999},
        {"op": "wait", "key": "k", "wait": -3}, {"op": "wait", "key": "k", "wait": 30, "late": True},
        {"op": "unsubscribe"}, {"op": "wait", "key": "k", "wait": 0},
    ])
    W.forget_files(pid)
    del sys.frozen
    scenarios = json.loads(json.dumps(scenarios).replace(json.dumps(f"'{sys.executable}' --watch {pid}")[1:-1],
                                                         "'<exe>' --watch <pid>"))
    misc = {
        "channel_requested": [[a, W.channel_requested(a.split())] for a in (
            "claude --dangerously-load-development-channels server:line --resume x",
            "claude --channels plugin:a@b server:line", "claude --channels=server:line",
            "claude --channels=plugin:x,server:line", "claude --resume server:line",
            "claude --channels server:other --model server:line", "claude --channels server:line,plugin:x",
            "claude --channels --x server:line", "claude")],
        "delivery_mode": [],
        "poll_hint": W.Watcher.poll_hint(),
    }
    for env in (None, "poll", "MONITOR", "auto", " Poll ", "bogus"):
        for name in ("claude-code", "CLAUDE-CODE", " claude-code ", "claude-ai", "Claude Desktop", "", None):
            if env is None:
                os.environ.pop("LINE_WATCH_DELIVERY", None)
            else:
                os.environ["LINE_WATCH_DELIVERY"] = env
            try:
                got = W.delivery_mode(name)
            except W.WatchError as e:
                got = {"error": str(e)}
            misc["delivery_mode"].append([env, name, got])
    os.environ.pop("LINE_WATCH_DELIVERY", None)
    import src.mcp.watch as WW
    w = object.__new__(WW.Watcher)
    w.claude_pid = 4242
    old = getattr(sys, "frozen", None)
    sys.frozen = True
    hint = w.monitor_hint()
    if old is None:
        del sys.frozen
    misc["monitor_hint"] = {**hint, "command": hint["command"].replace(sys.executable, "<exe>")}
    return {"scenarios": scenarios, **misc}


# ── HTTP ──

def http():
    import httpx
    out = {}

    def start(transport, token="", env=None):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e = {**os.environ, "LINE_MCP_TOKEN": token, **(env or {})}
        args = [] if env else ["--transport", transport, "--port", str(port)]
        if env:
            e.update(LINE_MCP_TRANSPORT=transport, LINE_MCP_PORT=str(port))
        p = subprocess.Popen([PY, str(ROOT / "scripts" / "mcp_server.py"), *args], env=e, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        end = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.5).close()
                return p, port
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def stop(p):
        p.terminate()
        _, err = p.communicate(timeout=15)
        return err.decode()

    def resp(r, body=None):
        h = {k: v for k, v in r.headers.items() if k in ("content-type", "www-authenticate", "allow",
                                                           "cache-control", "mcp-session-id", "x-accel-buffering")}
        if "mcp-session-id" in h:
            h["mcp-session-id"] = "<sid>"
        return {"status": r.status_code, "headers": h, "body": r.text if body is None else body}

    accept = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    cases = []
    for transport in ("sse", "http"):
        p, port = start(transport)
        url = f"http://127.0.0.1:{port}"
        path = "/sse" if transport == "sse" else "/mcp"
        for bad in ({"Host": f"evil.example:{port}"}, {"Origin": "https://evil.example"},
                    {"Origin": "http://localhost:3000"}, {"Host": f"localhost:{port}", "Origin": f"http://[::1]:{port}"}):
            if transport == "sse":
                with httpx.stream("GET", url + path, headers=bad, timeout=10) as r:
                    body = r.read().decode() if r.status_code != 200 else "<stream>"
                    cases.append({"transport": transport, "method": "GET", "path": path, "headers": bad,
                                  "expect": resp(r, body)})
                r = httpx.post(url + "/messages/?session_id=0", headers={**bad, **accept}, json=ping, timeout=10)
                cases.append({"transport": transport, "method": "POST", "path": "/messages/?session_id=0",
                              "headers": {**bad, **accept}, "body": ping, "expect": resp(r)})
            else:
                r = httpx.post(url + path, headers={**bad, **accept}, json=ping, timeout=10)
                cases.append({"transport": transport, "method": "POST", "path": path, "headers": {**bad, **accept},
                              "body": ping, "expect": resp(r)})
        if transport == "sse":
            for path2, hdrs, body in (("/messages/", accept, ping), ("/messages/?session_id=zz", accept, ping),
                                      ("/messages/?session_id=" + "0" * 32, accept, ping),
                                      ("/messages/?session_id=0", {"Content-Type": "text/plain"}, ping)):
                r = httpx.post(url + path2, headers=hdrs, json=body, timeout=10)
                cases.append({"transport": transport, "method": "POST", "path": path2, "headers": hdrs, "body": body,
                              "expect": resp(r)})
            with httpx.stream("GET", url + "/sse", timeout=10) as r:
                lines = []
                it = r.iter_lines()
                for line in it:
                    lines.append(line)
                    if len(lines) == 3:
                        break
                sid = lines[1].split("session_id=")[1]
                out["sse_open"] = {"status": r.status_code, "headers": resp(r, "")["headers"],
                                   "lines": [re.sub("session_id=[0-9a-f]{32}", "session_id=<sid>", x) for x in lines]}
                r2 = httpx.post(url + "/messages/?session_id=" + sid, json=initialize, timeout=10)
                out["sse_post"] = resp(r2)
                got = []
                for line in it:
                    got.append(line)
                    if line == "" and len(got) > 2:
                        break
                out["sse_reply"] = got
                r3 = httpx.post(url + "/messages/?session_id=" + sid, content=b"nope",
                                headers={"Content-Type": "application/json"}, timeout=10)
                out["sse_bad_body"] = resp(r3)
        else:
            for hdrs, body in (({"Content-Type": "application/json"}, ping), (accept, ping),
                               ({**accept, "Accept": "application/json"}, initialize),
                               ({**accept, "Content-Type": "text/plain"}, initialize),
                               ({**accept, "mcp-session-id": "nope"}, ping)):
                r = httpx.post(url + path, headers=hdrs, json=body, timeout=10)
                cases.append({"transport": transport, "method": "POST", "path": path, "headers": hdrs, "body": body,
                              "expect": resp(r)})
            for method in ("GET", "DELETE", "PUT"):
                r = httpx.request(method, url + path, headers=accept, timeout=10)
                cases.append({"transport": transport, "method": method, "path": path, "headers": accept,
                              "expect": resp(r)})
            r = httpx.post(url + path, headers=accept, content=b"{bad", timeout=10)
            cases.append({"transport": transport, "method": "POST", "path": path, "headers": accept, "raw": "{bad",
                          "expect": resp(r)})
            r = httpx.post(url + path, headers=accept, json=initialize, timeout=10)
            sid = r.headers["mcp-session-id"]
            out["http_initialize"] = resp(r)
            s = {**accept, "mcp-session-id": sid, "mcp-protocol-version": "2025-06-18"}
            r = httpx.post(url + path, headers=s, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            out["http_notification"] = resp(r)
            r = httpx.post(url + path, headers=s, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                         "params": {"name": "line_whoami", "arguments": {}}})
            out["http_call"] = resp(r)
            r = httpx.post(url + path, headers={**accept, "mcp-session-id": sid}, json=ping)
            out["http_no_version"] = resp(r)
            r = httpx.delete(url + path, headers=s)
            out["http_delete"] = resp(r)
            r = httpx.post(url + path, headers=s, json=ping)
            out["http_after_delete"] = resp(r)
            mh = {**accept, "mcp-protocol-version": "2026-07-28", "mcp-method": "tools/list"}
            r = httpx.post(url + path, headers=mh, json={"jsonrpc": "2.0", "id": 3, "method": "tools/list",
                                                          "params": {"_meta": MODERN}})
            out["http_modern"] = resp(r, re.sub(r'"tools":\[.*\],"ttlMs"', '"tools":"<tools>","ttlMs"', r.text))
            for name, hdrs, body in (
                    ("method_mismatch", {**mh, "mcp-method": "ping"}, {"jsonrpc": "2.0", "id": 4,
                                                                      "method": "tools/list", "params": {"_meta": MODERN}}),
                    ("version_mismatch", {**mh, "mcp-protocol-version": "2027-01-01"},
                     {"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {"_meta": MODERN}}),
                    ("no_meta", mh, {"jsonrpc": "2.0", "id": 6, "method": "tools/list"}),
                    ("unknown", {**mh, "mcp-method": "nope"}, {"jsonrpc": "2.0", "id": 7, "method": "nope",
                                                              "params": {"_meta": MODERN}}),
                    ("notification", mh, {"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    ("call", {**mh, "mcp-method": "tools/call", "mcp-name": "line_login_status"},
                     {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                      "params": {"_meta": MODERN, "name": "line_login_status", "arguments": {}}}),
                    ("name_mismatch", {**mh, "mcp-method": "tools/call", "mcp-name": "x"},
                     {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                      "params": {"_meta": MODERN, "name": "line_login_status", "arguments": {}}})):
                r = httpx.post(url + path, headers=hdrs, json=body)
                out["http_modern_" + name] = {"request": {"headers": hdrs, "body": body}, **resp(r)}
            r = httpx.get(url + path, headers={"mcp-protocol-version": "2026-07-28"})
            out["http_modern_get"] = resp(r)
        stop(p)
    out["refusals"] = cases
    p, port = start("sse", token="s3cret")
    url = f"http://127.0.0.1:{port}"
    out["token"] = []
    for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}, {"Authorization": "bearer s3cret"}):
        r = httpx.get(url + "/sse", headers=h)
        out["token"].append({"method": "GET", "path": "/sse", "headers": h, "expect": resp(r)})
        r = httpx.post(url + "/messages/?session_id=0", headers=h, json={})
        out["token"].append({"method": "POST", "path": "/messages/?session_id=0", "headers": h, "expect": resp(r)})
    out["banner_token"] = stop(p).strip()
    p, port = start("http", env={"x": "1"})
    out["banner"] = stop(p).strip().replace(str(port), "<port>")
    r = subprocess.run([PY, str(ROOT / "scripts" / "mcp_server.py"), "--host", "0.0.0.0", "--transport", "sse"],
                       capture_output=True, text=True, env={**os.environ, "LINE_MCP_TOKEN": " "}, timeout=30)
    out["open_without_token"] = {"code": r.returncode, "stderr": r.stderr.strip()}
    r = subprocess.run([PY, str(ROOT / "scripts" / "mcp_server.py")], capture_output=True, text=True,
                       env={**os.environ, "LINE_MCP_TRANSPORT": "ws"}, timeout=30)
    out["bad_transport_env"] = {"code": r.returncode, "stderr": r.stderr.strip()}
    r = subprocess.run([PY, str(ROOT / "scripts" / "mcp_server.py"), "--transport", "ws"], capture_output=True,
                       text=True, timeout=30)
    out["bad_transport_arg"] = {"code": r.returncode, "stderr": r.stderr.strip()}
    return out


# ── login page ──

def login_web():
    from src.common import login_web as L
    import httpx
    gate = threading.Event()
    steps = []

    def flow(on_qr, on_pin, on_status):
        on_qr("https://line.me/R/au/lgn/sq/SQ" + "a" * 30)
        gate.wait(); gate.clear()
        on_status("QR code scanned")
        gate.wait(); gate.clear()
        on_pin("123456")
        gate.wait(); gate.clear()
        on_status("PIN confirmed")
        gate.wait(); gate.clear()
        return type("R", (), {"mid": ME, "e2ee_key_ids": [1, 2]})()

    s = L.LoginSession(flow)
    url = s.start(open_browser=False)
    base = url
    tok = s.token

    def snap():
        r = httpx.get(base + "status")
        st = r.json()
        st["url"] = st["url"] and st["url"].replace(url, "<url>")
        return {"status": r.status_code, "content-type": r.headers["content-type"],
                "cache": r.headers.get("cache-control"), "referrer": r.headers.get("referrer-policy"),
                "json": st, "qr_png": bool(st.get("qr"))}

    for _ in range(50):
        if s.state == "waiting_scan":
            break
        time.sleep(0.05)
    steps.append(snap())
    for _ in range(4):
        gate.set()
        time.sleep(0.3)
        steps.append(snap())
    page = httpx.get(base)
    missing = httpx.get(base.replace(tok, "nope"))
    out = {"page": L.PAGE, "page_status": page.status_code, "page_type": page.headers["content-type"],
           "missing": {"status": missing.status_code, "body": missing.text,
                       "type": missing.headers["content-type"]},
           "steps": steps}
    for res, label in ((None, "expired"), (RuntimeError("boom"), "error")):
        def f(on_qr, on_pin, on_status, res=res):
            if isinstance(res, Exception):
                raise res
            return res
        s2 = L.LoginSession(f)
        s2.start(open_browser=False)
        for _ in range(50):
            if not s2.active:
                break
            time.sleep(0.05)
        st = s2.status()
        st["url"] = "<url>"
        out[label] = st
        s2.shutdown()
    s.shutdown()
    return out


def main(only=None):
    if only in (None, "mcp"):
        write("mcp.json", {"stdio": stdio(), "login_web": login_web()})
    if only in (None, "watch"):
        write("mcp_watch.json", watch())
    if only in (None, "http"):
        write("mcp_http.json", http())


if __name__ == "__main__":
    if sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        main(sys.argv[2] if len(sys.argv) > 2 else None)
