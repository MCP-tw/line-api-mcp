"""
One shared HTTP/2 connection per legy host, as LINE for Android's OkHttp client keeps it: every
legy call (TalkService /S4, /RE4, /CA5 …) and the push stream (/PUSH/1/subs, push.py) go through
the same OkHttpClient (bb0.h.c; streaming.h uses `bd0.f.a(context, bb0.h.c)`, jd4 streaming/h.java:263)
and therefore the same pooled HTTP/2 connection (connection pool `new k(60, SECONDS)`, bb0/h.java:221:
idle connections are closed after 60 s). On the wire each request is one stream of that connection.

The connection itself is written as OkHttp 5.5.1 writes it (okhttp_h2.py): preface, SETTINGS
{INITIAL_WINDOW_SIZE: 16777216}, WINDOW_UPDATE, OkHttp's HPACK rules. Header order of a request
(bb0.h$b then BridgeInterceptor): the request's own headers, user-agent, x-line-access,
x-line-application, x-lal, x-lpv, content-type, content-length, accept-encoding (gzip; the body is
un-gzipped transparently, as OkHttp does when it added the header itself).

`OkHttpH2Client.post()` has the shape NativeTransport expects from httpx.Client.post (status_code,
headers, content, text); `open_duplex()` is the push stream. TLS is Python's ssl (ALPN h2), not
Android's Conscrypt — the same as every other request of this client.
"""

from __future__ import annotations

import gzip
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from . import okhttp_h2 as OK

KEEP_ALIVE_S = 60.0                       # bb0.h: new k(60L, TimeUnit.SECONDS)
CONNECT_TIMEOUT_S = 10.0                  # OkHttp default connectTimeout
ORDER = ("user-agent", "x-line-access", "x-line-application", "x-lal", "x-lpv", "content-type",
         "content-length", "accept-encoding")


def ordered_headers(headers: dict, own_first: tuple = ()) -> list[tuple[str, str]]:
    """The request's own headers first (own_first: names the request builder set itself, e.g. the
    push stream's x-line-access in streaming.h$e), then the interceptor / bridge headers in
    OkHttp's order."""
    low = {k.lower(): str(v) for k, v in headers.items()}
    first = [k for k in own_first if k in low]
    own = [(k, low[k]) for k in first] + [(k, v) for k, v in low.items() if k not in ORDER and k not in first]
    return own + [(k, low[k]) for k in ORDER if k in low and k not in first]


class H2Error(OSError):
    pass


class _Stream:
    def __init__(self):
        self.status = None
        self.headers: list = []
        self.data = bytearray()
        self.ended = False
        self.error: Exception | None = None


