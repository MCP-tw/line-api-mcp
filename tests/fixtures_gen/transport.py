import gzip
import os
import socket
import threading
import zlib

for k in list(os.environ):
    if k.startswith("LINE_"):
        del os.environ[k]

from _out import write

import brotli
import h2.config
import h2.connection
import h2.events
import hpack
from hpack import NeverIndexedHeaderTuple

from src.android import config as A
from src.android import h2pool, okhttp_h2
from src.android.transport import AndroidTransport
from src.common.thrift import types
from src.common.thrift.protocol import TCompactProtocol, _write_struct_fields
from src.native.media import _new_http
from src.native.transport import NativeError

BIG_REQUEST = "".join(f"{i:04x}" for i in range(7500))
BIG_RESPONSE = "".join(f"{i * 7 % 65536:04x}" for i in range(7600))
UPLOAD = bytes(i * 31 % 251 for i in range(40000))


def hpack_fixture() -> dict:
    enc = okhttp_h2.OkHttpHpackEncoder()
    base = [(":method", "POST"), (":path", "/S4"), (":authority", "legy.line-apps.com"), (":scheme", "https"),
            ("user-agent", "Line/26.19.0"), ("x-line-access", "TOKEN"),
            ("x-line-application", "ANDROIDSECONDARY\t26.19.0\tAndroid OS\t14"), ("x-lal", "zh-Hant_TW"),
            ("x-lpv", "1"), ("content-type", "application/x-thrift"), ("content-length", "27"),
            ("accept-encoding", "gzip")]
    steps = [
        {"headers": base},
        {"headers": base},
        {"headers": [(":method", "GET"), (":path", "/"), (":scheme", "http"), (":authority", "obs.line-apps.com"),
                     ("X-Upper", "Value"), ("accept-encoding", "gzip, deflate"), (":status", "200"),
                     (":path", "/index.html"), (":method", "POST"), (":scheme", "https")]},
        {"headers": [("x-unicode", "你好 LINE 🙂"), ("x-long", "a" * 300), ("x-empty", ""), ("cookie", "k=v"),
                     ("x-line-access", "TOKEN-2"), ("x-line-access", "TOKEN"), ("x-bin", "\x7f\x00~|")]},
        {"table_size": 256},
        {"headers": base[:6] + [("x-after-shrink", "1")]},
        {"table_size": 100000},
        {"headers": [("x-big-table", "b" * 5000), ("x-big-table", "b" * 5000)]},
        {"table_size": 64},
        {"table_size": 0},
        {"table_size": 4096},
        {"headers": base},
        {"table_size": 4096},
        {"headers": [("x-entry-too-big", "c" * 4100), (":path", "/RE4"), (":authority", "legy.line-apps.com")]},
    ]
    for s in steps:
        if "table_size" in s:
            enc.header_table_size = s["table_size"]
        else:
            s["headers"] = [list(h) for h in s["headers"]]
            s["out"] = enc.encode(s["headers"]).hex()

    dec_cases = []
    py = hpack.Encoder()
    sets = [
        [(":status", "200"), ("content-type", "application/x-thrift"), ("x-lc", "200"), ("server", "legy")],
        [(":status", "200"), ("content-type", "application/x-thrift"), ("x-lc", "410"), ("server", "legy")],
        [(":status", "503"), ("retry-after", "30"), NeverIndexedHeaderTuple("set-cookie", "secret=1")],
        [(":status", "404"), ("x-unicode", "你好"), ("x-long", "z" * 200)],
    ]
    for i, hs in enumerate(sets):
        if i == 2:
            py.header_table_size = 256
        raw = py.encode(hs, huffman=i != 3)
        dec_cases.append({"bytes": raw.hex(), "headers": [[n, v] for n, v in hs]})
    return {"encoder": steps, "decoder": dec_cases}


def compact_reply(name: str, fields: list, msg_type: int = types.REPLY) -> bytes:
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, msg_type, 1)
    _write_struct_fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def jsonable(v):
    if isinstance(v, dict):
        return {"map": [[jsonable(k), jsonable(x)] for k, x in v.items()]}
    if isinstance(v, list):
        return [jsonable(x) for x in v]
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": bytes(v).hex()}
    return v


