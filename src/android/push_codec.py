"""
LINE for Android 26.19.0 push stream (POST /PUSH/1/subs) — codecs only, no I/O.

The session, the sync loop and the operation handling are in push.py (switched off there: push.ENABLED,
push.OFF_REASON); the local state in local_db.py. What is here was read line by line from the APK and
is covered by tests/test_android_push_offline.py.

Request (classes4 com.linecorp.legy.streaming.h$e)
  POST <legy>/PUSH/1/subs?m=932 over HTTP/2, one duplex stream (mr8.h0: isDuplex), body
  application/octet-stream without a length; x-line-access = the access token; the legy
  interceptor (bb0.h.f tag) adds x-line-application / x-lal / x-lpv / user-agent. Response headers
  within 3 s (bb0.h.e(aVar, 3000)), then no read timeout (streaming.j$a: v().b()).
  m: cb0.i, OR of 1 << (service - 1) over the handlers of cb0.h:
     n51.e (10 OA bot), gk8.g (8 Talk sync), gv7.d (9 LiveTalk), gf6.a (3 Square), cb0.c (6 control).

Frames, both directions (streaming.j$b.a() writes, cb0.u reads):
  u16 length of the payload (big-endian) | u8 packet type | payload. Unknown types are ignored
  (streaming.f.a has 0..4); a payload over 65535 bytes is never sent.

  0 Status          streaming.e  u8 (foreground 0 / background 1), u16 serverPingInterval (s)
  1 Ping            streaming.a  u8 type (NONE 0, ACK 1, ACK_REQUIRED 2), u16 pingId
  2 SignOnRequest   streaming.c  u16 requestId, u8 service, u8 0, u16 payload length, payload
  3 SignOnResponse  streaming.d  u16 (requestId & 0x7FFF) | (isFin ? 0x8000 : 0), payload part
  4 Push            streaming.b  u8 type (NONE 0, ACK 1, ACK_REQUIRED 2), u8 service, i32 pushId,
                                 payload

Session (streaming.j, streaming.k, cb0.u / w / y, cb0.d0)
  * first a Status with the app state and ping_cycle (default 30, h$e$b.f()), again on every
    foreground / background change; sending it counts as ping activity.
  * Ping ACK_REQUIRED from the server → Ping(ACK, same id). Any received Ping is ping activity.
  * no ping activity for ping_cycle * 1000 + 15000 ms (cb0.y, debounce) → the client sends
    Ping(ACK_REQUIRED, id) (ids 1..65535, cb0.d0) and closes the session when the ACK does not
    come within 15 s (cb0.w).
  * SignOnRequest ids 1..32767, from 1, the next free one; at most 5 outstanding ("Too many
    concurrent requests."). SignOnResponse parts are concatenated per id, delivered on isFin.
  * Push: the handler of the service gets the payload; when the service has a handler and the
    type is ACK_REQUIRED the client answers Push(ACK, same service, same pushId, empty payload).
    Talk (8) ignores push payloads (gk8.g.b()); service 6 (cb0.c.b()) reads JSON "retry-after"
    (optInt, -1) and, when >= 0, closes the session and reconnects after that many seconds.

Talk sync inside the stream (gk8.g, gk8.b, gk8.e, cb0.c0)
  request   a SignOnRequest to service 8 whose payload is a standard TCompact call "sync",
            CALL, seqid 1 (a new client per call, org.apache.thrift.m.c), sync_args (jm8.ro)
            {1: SyncRequest (jm8.oh, gk8.g$a.a())}:
              1 lastRevision i64, 2 count i32 = 100 (gk8.n), 3 lastGlobalRevision i64,
              4 lastIndividualRevision i64 (all four always written),
              5 fullSyncRequestReason i32 only when set (sh2.c: initial_full_sync_prepared →
                INITIALIZATION, other_full_sync_requested → OTHER),
              6 lastPartialFullSyncs map<i32, i64> always written, empty when there is nothing.
  answer    the SignOnResponse payload is read with xk8.d (protocol id 0x92, below): message
            type 3 → TApplicationException; seqid must be 1; sync_result (jm8.so) {0 SyncResponse,
            1 TalkException}. SyncResponse (jm8.ph, union): 1 operationResponse {1 operations,
            2 hasMoreOps, 3 globalEvents, 4 individualEvents}, 2 fullSyncResponse {1 reasons,
            2 nextRevision}, 3 partialFullSyncResponse {1 map}.

xk8.d — LINE's compact protocol 0x92 (classes14), reader side as the app runs it
  message   0x92, (type << 5) | 1, varint seqid (no method name), varint N + N bytes of a Huffman
            coded field type stream (bits MSB first, 0 → node*2+1, 1 → node*2+2, emit at a leaf
            and restart; the node is carried across bytes), varint K + K * 17 bytes of a MID
            dictionary (1 byte first character + 16 bytes → 32 lowercase hex digits).
  codes     i32 01, i64 00, dictionary string 100, string 10100, bool 1011, struct 1101,
            list 1100, numeric string 111, i16 1010111, map 1010110, set 1010101, byte 10101001,
            double 10101000.
  struct    readStructBegin reads an unsigned varint64 bit mask of present field ids;
            readFieldBegin takes the next set bit (Java int shift `1 << id`, sign-extended) and
            the next type of the stream; types 16 / 17 are reported as string (11).
  values    i16 / i32 / i64 zigzag varints, bool 1 byte, byte raw, double 8 bytes little-endian,
            string: by the type of the last field read — 16: zigzag delta to the previous numeric
            string of the message, 17: dictionary index, otherwise varint length + UTF-8.
            list / set: (size << 4) | elem (size 15 → varint), map: varint size [+ (k << 4) | v].
            Element type codes as TCompact. A writer leaves i64 fields equal to 0 out entirely.

Missing (why push.ENABLED stays False; details in AUDIT_FULLSYNC_PUSH.md)
  * full sync: a fullSyncResponse makes the app run sh2.e.d(), 18 categories in order (sh2.e.j)
    with their own calls; only its frame (sh2.e / sh2.s / th2.c0) and the chat-list step of the
    message category (am3.b.e / am3.i) are traced. push.py stores the request (full_sync table)
    and stops. initial_full_sync_prepared is set by y95.d.T() (registration bridge), no caller
    on the tablet login path was found; other_full_sync_requested by za5.a.
  * the HTTP/2 duplex stream: push.H2PushConnection (h2 package); its SETTINGS / header order
    are not compared with OkHttp's.
  * failover after failover_threshold (default 3) connection failures: j.c() / g.e() not traced.
  * how long the server holds a sync and what an empty answer looks like.
  * Square (3), LiveTalk (9), OA bot (10) payloads (m=932 announces them).
"""