class H2Conn:
    """A multiplexed HTTP/2 client connection with a reader thread."""

    def __init__(self, host: str, port: int = 443, sock=None):
        import h2.config
        import h2.connection
        import h2.events
        import h2.settings
        self.ev = h2.events
        self.host = host
        if sock is None:
            ctx = ssl.create_default_context()
            ctx.set_alpn_protocols(["h2"])
            raw = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_S)
            sock = ctx.wrap_socket(raw, server_hostname=host)
            if sock.selected_alpn_protocol() != "h2":
                sock.close()
                raise H2Error("server did not negotiate HTTP/2")
            sock.settimeout(None)
        self.sock = sock
        self.cond = threading.Condition()
        self.conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=True,
                                                                                header_encoding="utf-8"))
        self.conn.local_settings = h2.settings.Settings(
            client=True, initial_values={h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: OK.INITIAL_WINDOW_SIZE})
        self.conn.encoder = OK.OkHttpHpackEncoder()
        self.conn.initiate_connection()
        self.conn.data_to_send()                          # h2's default SETTINGS are not sent
        self.conn.increment_flow_control_window(OK.INITIAL_WINDOW_SIZE - OK.DEFAULT_WINDOW)
        window = self.conn.data_to_send()
        self.sock.sendall(OK.preface_settings() + window)
        self.streams: dict[int, _Stream] = {}
        self.closed = False
        self.last_used = time.monotonic()
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    # ── reading ──

    def _read_loop(self):
        try:
            while True:
                data = self.sock.recv(65535)
                if not data:
                    break
                with self.cond:
                    for e in self.conn.receive_data(data):
                        self._event(e)
                    out = self.conn.data_to_send()
                    if out:
                        self.sock.sendall(out)
                    self.cond.notify_all()
        except Exception as e:                                 # noqa: BLE001
            err = e
        else:
            err = H2Error("connection closed")
        with self.cond:
            self.closed = True
            for s in self.streams.values():
                if not s.ended and s.error is None:
                    s.error = err
            self.cond.notify_all()

    def _event(self, e):
        sid = getattr(e, "stream_id", None)
        s = self.streams.get(sid) if sid else None
        if isinstance(e, self.ev.ResponseReceived) and s:
            s.headers = [(k.decode() if isinstance(k, bytes) else k, v.decode() if isinstance(v, bytes) else v)
                         for k, v in e.headers]
            s.status = int(dict(s.headers).get(":status", "0"))
        elif isinstance(e, self.ev.DataReceived) and s:
            s.data += e.data
            self.conn.acknowledge_received_data(e.flow_controlled_length, sid)
        elif isinstance(e, self.ev.StreamEnded) and s:
            s.ended = True
        elif isinstance(e, self.ev.StreamReset) and s:
            s.error = H2Error(f"stream reset ({e.error_code})")
        elif isinstance(e, self.ev.ConnectionTerminated):
            self.closed = True
            for st in self.streams.values():
                if not st.ended and st.error is None:
                    st.error = H2Error("GOAWAY")

    # ── writing ──

    def open(self, path: str, headers: dict, end_stream: bool, own_first: tuple = (), *,
             method: str = "POST", exact: list | None = None) -> int:
        """exact: the regular headers as a list, sent in this order (lower-cased) instead of
        ordered_headers(headers)."""
        with self.cond:
            if self.closed:
                raise H2Error("connection closed")
            sid = self.conn.get_next_available_stream_id()
            self.streams[sid] = _Stream()
            hdrs = [(":method", method), (":path", path), (":authority", self.host), (":scheme", "https")]
            regular = ([(k.lower(), str(v)) for k, v in exact] if exact is not None
                       else ordered_headers(headers, own_first))
            self.conn.send_headers(sid, hdrs + regular, end_stream=end_stream)
            self.sock.sendall(self.conn.data_to_send())
            self.last_used = time.monotonic()
            return sid

    def send(self, sid: int, data: bytes, end_stream: bool = False, timeout: float | None = None) -> None:
        view = memoryview(data)
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while True:
                if self.closed:
                    raise H2Error("connection closed")
                window = min(self.conn.local_flow_control_window(sid), self.conn.max_outbound_frame_size)
                if len(view) and window <= 0:
                    left = None if deadline is None else deadline - time.monotonic()
                    if left is not None and left <= 0:
                        raise H2Error("write timeout")
                    self.cond.wait(left)
                    continue
                n = min(window, len(view))
                last = n == len(view)
                self.conn.send_data(sid, bytes(view[:n]), end_stream=end_stream and last)
                self.sock.sendall(self.conn.data_to_send())
                view = view[n:]
                if last:
                    break
            self.last_used = time.monotonic()

    def wait(self, sid: int, pred, timeout: float | None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            s = self.streams[sid]
            while not pred(s):
                if s.error is not None:
                    raise s.error
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    raise socket.timeout("read timeout")
                self.cond.wait(left)
            return s

    def take(self, sid: int) -> bytes:
        with self.cond:
            s = self.streams[sid]
            out = bytes(s.data)
            s.data.clear()
            return out

    def finish(self, sid: int, reset: bool = False) -> None:
        with self.cond:
            s = self.streams.pop(sid, None)
            if reset and s is not None and not s.ended and not self.closed:
                try:
                    self.conn.reset_stream(sid)
                    self.sock.sendall(self.conn.data_to_send())
                except Exception:                              # noqa: BLE001
                    pass
            self.last_used = time.monotonic()

    def close(self) -> None:
        with self.cond:
            if not self.closed:
                try:
                    self.conn.close_connection()
                    self.sock.sendall(self.conn.data_to_send())
                except Exception:                              # noqa: BLE001
                    pass
            self.closed = True
            self.cond.notify_all()
        try:
            self.sock.close()
        except Exception:                                      # noqa: BLE001
            pass


class Response:
    def __init__(self, status: int, headers: list, content: bytes):
        self.status_code = status
        self.headers = {k: v for k, v in headers if not k.startswith(":")}
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")


def _read_timeout(timeout) -> float | None:
    if timeout is None:
        return None
    if hasattr(timeout, "read"):
        return timeout.read
    return float(timeout)


class DuplexStream:
    """The push stream: send() / recv(timeout) / close(), as push.PushListener uses it."""

    def __init__(self, conn: H2Conn, sid: int, status: int):
        self.conn, self.sid, self.status = conn, sid, status

    def send(self, data: bytes) -> None:
        from h2.exceptions import ProtocolError
        try:
            self.conn.send(self.sid, data)
        except ProtocolError as e:      # e.g. StreamClosedError: the server ended the stream (an
            raise H2Error(f"push stream closed ({type(e).__name__})") from e    # IOException in OkHttp)

    def recv(self, timeout: float | None) -> bytes | None:
        try:
            s = self.conn.wait(self.sid, lambda s: s.data or s.ended, timeout)
        except socket.timeout:
            return None
        except OSError:
            return b""
        data = self.conn.take(self.sid)
        return data if data else (b"" if s.ended else None)

    def close(self) -> None:
        self.conn.finish(self.sid, reset=True)


class OkHttpH2Client:
    def __init__(self, headers: dict | None = None, connect=None):
        self.headers = dict(headers or {})
        self._connect = connect or (lambda host, port: H2Conn(host, port))
        self._lock = threading.Lock()
        self._pool: dict[tuple[str, int], H2Conn] = {}

    def connection(self, host: str, port: int = 443) -> H2Conn:
        with self._lock:
            c = self._pool.get((host, port))
            busy = c is not None and bool(c.streams)
            if c is not None and (c.closed or (not busy and time.monotonic() - c.last_used > KEEP_ALIVE_S)):
                c.close()
                c = None
            if c is None:
                c = self._connect(host, port)
                self._pool[(host, port)] = c
            return c

    def _split(self, url: str):
        u = urlsplit(url)
        return u.hostname, u.port or 443, u.path + ("?" + u.query if u.query else "")

    def post(self, url: str, content: bytes = b"", headers: dict | None = None, timeout=None) -> Response:
        host, port, path = self._split(url)
        h = {**self.headers, **(headers or {})}
        h["content-length"] = str(len(content or b""))
        h.setdefault("accept-encoding", "gzip")
        conn = self.connection(host, port)
        sid = conn.open(path, h, end_stream=not content)
        try:
            if content:
                conn.send(sid, content, end_stream=True, timeout=_read_timeout(timeout))
            s = conn.wait(sid, lambda s: s.ended, _read_timeout(timeout))
            body = bytes(s.data)
            if dict(s.headers).get("content-encoding", "").lower() == "gzip" and body:
                body = gzip.decompress(body)
            return Response(s.status or 0, s.headers, body)
        finally:
            conn.finish(sid, reset=False)

    def post_exact(self, url: str, content: bytes, headers: list, timeout=None) -> Response:
        """A POST on the shared connection with exactly `headers` (list of (name, value)) in that
        order, none of the client defaults added: an OkHttp request with no bb0.h tags (bb0.h$b adds
        nothing) whose BridgeInterceptor output the caller already wrote (s44.c, the OBS copy). The
        body is un-gzipped when the server gzipped it and the caller asked for gzip."""
        host, port, path = self._split(url)
        conn = self.connection(host, port)
        sid = conn.open(path, {}, end_stream=not content, exact=list(headers))
        try:
            if content:
                conn.send(sid, content, end_stream=True, timeout=_read_timeout(timeout))
            s = conn.wait(sid, lambda s: s.ended, _read_timeout(timeout))
            body = bytes(s.data)
            if dict(s.headers).get("content-encoding", "").lower() == "gzip" and body:
                body = gzip.decompress(body)
            return Response(s.status or 0, s.headers, body)
        finally:
            conn.finish(sid, reset=False)

    def get(self, url: str, headers: list, timeout=None) -> Response:
        """A body-less GET on the shared connection with exactly `headers` (list of (name, value)) in
        that order: an OkHttp request whose builder set every header itself (bb0.j / jm6.a). The
        body is not decompressed here (the app sets Accept-Encoding itself, so OkHttp leaves the
        body alone and the caller decodes it, yy3.a)."""
        host, port, path = self._split(url)
        conn = self.connection(host, port)
        sid = conn.open(path, {}, end_stream=True, method="GET", exact=list(headers))
        try:
            s = conn.wait(sid, lambda s: s.ended, _read_timeout(timeout))
            return Response(s.status or 0, s.headers, bytes(s.data))
        finally:
            conn.finish(sid, reset=False)

    def open_duplex(self, url: str, headers: dict, header_timeout: float = 3.0) -> DuplexStream:
        host, port, path = self._split(url)
        conn = self.connection(host, port)
        sid = conn.open(path, dict(headers), end_stream=False, own_first=("x-line-access",))
        try:
            s = conn.wait(sid, lambda s: s.status is not None, header_timeout)
        except BaseException:
            conn.finish(sid, reset=True)
            raise
        return DuplexStream(conn, sid, s.status)

    def close(self) -> None:
        with self._lock:
            for c in self._pool.values():
                c.close()
            self._pool.clear()