class FakeServer(threading.Thread):
    """An h2 server that only writes at deterministic points, logging how many client bytes it had read."""

    def __init__(self, sock, script):
        super().__init__(daemon=True)
        self.sock, self.script = sock, script
        self.received = bytearray()
        self.sends = []
        self.conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding="utf-8"))
        self.conn.initiate_connection()
        self.paths, self.bodies, self.unacked = {}, {}, {}
        self.order = []

    def flush(self):
        out = self.conn.data_to_send()
        if out:
            self.sends.append({"after": len(self.received), "send": out.hex()})
            self.sock.sendall(out)

    def run(self):
        buf = b""
        preface = False
        while True:
            data = self.sock.recv(65535)
            if not data:
                break
            buf += data
            while True:
                if not preface:
                    if len(buf) < 24:
                        break
                    n = 24
                    preface = True
                else:
                    if len(buf) < 9 or len(buf) < 9 + int.from_bytes(buf[:3], "big"):
                        break
                    n = 9 + int.from_bytes(buf[:3], "big")
                chunk, buf = buf[:n], buf[n:]
                self.received += chunk
                for ev in self.conn.receive_data(chunk):
                    self.event(ev)

    def event(self, ev):
        if isinstance(ev, h2.events.RequestReceived):
            self.paths[ev.stream_id] = dict(ev.headers)[":path"]
            self.bodies[ev.stream_id] = b""
            self.unacked[ev.stream_id] = 0
            self.order.append(ev.stream_id)
        elif isinstance(ev, h2.events.DataReceived):
            self.bodies[ev.stream_id] += ev.data
            self.conn.increment_flow_control_window(ev.flow_controlled_length)
            self.unacked[ev.stream_id] += ev.flow_controlled_length
            if self.unacked[ev.stream_id] == 16384:
                self.unacked[ev.stream_id] = 0
                self.conn.increment_flow_control_window(16384, ev.stream_id)
                self.flush()
        self.script(self, ev)


def client_script(srv, ev):
    c = srv.conn
    sid = getattr(ev, "stream_id", None)
    path = srv.paths.get(sid)
    if isinstance(ev, h2.events.RequestReceived) and path.startswith("/PUSH"):
        c.send_headers(sid, [(":status", "200"), ("x-push", "1")])
        srv.flush()
    elif isinstance(ev, h2.events.DataReceived) and path.startswith("/PUSH"):
        if ev.data == b"bye":
            c.send_data(sid, b"end", end_stream=True)
        else:
            c.send_data(sid, b"pong:" + ev.data)
            c.ping(b"pingpong")
        srv.flush()
    elif isinstance(ev, h2.events.StreamEnded):
        n = srv.order.index(sid)
        ok = [(":status", "200"), ("content-type", "application/x-thrift")]
        if n == 0:
            c.send_headers(sid, ok + [("x-line-request-id", "r-1")])
            c.send_data(sid, b"first-response", end_stream=True)
        elif n == 1:
            c.send_headers(sid, ok + [("content-encoding", "gzip"), ("x-line-request-id", "r-2")])
            c.send_data(sid, gzip.compress(b"second-response" * 20, mtime=0), end_stream=True)
            c.update_settings({h2.settings.SettingCodes.HEADER_TABLE_SIZE: 256,
                               h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: 16384})
            c.ping(b"12345678")
        elif n == 2:
            c.send_headers(sid, ok + [("x-huge", BIG_RESPONSE), ("x-lc", "200")])
            c.send_data(sid, srv.bodies[sid][:10], end_stream=True)
        elif n == 3:
            c.send_headers(sid, [(":status", "200"), ("x-size", str(len(srv.bodies[sid])))], end_stream=True)
        elif n == 4:
            c.send_headers(sid, [(":status", "200"), ("content-encoding", "gzip")])
            c.send_data(sid, gzip.compress(b"not decoded", mtime=0))
            c.send_headers(sid, [("x-trailer", "t")], end_stream=True)
        elif n == 5:
            c.send_headers(sid, [(":status", "201"), ("set-cookie", "a=1"), ("set-cookie", "b=2")])
            c.send_data(sid, b"exact", end_stream=True)
        elif path == "/S4" and n == 8:
            c.reset_stream(sid, 8)
        else:
            c.send_headers(sid, [(":status", "503"), ("retry-after", "5")])
            c.send_data(sid, b"busy", end_stream=True)
        srv.flush()