from __future__ import annotations

import struct
from typing import Iterator

from ..common.thrift.protocol import TCompactProtocol

PUSH_PATH = "/PUSH/1/subs"
# cb0.h order: n51.e, gk8.g, gv7.d, gf6.a, cb0.c
SERVICES = (10, 8, 9, 3, 6)
SERVICE_TALK, SERVICE_SQUARE, SERVICE_CONTROL, SERVICE_LIVETALK, SERVICE_OA = 8, 3, 6, 9, 10
CONTENT_TYPE = "application/octet-stream"
RESPONSE_HEADER_TIMEOUT_MS = 3000                  # bb0.h.e(aVar, 3000)
PING_CYCLE_DEFAULT = 30                            # ping_cycle, h$e$b.f()
PING_ACK_TIMEOUT_MS = 15000                        # cb0.w
MAX_SIGN_ON = 5                                    # cb0.d0
SIGN_ON_IDS = (1, 32767)
PING_IDS = (1, 65535)
SYNC_COUNT = 100                                   # gk8.n.a()
CONNECT_RETRY_MS = 1500                            # h$e.a(): c.a(1500, z)
SESSION_ERROR_DELAY_MS = 10000                     # cb0.a0: g(10000, false)
FAILOVER_THRESHOLD_DEFAULT = 3                     # failover_threshold

