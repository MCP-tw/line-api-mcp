"""
What the app's OkHttp 5.5.1 ("okhttp/5.5.1", jd14 mr8 / wr8 / rr8) puts on an HTTP/2 connection, for
the push stream's own connection (push.H2PushConnection).

Connection start (rr8.l, jd14 rr8/l.java:300-334): the client preface, one SETTINGS frame with only
INITIAL_WINDOW_SIZE (4) = 16777216 (wr8.n: `zVar.b(4, 16777216)`, n.java:459-461; written for the
set bits only, rr8.l:314-323), then WINDOW_UPDATE on stream 0 by 16777216 - 65535.

HPACK (wr8.e.b.d(), jd14 wr8/e.java:328-410), header names lower-cased (x()):
  * an exact static match is only looked for in entries 2..7 (:method / :path / :scheme), plus
    exact / name matches in the dynamic table → indexed (0x80, 7-bit index);
  * a name in neither table → 0x40 literal name + value, added to the dynamic table;
  * a known name → pseudo headers other than :authority: literal without indexing (4-bit prefix,
    0x00); everything else literal with incremental indexing (6-bit, 0x40), added;
  * strings Huffman coded only when that is shorter (e.c()), else raw.
  * a pending table size change (server SETTINGS_HEADER_TABLE_SIZE, w.a(): min(value, 16384)) is
    emitted first as 0x20 updates.
"""

from __future__ import annotations

from hpack.huffman_constants import REQUEST_CODES, REQUEST_CODES_LENGTH
from hpack.table import HeaderTable

INITIAL_WINDOW_SIZE = 16777216            # wr8.n
DEFAULT_WINDOW = 65535
SETTINGS = {4: INITIAL_WINDOW_SIZE}
STATIC = [(n, v) for n, v in HeaderTable.STATIC_TABLE]
NAME_FIRST_INDEX: dict[bytes, int] = {}
for _i, (_n, _v) in enumerate(STATIC):
    NAME_FIRST_INDEX.setdefault(_n, _i)


def preface_settings() -> bytes:
    """Client preface and SETTINGS {4: 16777216}, as rr8.l writes them."""
    import struct
    payload = b"".join(struct.pack(">HI", k, v) for k, v in SETTINGS.items())
    frame = struct.pack(">I", len(payload))[1:] + bytes([4, 0]) + struct.pack(">I", 0) + payload
    return b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + frame


def window_update() -> bytes:
    """WINDOW_UPDATE stream 0 by 16777216 - 65535 (rr8.l:331-333)."""
    import struct
    return struct.pack(">I", 4)[1:] + bytes([8, 0]) + struct.pack(">I", 0) + \
        struct.pack(">I", INITIAL_WINDOW_SIZE - DEFAULT_WINDOW)


def _b(x) -> bytes:
    return x if isinstance(x, bytes) else str(x).encode("utf-8")


class OkHttpHpackEncoder:
    """Drop-in for hpack.Encoder inside h2 (encode(headers) and header_table_size)."""

    def __init__(self):
        self.dynamic: list[tuple[bytes, bytes]] = []     # newest first
        self.size = 0
        self.max_size = 4096
        self._pending = False
        self._smallest = None

    # h2 sets this when the server's SETTINGS_HEADER_TABLE_SIZE arrives (w.a())
    @property
    def header_table_size(self) -> int:
        return self.max_size

    @header_table_size.setter
    def header_table_size(self, value: int) -> None:
        v = min(int(value), 16384)
        if v != self.max_size:
            if v < self.max_size:
                self._smallest = v if self._smallest is None else min(self._smallest, v)
            self._pending = True
            self.max_size = v
            self._evict()

    def _evict(self) -> None:
        while self.size > self.max_size and self.dynamic:
            n, v = self.dynamic.pop()
            self.size -= len(n) + len(v) + 32

    def _add(self, n: bytes, v: bytes) -> None:
        sz = len(n) + len(v) + 32
        if sz > self.max_size:
            self.dynamic.clear()
            self.size = 0
            return
        self.dynamic.insert(0, (n, v))
        self.size += sz
        self._evict()

    @staticmethod
    def _int(out: bytearray, i: int, prefix_max: int, flags: int) -> None:
        if i < prefix_max:
            out.append(i | flags)
            return
        out.append(flags | prefix_max)
        i -= prefix_max
        while i >= 128:
            out.append(128 | (i & 127))
            i >>= 7
        out.append(i)

    def _str(self, out: bytearray, s: bytes) -> None:
        bits = sum(REQUEST_CODES_LENGTH[c] for c in s)
        n = (bits + 7) >> 3
        if n >= len(s):
            self._int(out, len(s), 127, 0)
            out += s
            return
        acc = nbits = 0
        enc = bytearray()
        for c in s:
            acc = (acc << REQUEST_CODES_LENGTH[c]) | REQUEST_CODES[c]
            nbits += REQUEST_CODES_LENGTH[c]
            while nbits >= 8:
                nbits -= 8
                enc.append((acc >> nbits) & 0xFF)
        if nbits:
            enc.append(((acc << (8 - nbits)) | (0xFF >> nbits)) & 0xFF)
        self._int(out, len(enc), 127, 128)
        out += enc

    def encode(self, headers, huffman: bool = True) -> bytes:
        out = bytearray()
        if self._pending:
            if self._smallest is not None and self._smallest < self.max_size:
                self._int(out, self._smallest, 31, 32)
            self._pending, self._smallest = False, None
            self._int(out, self.max_size, 31, 32)
        for h in headers:
            name, value = _b(h[0]).lower(), _b(h[1])
            exact = name_idx = -1
            first = NAME_FIRST_INDEX.get(name)
            if first is not None:
                name_idx = first + 1
                if 2 <= name_idx < 8:
                    if STATIC[first][1] == value:
                        exact = name_idx
                    elif STATIC[name_idx][1] == value:
                        exact = first + 2
            if exact == -1:
                for pos, (n, v) in enumerate(self.dynamic, start=1):
                    if n == name:
                        if v == value:
                            exact = len(STATIC) + pos
                            break
                        if name_idx == -1:
                            name_idx = len(STATIC) + pos
            if exact != -1:
                self._int(out, exact, 127, 128)
            elif name_idx == -1:
                out.append(64)
                self._str(out, name)
                self._str(out, value)
                self._add(name, value)
            elif name.startswith(b":") and name != b":authority":
                self._int(out, name_idx, 15, 0)
                self._str(out, value)
            else:
                self._int(out, name_idx, 63, 64)
                self._str(out, value)
                self._add(name, value)
        return bytes(out)