def goaway_script(srv, ev):
    if isinstance(ev, h2.events.StreamEnded):
        srv.conn.close_connection(error_code=0)
        srv.flush()


def run_scenario(script, ops):
    a, b = socket.socketpair()
    srv = FakeServer(b, script)
    srv.start()
    client = h2pool.OkHttpH2Client(headers={"user-agent": "Line/26.19.0", "x-lpv": "1"},
                                   connect=lambda host, port: h2pool.H2Conn(host, port, sock=a))
    results = []
    for op in ops:
        try:
            results.append(op(client))
        except Exception as e:  # noqa: BLE001
            results.append({"error": str(e)})
    client.close()
    srv.join(5)
    return {"server": srv.sends, "client": srv.received.hex(), "results": results}


def resp(r):
    return {"status": r.status_code, "headers": [list(x) for x in r.headers.items()], "body": r.content.hex()}


def h2_fixture() -> dict:
    url = "https://legy.line-apps.com"
    state = {}

    def duplex(c):
        state["d"] = c.open_duplex(url + "/PUSH/1/subs?m=20", {"x-lai": "1", "content-type": "application/octet-stream",
                                                               "x-line-access": "TOKEN", "user-agent": "Line/26.19.0"})
        return {"status": state["d"].status}

    def recv(c):
        r = state["d"].recv(2.0)
        return {"recv": None if r is None else r.hex()}

    def close(c):
        state["d"].close()
        return {"closed": True}

    client_ops = [
        lambda c: resp(c.post(url + "/S4", b"\x82\x21\x01\x0agetProfile\x00",
                              {"x-line-access": "TOKEN", "x-lai": "5", "Content-Type": "application/x-thrift"})),
        lambda c: resp(c.post(url + "/S4", b"\x82\x21\x01\x0agetProfile\x00",
                              {"x-line-access": "TOKEN", "x-lai": "5", "Content-Type": "application/x-thrift"})),
        lambda c: resp(c.post(url + "/RE4?x=1", b"body-3", {"x-line-access": "TOKEN", "x-big": BIG_REQUEST,
                                                             "Connection": "keep-alive", "x-space": "  padded  "})),
        lambda c: resp(c.post(url + "/upload", UPLOAD, {"x-line-access": "TOKEN"})),
        lambda c: resp(c.get(url + "/r/talk/m/1", [("User-Agent", "Line/26.19.0"), ("Accept-Encoding", "gzip")])),
        lambda c: resp(c.post_exact(url + "/oa/r/talk/m/copy.obs", b"{}",
                                    [("X-Obs-Params", "e30="), ("Content-Type", "application/json"),
                                     ("content-length", "2"), ("accept-encoding", "gzip")])),
        duplex,
        lambda c: (state["d"].send(b"ping-1"), recv(c))[1],
        lambda c: (state["d"].send(b"bye"), recv(c))[1],
        recv,
        close,
        duplex,
        close,
        lambda c: resp(c.post(url + "/S4", b"x", {"x-line-access": "TOKEN"})),
        lambda c: resp(c.post(url + "/S5", b"", {})),
    ]
    goaway_ops = [lambda c: resp(c.post(url + "/S4", b"x", {}))]
    return {"preface": (okhttp_h2.preface_settings() + okhttp_h2.window_update()).hex(),
            "ordered": [list(x) for x in h2pool.ordered_headers(
                {"user-agent": "UA", "x-line-access": "T", "X-Line-Application": "A", "x-lal": "zh_TW", "x-lpv": "1",
                 "content-type": "application/x-thrift", "accept-encoding": "gzip", "x-lai": "5", "X-LAI": "6"})],
            "ordered_own_first": [list(x) for x in h2pool.ordered_headers(
                {"user-agent": "UA", "x-line-access": "T", "x-lai": "5"}, ("x-line-access",))],
            "client": run_scenario(client_script, client_ops),
            "goaway": run_scenario(goaway_script, goaway_ops)}