T_STATUS, T_PING, T_SIGN_ON_REQUEST, T_SIGN_ON_RESPONSE, T_PUSH = 0, 1, 2, 3, 4
NONE, ACK, ACK_REQUIRED = 0, 1, 2


def subscription_mask(services=SERVICES) -> int:
    """cb0.i: i |= 1 << (service - 1)."""
    m = 0
    for s in services:
        m |= 1 << (s - 1)
    return m


def push_query() -> dict:
    return {"m": str(subscription_mask())}


# ── frames ──

def encode_frame(ptype: int, payload: bytes) -> bytes:
    """streaming.j$b.a(): u16 length | u8 type | payload (over 65535 → not sent)."""
    if len(payload) > 65535:
        raise ValueError(f"Too large payload! size = {len(payload)}")
    return struct.pack(">HB", len(payload), ptype) + payload


class FrameReader:
    """cb0.u: u16 length, u8 type, `length` bytes; feed() bytes as they arrive."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes) -> Iterator[tuple[int, bytes]]:
        self.buf += data
        while len(self.buf) >= 3:
            length, ptype = struct.unpack_from(">HB", self.buf, 0)
            if len(self.buf) < 3 + length:
                break
            payload = bytes(self.buf[3:3 + length])
            del self.buf[:3 + length]
            yield ptype, payload


def status(foreground: bool = True, ping_interval: int = PING_CYCLE_DEFAULT) -> bytes:
    """streaming.e.g2(): u8 (foreground ? 0 : 1), u16 serverPingInterval."""
    return encode_frame(T_STATUS, struct.pack(">BH", 0 if foreground else 1, ping_interval))


def ping(ping_type: int, ping_id: int) -> bytes:
    return encode_frame(T_PING, struct.pack(">BH", ping_type, ping_id))


def sign_on_request(request_id: int, service: int, payload: bytes) -> bytes:
    """streaming.c.g2(): u16 requestId, u8 service, u8 0, u16 payload size, payload."""
    if len(payload) > 65535:
        raise ValueError("SignOn payload too large")
    return encode_frame(T_SIGN_ON_REQUEST, struct.pack(">HBBH", request_id, service, 0, len(payload)) + payload)


def push_ack(service: int, push_id: int) -> bytes:
    """streaming.b(ACK, service, pushId, empty)."""
    return encode_frame(T_PUSH, struct.pack(">BBi", ACK, service, push_id))


def decode_packet(ptype: int, payload: bytes) -> dict | None:
    """The cb0.b parsers of streaming.f.a; None for an unknown type (ignored by the app)."""
    def known(v):
        return v if v in (NONE, ACK, ACK_REQUIRED) else NONE
    if ptype == T_STATUS:
        return {"type": "status", "foreground": payload[0] == 0, "ping_interval": struct.unpack_from(">H", payload, 1)[0]}
    if ptype == T_PING:
        return {"type": "ping", "ping_type": known(payload[0]), "id": struct.unpack_from(">H", payload, 1)[0]}
    if ptype == T_SIGN_ON_REQUEST:
        rid, service, _, n = struct.unpack_from(">HBBH", payload, 0)
        return {"type": "sign_on_request", "id": rid, "service": service, "payload": payload[6:6 + n]}
    if ptype == T_SIGN_ON_RESPONSE:
        v = struct.unpack_from(">H", payload, 0)[0]
        return {"type": "sign_on_response", "id": v & 0x7FFF, "fin": bool(v & 0x8000), "payload": payload[2:]}
    if ptype == T_PUSH:
        ptype_, service, push_id = struct.unpack_from(">BbI", payload, 0)
        push_id = struct.unpack(">i", struct.pack(">I", push_id))[0]
        return {"type": "push", "push_type": known(ptype_), "service": service, "id": push_id, "payload": payload[6:]}
    return None


class IdPool:
    """cb0.d0: ids from `lo` to `hi`, the next free one after the last handed out, at most 5 in use."""

    def __init__(self, lo: int, hi: int, limit: int = MAX_SIGN_ON):
        self.lo, self.hi, self.limit = lo, hi, limit
        self.next = lo
        self.used: set[int] = set()

    def take(self) -> int:
        if len(self.used) >= self.limit:
            raise IOError("Too many concurrent requests.")
        i = self.next
        while i in self.used:
            i = self.lo if i == self.hi else i + 1
        self.used.add(i)
        self.next = self.lo if i == self.hi else i + 1
        return i

    def release(self, i: int) -> bool:
        if i in self.used:
            self.used.discard(i)
            return True
        return False


class SessionState:
    """The packet handling of streaming.j.e(), without I/O. handle() returns
    (frames to send, events); events are ("sign_on", id, payload) for a completed SignOnResponse,
    ("push", service, payload), ("ping_ack", id), ("retry_after", seconds)."""

    def __init__(self, services=SERVICES):
        self.services = set(services)
        self.sign_on = IdPool(*SIGN_ON_IDS)
        self.pings = IdPool(*PING_IDS)
        self.parts: dict[int, bytearray] = {}
        self.ping_activity = 0                      # bumped like cb0.u's StateFlow n

    def request(self, service: int, payload: bytes) -> tuple[int, bytes]:
        rid = self.sign_on.take()
        return rid, sign_on_request(rid, service, payload)

    def client_ping(self) -> tuple[int, bytes]:
        pid = self.pings.take()
        return pid, ping(ACK_REQUIRED, pid)

    def handle(self, ptype: int, payload: bytes) -> tuple[list[bytes], list[tuple]]:
        out, events = [], []
        p = decode_packet(ptype, payload)
        if p is None or p["type"] in ("status", "sign_on_request"):
            return out, events
        if p["type"] == "ping":
            self.ping_activity += 1
            if p["ping_type"] == ACK:
                if self.pings.release(p["id"]):
                    events.append(("ping_ack", p["id"]))
            elif p["ping_type"] == ACK_REQUIRED:
                out.append(ping(ACK, p["id"]))
            return out, events
        if p["type"] == "sign_on_response":
            rid = p["id"]
            if p["fin"]:
                data = bytes(self.parts.pop(rid, b"")) + p["payload"]
                if self.sign_on.release(rid):
                    events.append(("sign_on", rid, data))
            elif rid in self.parts:
                self.parts[rid] += p["payload"]
            else:
                self.parts[rid] = bytearray(p["payload"])
            return out, events
        # push
        service = p["service"]
        if service not in self.services:
            return out, events
        events.append(("push", service, p["payload"]))
        if service == SERVICE_CONTROL:
            seconds = control_retry_after(p["payload"])
            if seconds is not None:
                events.append(("retry_after", seconds))
        if p["push_type"] == ACK_REQUIRED:
            out.append(push_ack(service, p["id"]))
        return out, events


def control_retry_after(payload: bytes) -> int | None:
    """cb0.c.b(): new JSONObject(payload).optInt("retry-after", -1); >= 0 → close and wait."""
    import json
    try:
        value = json.loads(payload.decode("utf-8")).get("retry-after", -1)
        n = int(float(value)) if not isinstance(value, bool) else -1
    except (ValueError, TypeError, AttributeError, UnicodeDecodeError):
        return None
    return n if n >= 0 else None


# ── sync request (TCompact, standard) ──

def sync_request(last_revision: int, last_global_revision: int, last_individual_revision: int,
                 full_sync_reason: int | None = None, last_partial_full_syncs: dict | None = None) -> bytes:
    """gk8.g$a.a() → jm8.oh written by its standard scheme inside sync_args, seqid 1."""
    req = [[10, 1, int(last_revision)], [8, 2, SYNC_COUNT], [10, 3, int(last_global_revision)],
           [10, 4, int(last_individual_revision)]]
    if full_sync_reason is not None:
        req.append([8, 5, int(full_sync_reason)])
    req.append([13, 6, [8, 10, {int(k): int(v) for k, v in (last_partial_full_syncs or {}).items()}]])
    return TCompactProtocol.write_request("sync", [[12, 1, req]], 1)


# ── xk8.d (0x92) ──

PROTOCOL_ID = 0x92
TYPE_I64, TYPE_I32, TYPE_DICT, TYPE_STRING, TYPE_NUMERIC = 10, 8, 17, 11, 16
_CODES = {2: (1, 0, 1, 1), 3: (1, 0, 1, 0, 1, 0, 0, 1), 4: (1, 0, 1, 0, 1, 0, 0, 0), 6: (1, 0, 1, 0, 1, 1, 1),
          8: (0, 1), 10: (0, 0), 11: (1, 0, 1, 0, 0), 12: (1, 1, 0, 1), 13: (1, 0, 1, 0, 1, 1, 0),
          14: (1, 0, 1, 0, 1, 0, 1), 15: (1, 1, 0, 0), 16: (1, 1, 1), 17: (1, 0, 0)}
_LEAF = [0] * 512                                  # xk8.d.x
for _t, _bits in _CODES.items():
    _n = 0
    for _b in _bits:
        _n = _n * 2 + (1 if _b == 0 else 2)
    _LEAF[_n] = _t
_TTYPE_TO_COMPACT = (0, 0, 1, 3, 7, 0, 4, 0, 5, 0, 6, 8, 12, 11, 10, 9)          # xk8.d.w
_COMPACT_TO_TTYPE = {0: 0, 1: 2, 2: 2, 3: 3, 4: 6, 5: 8, 6: 10, 7: 4, 8: 11, 9: 15, 10: 14, 11: 13, 12: 12}
_HEX = "0123456789abcdef"
_M64 = (1 << 64) - 1


def _jbit(s: int) -> int:
    """(long) (1 << s) with Java int shift semantics, as an unsigned 64-bit value."""
    v = (1 << (s & 31)) & 0xFFFFFFFF
    if v & 0x80000000:
        v -= 1 << 32
    return v & _M64


class XkDecodeError(ValueError):
    pass


class XkReader:
    """xk8.d's read side, field for field (r, w, i, x, n, p, k, l, m, f, g, h, v, e)."""

    def __init__(self, data: bytes):
        self.d, self.pos = data, 0
        self.c, self.e = 0, 0                       # current field id, present-field mask
        self.cs: list[int] = []
        self.es: list[int] = []
        self.f = 0                                  # raw type of the last field read
        self.g: list[int] = []
        self.h = 0
        self.k: list[str] = []
        self.m = 0

    def _byte(self) -> int:
        if self.pos >= len(self.d):
            raise XkDecodeError("unexpected end of data")
        b = self.d[self.pos]
        self.pos += 1
        return b

    def _take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.d):
            raise XkDecodeError("unexpected end of data")
        out = self.d[self.pos:self.pos + n]
        self.pos += n
        return out

    def varint32(self) -> int:                      # V(): int, shifts mod 32
        v, shift = 0, 0
        while True:
            b = self._byte()
            v = (v | ((b & 0x7F) << (shift & 31))) & 0xFFFFFFFF
            if not b & 0x80:
                return v
            shift += 7

    def varint64(self) -> int:                      # W(): long
        v, shift = 0, 0
        while True:
            b = self._byte()
            v = (v | ((b & 0x7F) << (shift & 63))) & _M64
            if not b & 0x80:
                return v
            shift += 7

    @staticmethod
    def _signed32(v: int) -> int:
        v &= 0xFFFFFFFF
        return v - (1 << 32) if v & 0x80000000 else v

    def read_message_begin(self) -> tuple[int, int]:
        if self._byte() != PROTOCOL_ID:
            raise XkDecodeError("Expected protocol id 92")
        b = self._byte()
        if b & 31 != 1:
            raise XkDecodeError(f"Expected version 1 but got {b & 31}")
        mtype = (b >> 5) & 3
        seqid = self._signed32(self.varint32())
        self.m, self.h = 0, 0
        n = self._signed32(self.varint32())
        bits = self._take(n) if n > 0 else b""
        self.g, node = [], 0
        for byte in bits:
            mask = 0x80
            for _ in range(8):
                node = node * 2 + (2 if byte & mask else 1)
                if node >= len(_LEAF):
                    raise XkDecodeError("bad type stream")
                if _LEAF[node]:
                    self.g.append(_LEAF[node])
                    node = 0
                mask >>= 1
        count = self._signed32(self.varint32())
        self.k = []
        for _ in range(max(count, 0)):
            raw = self._take(17)
            self.k.append(chr(raw[0]) + "".join(_HEX[(x >> 4) & 15] + _HEX[x & 15] for x in raw[1:]))
        return mtype, seqid

    def read_struct_begin(self) -> None:            # w()
        self.cs.append(self.c)
        self.c = 0
        self.es.append(self.e)
        self.e = self.varint64()

    def read_struct_end(self) -> None:              # x()
        self.c = self.cs.pop()
        self.e = self.es.pop()

    def read_field_begin(self) -> tuple[int, int]:  # i(): (type, id), type 0 = STOP
        s = self.c
        if s > 63 or (self.e >> s) == 0:
            return 0, 0
        while s <= 63:
            if self.e & _jbit(s):
                self.c = s
                break
            s += 1
        if self.h >= len(self.g):
            raise XkDecodeError("type stream exhausted")
        t = self.g[self.h]
        self.h += 1
        self.f = t
        fid = self.c
        self.c = fid + 1
        return (11 if t in (16, 17) else t), fid

    def read_bool(self) -> bool:
        return self._byte() == 1

    def read_byte(self) -> int:
        b = self._byte()
        return b - 256 if b > 127 else b

    def read_i16(self) -> int:
        v = self.varint32()
        r = (-(v & 1)) ^ (v >> 1)
        r &= 0xFFFF
        return r - 0x10000 if r & 0x8000 else r

    def read_i32(self) -> int:
        v = self.varint32()
        return self._signed32((-(v & 1)) ^ (v >> 1))

    def read_i64(self) -> int:
        v = self.varint64()
        r = ((-(v & 1)) ^ (v >> 1)) & _M64
        return r - (1 << 64) if r & (1 << 63) else r

    def read_double(self) -> float:
        return struct.unpack("<d", self._take(8))[0]

    def read_string(self):
        """v(): numeric (16) → str, dictionary (17) → str, otherwise the raw bytes (UTF-8 for
        strings; binary fields read the same bytes through e())."""
        if self.f == 16:
            self.m = (self.m + self.read_i64())
            self.m = ((self.m + (1 << 63)) & _M64) - (1 << 63)
            return str(self.m)
        if self.f == 17:
            i = self._signed32(self.varint32())
            if not 0 <= i < len(self.k):
                raise XkDecodeError("dictionary index out of range")
            return self.k[i]
        n = self._signed32(self.varint32())
        return self._take(n) if n > 0 else b""

    def read_list_begin(self) -> tuple[int, int]:   # n()
        b = self._byte()
        size = (b >> 4) & 15
        if size == 15:
            size = self._signed32(self.varint32())
        return self._etype(b & 15), size

    def read_map_begin(self) -> tuple[int, int, int]:   # p()
        size = self._signed32(self.varint32())
        b = self._byte() if size != 0 else 0
        return self._etype((b >> 4) & 15), self._etype(b & 15), size

    @staticmethod
    def _etype(code: int) -> int:
        if code not in _COMPACT_TO_TTYPE:
            raise XkDecodeError(f"don't know what type: {code}")
        return _COMPACT_TO_TTYPE[code]

    # generic (schema-less) reading, as {field id: value}
    def read_value(self, t: int):
        if t == 2:
            return self.read_bool()
        if t == 3:
            return self.read_byte()
        if t == 4:
            return self.read_double()
        if t == 6:
            return self.read_i16()
        if t == 8:
            return self.read_i32()
        if t == 10:
            return self.read_i64()
        if t == 11:
            return self.read_string()
        if t == 12:
            return self.read_struct()
        if t == 13:
            kt, vt, n = self.read_map_begin()
            out = {}
            for _ in range(n):
                k = self.read_value(kt)
                out[k] = self.read_value(vt)
            return out
        if t in (14, 15):
            et, n = self.read_list_begin()
            return [self.read_value(et) for _ in range(n)]
        raise XkDecodeError(f"cannot read type {t}")

    def read_struct(self) -> dict:
        self.read_struct_begin()
        out = {}
        while True:
            t, fid = self.read_field_begin()
            if t == 0:
                break
            out[fid] = self.read_value(t)
        self.read_struct_end()
        return out