TRANSPORT_RESPONSES = [
    (200, [], compact_reply("getProfile", [[12, 0, [[11, 1, "u0123"], [11, 20, "Name"], [8, 3, 5]]]])),
    (200, [("x-lc", "410")], b"ab\xffcd\xe4\xbd" + "文字".encode()),
    (503, [("retry-after", "30")], b""),
    (200, [("x-line-access-refresh-required", "1")], compact_reply("getProfile", [[12, 0, []]])),
    (200, [], compact_reply("verifyCertificate", [[12, 1, [[8, 1, 20], [11, 2, "certificate invalid"]]]])),
    (200, [], compact_reply("nope", [[11, 1, "unknown method"], [8, 2, 1]], types.EXCEPTION)),
    (500, [], ("x" * 150 + "中文" * 60).encode()),
    (200, [], b""),
    (200, [], b"\x01\x02raw"),
    (200, [], compact_reply("sendMessage", [[8, 1, 7]])),
    (503, [("retry-after", "0")], b"busy"),
    (200, [("x-lc", "abc")], compact_reply("getProfile", [[12, 0, [[8, 1, 1]]]])),
    (200, [], compact_reply("checkQrCodeVerified", [[12, 0, []]])),
    (200, [("content-encoding", "gzip")], gzip.compress(compact_reply("getProfile", [[11, 0, "zipped"]]), mtime=0)),
    "reset",
    (200, [], compact_reply("void", [])),
]


def transport_script(srv, ev):
    if isinstance(ev, h2.events.StreamEnded):
        r = TRANSPORT_RESPONSES[srv.order.index(ev.stream_id)]
        if r == "reset":
            srv.conn.reset_stream(ev.stream_id, 8)
        else:
            status, headers, body = r
            srv.conn.send_headers(ev.stream_id, [(":status", str(status))] + headers, end_stream=not body)
            if body:
                srv.conn.send_data(ev.stream_id, body, end_stream=True)
        srv.flush()


TRANSPORT_CALLS = [
    ["call", "/S4", "getProfile", [], {"x-line-access": "TOKEN-1", "x-lai": "7"}],
    ["call", "/S4", "getProfile", [[11, 1, "x"]], {"X-Line-Access": "TOKEN-1"}],
    ["call", "/RE4", "getContactsV3", [], {}],
    ["call", "/RE4", "getContactsV3", [], {}],
    ["call", "/S4", "getProfile", [], {"x-line-access": "TOKEN-2"}],
    ["call", "/S4", "verifyCertificate", [[11, 2, ""]], {}],
    ["call", "/S4", "nope", [], {}],
    ["call", "/S4", "getProfile", [], {}],
    ["call", "/S4", "getProfile", [], {}],
    ["raw", "/CA5", "sendMessage", b"\x01\x02", {"x-line-access": "TOKEN-1"}],
    ["call", "/S4", "sendMessage", [[8, 1, 0], [12, 2, [[11, 2, "u1"]]]], {}],
    ["call", "/US4", "bulkGetSetting", [], {}],
    ["call", "/S4", "getProfile", [], {}],
    ["call", A.SQR_LP_PATH, "checkQrCodeVerified", [[12, 1, [[11, 1, "SESSION"]]]], {"x-line-access": "SESSION"}],
    ["call", "/S4", "getProfile", [], {}],
    ["call", "/S4", "getProfile", [], {}],
    ["call", "/S4", "void", [], {}],
]


def native(e: NativeError) -> dict:
    m = e.message
    return {"method": e.method, "code": e.code, "message": m if isinstance(m, str) else str(m), "status": e.status,
            "declared": e.declared, "local": getattr(e, "local", False),
            "result_field": getattr(e, "result_field", None), "str": str(e)}


def transport_fixture() -> dict:
    a, b = socket.socketpair()
    srv = FakeServer(b, transport_script)
    srv.start()
    base = {k: v for k, v in A.ANDROID_TABLET.headers().items() if k.lower() not in ("accept", "connection")}
    client = h2pool.OkHttpH2Client(headers=base, connect=lambda host, port: h2pool.H2Conn(host, port, sock=a))
    t = AndroidTransport(client=client, device=A.ANDROID_TABLET)
    refresh = []
    t.on_refresh_required = refresh.append
    results = []
    for kind, path, method, arg, headers in TRANSPORT_CALLS:
        before = len(refresh)
        try:
            if kind == "raw":
                out = {"raw": t.call_raw(path, arg, method=method, headers=headers).hex()}
            else:
                out = {"ok": jsonable(t.call(path, method, arg, headers=headers, timeout=40))}
        except NativeError as e:
            out = {"native": native(e)}
        except OSError as e:
            out = {"io": str(e)}
        out["refresh"] = refresh[before:]
        results.append(out)
    t.close()
    srv.join(5)
    calls = [[k, p, m, a.hex() if isinstance(a, bytes) else a, h] for k, p, m, a, h in TRANSPORT_CALLS]
    return {"host": A.ANDROID_TABLET.host, "base_headers": [list(x) for x in base.items()], "calls": calls,
            "server": srv.sends, "client": srv.received.hex(), "results": results}


HTTP1_RESPONSES = [
    b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nX-A: 1\r\nX-A: 2\r\n\r\nhello",
    b"HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\nContent-Encoding: gzip\r\n\r\n"
    + b"".join(f"{len(p):x}\r\n".encode() + p + b"\r\n" for p in
               [gzip.compress(b"chunked gzip body " * 10, mtime=0)[:20], gzip.compress(b"chunked gzip body " * 10, mtime=0)[20:]])
    + b"0\r\n\r\n",
    b"HTTP/1.1 204 No Content\r\nX-Obs-Oid: abc\r\n\r\n",
    b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Encoding: br\r\nContent-Length: " + str(len(brotli.compress(b"brotli!"))).encode()
    + b"\r\n\r\n" + brotli.compress(b"brotli!"),
    b"HTTP/1.1 404 Not Found\r\nContent-Encoding: deflate\r\nConnection: close\r\n\r\n" + zlib.compress(b"deflated to eof"),
]


class Http1Server(threading.Thread):
    def __init__(self, listener):
        super().__init__(daemon=True)
        self.listener, self.requests, self.i = listener, [], 0

    def run(self):
        while self.i < len(HTTP1_RESPONSES):
            conn, _ = self.listener.accept()
            buf = b""
            while self.i < len(HTTP1_RESPONSES):
                while b"\r\n\r\n" not in buf:
                    data = conn.recv(65535)
                    if not data:
                        break
                    buf += data
                if b"\r\n\r\n" not in buf:
                    break
                head, rest = buf.split(b"\r\n\r\n", 1)
                length = 0
                for line in head.split(b"\r\n")[1:]:
                    k, v = line.split(b":", 1)
                    if k.strip().lower() == b"content-length":
                        length = int(v)
                while len(rest) < length:
                    rest += conn.recv(65535)
                self.requests.append(head + b"\r\n\r\n" + rest[:length])
                buf = rest[length:]
                out = HTTP1_RESPONSES[self.i]
                self.i += 1
                conn.sendall(out)
                if b"Connection: close" in out:
                    break
            conn.close()


def http1_fixture() -> dict:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    srv = Http1Server(listener)
    srv.start()
    base = f"http://127.0.0.1:{port}"
    http = _new_http()
    calls = [
        ["GET", base + "/r/talk/m/123?p=1", {"User-Agent": "Line/26.19.0", "X-Line-Application": "APP"}, b""],
        ["POST", base + "/r/talk/m/reqseq", {"Content-Type": "image/jpeg", "x-obs-params": "e30="}, b"\xff\xd8jpeg"],
        ["POST", base + "/oa/r/talk/m/copy.obs", {"X-Obs-Params": "e30="}, b""],
        ["POST", base + "/explicit", {"content-length": "3", "Host": "obs.example"}, b"abc"],
        ["GET", f"http://127.0.0.1:{port}", {}, b""],
    ]
    results = []
    for method, url, headers, body in calls:
        r = http.request(method, url, headers=headers, content=body)
        results.append({"status": r.status_code, "headers": [list(x) for x in r.headers.multi_items()],
                        "body": r.content.hex(), "x_a": r.headers.get("x-a")})
    http.close()
    srv.join(5)
    return {"calls": [[m, u, list(h.items()), b.hex()] for m, u, h, b in calls],
            "requests": [r.hex() for r in srv.requests],
            "responses": [r.hex() for r in HTTP1_RESPONSES],
            "results": results}


if __name__ == "__main__":
    write("transport_hpack.json", hpack_fixture())
    write("transport_h2.json", h2_fixture())
    write("transport.json", transport_fixture())
    write("transport_http1.json", http1_fixture())