def decode_message(data: bytes) -> tuple[int, int, dict]:
    """(message type, seqid, result struct as {field id: value})."""
    r = XkReader(data)
    mtype, seqid = r.read_message_begin()
    return mtype, seqid, r.read_struct()


class SyncError(Exception):
    def __init__(self, kind: str, code=None, message: str = ""):
        self.kind, self.code, self.message = kind, code, message
        super().__init__(f"sync {kind}: code={code} {message}".strip())


def decode_sync_result(data: bytes) -> dict:
    """org.apache.thrift.m.b("sync", so) + gk8.e: message type 3 → TApplicationException,
    seqid != 1 → out of sequence, field 1 → TalkException, field 0 → SyncResponse (raw ids)."""
    mtype, seqid, res = decode_message(data)
    if mtype == 3:
        msg = res.get(1)
        raise SyncError("TApplicationException", res.get(2),
                        msg.decode("utf-8", "replace") if isinstance(msg, bytes) else (msg or ""))
    if seqid != 1:
        raise SyncError("out of sequence", message=f"expected 1 but got {seqid}")
    if isinstance(res.get(0), dict):
        return res[0]
    exc = res.get(1)
    if isinstance(exc, dict):
        reason = exc.get(2)
        raise SyncError("TalkException", exc.get(1),
                        reason.decode("utf-8", "replace") if isinstance(reason, bytes) else (reason or ""))
    raise SyncError("unknown result", message="sync failed: unknown result")


# ── 0x92 writer (the app's writer side, xk8.d M/R/D/H/X/S/N) — used to build test vectors ──

class XkWriter:
    """Mirror of xk8.d's write side. Values are given with their Thrift types:
    struct = [(field id, type, value), ...], list / set = (elem type, [items]),
    map = (key type, value type, {k: v})."""

    def __init__(self):
        self.out = bytearray()
        self.n = bytearray()
        self.bits: list[int] = []
        self.dict: dict[str, int] = {}
        self.m = 0
        self.p: dict[int, list[int]] = {}
        self.o: list[int] = []
        self.f = 0
        self.c = 0
        self.e = 0
        self.cs: list[int] = []
        self.es: list[int] = []

    @staticmethod
    def _varint(v: int, bits: int) -> bytes:
        v &= (1 << bits) - 1
        out = bytearray()
        while v & ~0x7F:
            out.append((v & 0x7F) | 0x80)
            v >>= 7
        out.append(v)
        return bytes(out)

    def _z(self, t: int) -> None:
        self.bits += _CODES[t]

    def message_begin(self, mtype: int, seqid: int) -> None:
        self.out += bytes([PROTOCOL_ID, ((mtype << 5) & 0xE0) | 1]) + self._varint(seqid, 32)

    def struct_begin(self) -> None:                 # R()
        self.cs.append(self.c)
        self.c = 0
        self.es.append(self.e)
        self.e = 0
        self.o.append(len(self.n))

    def struct_end(self) -> None:                   # S()
        pos = self.o.pop()
        self.p.setdefault(pos, []).append(self.e)
        self.c = self.cs.pop()
        self.e = self.es.pop()

    def field_begin(self, t: int, fid: int) -> None:    # D()
        self.f, self.c = t, fid
        if fid > 63:
            raise ValueError(" field id exceeded the max: 63")
        if t == 10:
            return
        if t != 11:
            self._z(t)
        self.e |= _jbit(fid)

    def i64(self, v: int) -> None:                  # H()
        zz = ((v >> 63) ^ (v << 1)) & _M64
        if self.f != 10:
            self.n += self._varint(zz, 64)
            return
        if v == 0:
            return
        self._z(10)
        self.e |= _jbit(self.c)
        self.n += self._varint(zz, 64)

    def i32(self, v: int) -> None:
        self.n += self._varint(((v >> 31) ^ (v << 1)) & 0xFFFFFFFF, 32)

    def string(self, s) -> None:                    # Q() / z() → X()
        b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
        kind = 11
        if self.f == 11:
            if b:
                kind = 16
                for idx, ch in enumerate(b):
                    if len(b) > 18 or (not 49 <= ch <= 57 and (ch != 48 or idx == 0)):
                        if len(b) != 33 or (idx != 0 and not (48 <= ch <= 57 or 97 <= ch <= 102)):
                            kind = 11
                            break
                        kind = 17
            self._z(kind)
        if kind == 16:
            j = 0
            for ch in b:
                j = j * 10 + (ch - 48)
            self.i64(j - self.m)
            self.m = j
        elif kind == 17:
            key = b.decode("latin-1")
            if key not in self.dict:
                self.dict[key] = len(self.dict)
                self.n += self._varint(self.dict[key], 32)
            else:
                self.n += self._varint(self.dict[key], 32)
        else:
            self.n += self._varint(len(b), 32) + b

    def value(self, t: int, v) -> None:
        if t == 2:
            self.n.append(1 if v else 0)
        elif t == 3:
            self.n.append(v & 0xFF)
        elif t == 4:
            self.n += struct.pack("<d", v)
        elif t in (6, 8):
            self.i32(v)
        elif t == 10:
            self.i64(v)
        elif t == 11:
            self.string(v)
        elif t == 12:
            self.struct(v)
        elif t in (14, 15):
            et, items = v
            if len(items) <= 14:
                self.n.append(_TTYPE_TO_COMPACT[et] | (len(items) << 4))
            else:
                self.n.append(_TTYPE_TO_COMPACT[et] | 0xF0)
                self.n += self._varint(len(items), 32)
            for item in items:
                self.value(et, item)
        elif t == 13:
            kt, vt, d = v
            if not d:
                self.n.append(0)
            else:
                self.n += self._varint(len(d), 32)
                self.n.append(_TTYPE_TO_COMPACT[vt] | (_TTYPE_TO_COMPACT[kt] << 4))
                for k, val in d.items():
                    self.value(kt, k)
                    self.value(vt, val)
        else:
            raise ValueError(f"type {t}")

    def struct(self, fields) -> None:
        self.struct_begin()
        for fid, t, v in fields:
            self.field_begin(t, fid)
            self.value(t, v)
        self.struct_end()

    def message_end(self) -> bytes:                 # N()
        nbytes = (len(self.bits) + 7) // 8
        packed = bytearray(nbytes)
        for i, bit in enumerate(self.bits):
            if bit:
                packed[i // 8] |= 1 << (7 - i % 8)
        out = bytearray(self.out) + self._varint(nbytes, 32) + packed + self._varint(len(self.dict), 32)
        for key in self.dict:
            raw = key.encode("latin-1")
            out.append(raw[0])
            out += bytes(int(raw[1 + 2 * i:3 + 2 * i], 16) for i in range(16))
        prev = 0
        for pos in sorted(self.p):
            out += self.n[prev:pos]
            for mask in reversed(self.p[pos]):
                out += self._varint(mask, 64)
            prev = pos
        out += self.n[prev:]
        return bytes(out)


def encode_message(mtype: int, seqid: int, fields) -> bytes:
    w = XkWriter()
    w.message_begin(mtype, seqid)
    w.struct(fields)
    return w.message_end()
