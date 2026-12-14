"""
LINE for Android's compact message protocol: plain text on /CA5, Letter Sealing text / location
on /ECA5. Everything here was read from jp.naver.line.android 26.19.0:

  routing   yk8.a.c(nd) (classes13; jadx output is broken, the fallback instructions are used):
              messageRelationType (22) or appExtensionType (25) set                → not compact
              contentMetadata present and one of
                RICHMENU_CHECK true ("true" any case, or "1")           eh8.b.b()
                MENTION with at least one mentionee                     ne8.e.b()
                STICON_OWNERSHIP present ("" or a JSON array)           eh8.b.w()
                NOTIFICATION_DISABLED true (Boolean.parseBoolean)        eh8.b.c()
                PREMIUM_MUTE_MESSAGE true ("true" any case, or "1")     eh8.b.b()          → not compact
              metadata e2eeVersion 1 or 2 (lh8.l.e / l.c):
                contentType IMAGE / VIDEO / AUDIO / FILE                                  → not compact
                contentType LOCATION                                         → E2EE_LOCATION_V1 (6)
                anything else                                                → E2EE_TEXT_V1 (5)
              contentType NONE (0) and no location                           → TEXT_V2 (2)
              contentType STICKER                                            → STICKER_V2 (4)
              anything else                                                                → not compact
            LegacyTalkServiceClientImpl.S() (classes.dex) + its switch map LegacyTalkServiceClientImpl$c
            (classes13): TEXT_V2 → L2() on /CA5, E2EE_TEXT_V1 / E2EE_LOCATION_V1 → K2() on /ECA5,
            everything else (STICKER_V2 included) → sendMessage on /S4.

  body      no TMessage header, no struct / field headers: the TCompact primitives of vs8.c
            written back to back (classes14 vs8.c):
              B(byte)        one raw byte                                  W()
              G(int)         zigzag varint32: Z((i >> 31) ^ (i << 1))
              F(short)       zigzag varint:   Z((s >> 31) ^ (s << 1))
              z(ByteBuffer)  varint length (not zigzag) + the bytes        Z(remaining) + write
            L2() (/CA5):  B(2) B(toType) G(seq) 16×B(to hex) z(text with BOM) F(emoticon version)
            K2() (/ECA5): B(5|6) B(toType) G(seq) 16×B(to hex) B(e2eeVersion) z(chunk0) z(chunk1)
                          z(chunk2) G(chunks[3].getInt() senderKeyId) G(chunks[4].getInt() receiverKeyId)
            toType   yk8.a.e(to): first character 'c' GROUP 2, 'r' ROOM 1, 'm' SQUARE_CHAT 4,
                     'p' SQUARE_MEMBER 5, 's' SQUARE 3, 't' SQUARE_THREAD 7, 'v' BOT 6, else USER 0
                     (jm8.kd values)
            to hex   Integer.parseInt(to.substring(i*2+1, i*2+3), 16) for i in 0..15
            text     yk8.a.a(): UTF-8 when its length <= the UTF-16BE length, as EF BB BF + UTF-8,
                     otherwise FE FF + UTF-16BE (yk8.a$b)
            emoticon yk8.a.d(): d26.a.parseVersionStr(metadata EMTVER) → V1..V4 = 1..4, else 1
            e2eeVersion  lh8.l.d() = yg8.b version of metadata "e2eeVersion" (1 / 2)

  headers   x-lai: <seq> is the only extra header (map2.put("x-lai", ...); cVarD.i(map2)); the rest
            is the normal legy request (vk8.c.flush(): application/x-thrift, x-line-access
            MANDATORY, interceptor headers). First send: no query (kk8.e4: q == 0 → EMPTY_MAP); an
            E2EE resend builds a new kk8.e4 (lh8.k.f()), so it has no query either.

  response  jp.naver.line.android.thrift.client.impl.f3 case 8 (recv_sendMessageForLineCompactProtocol),
            read straight from the protocol (no readMessageBegin, no result struct):
              readBool (1 byte, == 1 is true)
              false → readI32 (zigzag) = TalkException code (jm8.l9)
              true  → readI32 (discarded), readI64 message id, readI64 createdTime (zigzag varints)
"""

from __future__ import annotations

import json
import re

PATH_PLAIN = "/CA5"                 # ua0.a.COMPACT_PLAIN_MESSAGE
PATH_E2EE = "/ECA5"                 # ua0.a.COMPACT_E2EE_MESSAGE

NOT_COMPACT = -1                    # yk8.a$c
TEXT_V2 = 2
STICKER_V2 = 4
E2EE_TEXT_V1 = 5
E2EE_LOCATION_V1 = 6

CT_NONE, CT_IMAGE, CT_VIDEO, CT_AUDIO, CT_STICKER, CT_FILE, CT_LOCATION = 0, 1, 2, 3, 7, 14, 15   # jm8.p7

BOM_UTF8 = b"\xef\xbb\xbf"
BOM_UTF16BE = b"\xfe\xff"

_MID = re.compile(r"^.[0-9A-Fa-f]{32}")
_JAVA_INT = re.compile(r"^[+-]?[0-9]+$")


class CompactError(Exception):
    """A compact send the app would not make (or a reply that cannot be read)."""


# ── vs8.c primitives ──

def varint(n: int) -> bytes:
    """vs8.c.Z(int): unsigned varint of a 32-bit value (>>> 7)."""
    n &= 0xFFFFFFFF
    out = bytearray()
    while n & ~0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def zigzag32(i: int) -> int:
    """(i >> 31) ^ (i << 1) on a Java int."""
    if not -2 ** 31 <= i < 2 ** 31:
        raise CompactError(f"{i} does not fit a Java int")
    return ((i << 1) ^ (i >> 31)) & 0xFFFFFFFF


def write_i32(i: int) -> bytes:
    """vs8.c.G(int)."""
    return varint(zigzag32(i))


def write_i16(s: int) -> bytes:
    """vs8.c.F(short): the short is widened to int, then the same zigzag varint."""
    if not -2 ** 15 <= s < 2 ** 15:
        raise CompactError(f"{s} does not fit a Java short")
    return varint(zigzag32(s))


def write_binary(b: bytes) -> bytes:
    """vs8.c.z(ByteBuffer): varint(remaining) + bytes."""
    return varint(len(b)) + bytes(b)


# ── yk8.a helpers ──

def to_type(to: str) -> int:
    """yk8.a.e(): kd value from the first character (case-sensitive, like the app)."""
    if not to:
        return 0
    return {"c": 2, "m": 4, "p": 5, "v": 6, "r": 1, "s": 3, "t": 7}.get(to[0], 0)


def mid_bytes(to: str) -> bytes:
    """The 16 bytes after the first character: parseInt(substring(i*2+1, i*2+3), 16), i = 0..15."""
    if not isinstance(to, str) or not _MID.match(to):
        raise CompactError(f"chat id {to!r} is not one letter + 32 hex digits")
    return bytes(int(to[i * 2 + 1:i * 2 + 3], 16) for i in range(16))


def encode_text(text: str) -> bytes:
    """yk8.a.a(): BOM + UTF-8, or BOM + UTF-16BE when that is strictly shorter."""
    utf8 = text.encode("utf-8")
    utf16 = text.encode("utf-16-be")
    if len(utf8) <= len(utf16):
        return BOM_UTF8 + utf8
    return BOM_UTF16BE + utf16


# le7.a.C0391a.e(text) with d26.b's patterns (Java regex over UTF-16 surrogate pairs = code points)
_EMO_ANY = re.compile("[\U00100000-\U00100077]|[\U00100078-\U0010008B]|[\U0010008C-\U001000FF]|"
                      "([\U00100100-\U0010FFFE])([\U00100100-\U0010FFFE])([^\n\r\u0085\u2028\u2029]*?)\U0010FFFF")
_EMO_V4 = re.compile("([\U00100100-\U0010FFFE])([\U00100100-\U0010FFFE])([^\n\r\u0085\u2028\u2029]*?)\U0010FFFF")
_EMO_V3 = re.compile("[\U0010008C-\U001000FF]")
_EMO_V2 = re.compile("[\U00100078-\U0010008B]")


def text_emoticon_version(text: str) -> int | None:
    """le7.a.C0391a.e(): null when the text has no LINE emoticon (d26.b.e); else V4 for a sticon
    sequence (two U+100100..U+10FFFE then U+10FFFF, d26.b.c), V3 for U+10008C..U+1000FF, V2 for
    U+100078..U+10008B, V1 otherwise (U+100000..U+100077). Java's `.` matches no line
    terminator (\\n \\r U+0085 U+2028 U+2029)."""
    if not text or not _EMO_ANY.search(text):
        return None
    if _EMO_V4.search(text):
        return 4
    if _EMO_V3.search(text):
        return 3
    return 2 if _EMO_V2.search(text) else 1


def emoticon_version(meta: dict | None) -> int:
    """yk8.a.d(): EMTVER parsed as a Java int and matched to d26.a V1..V4, else 1."""
    v = (meta or {}).get("EMTVER")
    if isinstance(v, str) and _JAVA_INT.match(v):
        n = int(v)
        if n in (1, 2, 3, 4):
            return n
    return 1


def e2ee_version(meta: dict | None) -> int | None:
    """lh8.l.c(): metadata "e2eeVersion" as a strict decimal, 1 or 2, else None (UNKNOWN)."""
    v = (meta or {}).get("e2eeVersion")
    if isinstance(v, str) and re.fullmatch(r"[0-9]+", v) and int(v) in (1, 2):
        return int(v)
    return None


def _flag(meta: dict, key: str) -> bool:
    """eh8.b.b(): Boolean.parseBoolean(value) or value == "1"."""
    v = meta.get(key)
    return isinstance(v, str) and (v.lower() == "true" or v == "1")


def _parse_bool(meta: dict, key: str) -> bool:
    """eh8.b.c() + ke2.a.a(): Boolean.parseBoolean(value)."""
    v = meta.get(key)
    return isinstance(v, str) and v.lower() == "true"


def _has_mention(meta: dict) -> bool:
    """ne8.e.b(): a JSON object whose MENTIONEES array has at least one entry. The per-entry parser
    (ne8.a.a) was not traced, so a MENTION value that is not the shape we write is refused."""
    v = meta.get("MENTION")
    if v is None or v == "":
        return False
    try:
        obj = json.loads(v)
    except (TypeError, ValueError):
        obj = None
    if not isinstance(obj, dict) or "MENTIONEES" not in obj:
        raise CompactError("MENTION metadata is not {\"MENTIONEES\": [...]}; how the app routes it is unknown")
    entries = obj["MENTIONEES"]
    if not isinstance(entries, list):
        raise CompactError("MENTION metadata MENTIONEES is not a list")
    if entries and not all(isinstance(e, dict) and ("M" in e or "A" in e) for e in entries):
        raise CompactError("MENTION metadata has entries the app's parser was not checked for")
    return bool(entries)


def _has_sticon_ownership(meta: dict) -> bool:
    """eh8.b.w(): non-null for "" or a JSON array (unparseable → null)."""
    v = meta.get("STICON_OWNERSHIP")
    if v is None:
        return False
    if v == "":
        return True
    try:
        parsed = json.loads(v)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, list):
        return True
    raise CompactError("STICON_OWNERSHIP metadata is not a JSON array; how the app routes it is unknown")


def classify(msg: dict) -> int:
    """yk8.a.c() for a Message dict (names as in structs.MESSAGE_WRITE), after encryption."""
    if msg.get("messageRelationType") is not None or msg.get("appExtensionType") is not None:
        return NOT_COMPACT
    meta = msg.get("contentMetadata")
    if meta is not None:
        if (_flag(meta, "RICHMENU_CHECK") or _has_mention(meta) or _has_sticon_ownership(meta)
                or _parse_bool(meta, "NOTIFICATION_DISABLED") or _flag(meta, "PREMIUM_MUTE_MESSAGE")):
            return NOT_COMPACT
    ct = msg.get("contentType")
    if e2ee_version(meta) is not None:
        if ct is None:
            raise CompactError("encrypted message without contentType")      # the app would NPE
        if ct in (CT_IMAGE, CT_VIDEO, CT_AUDIO, CT_FILE):
            return NOT_COMPACT
        return E2EE_LOCATION_V1 if ct == CT_LOCATION else E2EE_TEXT_V1
    ct = CT_NONE if ct is None else ct
    if ct == CT_NONE:
        return TEXT_V2 if msg.get("location") is None else NOT_COMPACT
    if ct == CT_STICKER:
        return STICKER_V2
    return NOT_COMPACT


# ── bodies ──

def text_v2_body(seq: int, to: str, text: str, meta: dict | None) -> bytes:
    """LegacyTalkServiceClientImpl.L2()."""
    if text is None:
        raise CompactError("TEXT_V2 needs a text")
    return (bytes([TEXT_V2, to_type(to)]) + write_i32(seq) + mid_bytes(to)
            + write_binary(encode_text(text)) + write_i16(emoticon_version(meta)))


def _key_id(chunk: bytes) -> int:
    """ByteBuffer.getInt() at position 0: big-endian signed int of the first 4 bytes."""
    if len(chunk) < 4:
        raise CompactError("key id chunk shorter than 4 bytes")
    return int.from_bytes(chunk[:4], "big", signed=True)


def e2ee_body(type_id: int, seq: int, to: str, meta: dict | None, chunks: list[bytes]) -> bytes:
    """LegacyTalkServiceClientImpl.K2()."""
    if type_id not in (E2EE_TEXT_V1, E2EE_LOCATION_V1):
        raise CompactError(f"type {type_id} is not an E2EE compact type")
    version = e2ee_version(meta)
    if version is None:
        raise CompactError("no e2eeVersion 1 / 2 in the metadata")
    if len(chunks) < 5:
        raise CompactError("an encrypted message has 5 chunks")
    chunks = [bytes(c) for c in chunks]
    return (bytes([type_id, to_type(to)]) + write_i32(seq) + mid_bytes(to) + bytes([version])
            + write_binary(chunks[0]) + write_binary(chunks[1]) + write_binary(chunks[2])
            + write_i32(_key_id(chunks[3])) + write_i32(_key_id(chunks[4])))


# ── response (f3 case 8) ──

class _Reader:
    def __init__(self, data: bytes):
        self.data, self.pos = bytes(data), 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise CompactError("compact reply ended early")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def varint(self) -> int:
        n = shift = 0
        while True:
            b = self.byte()
            n |= (b & 0x7F) << shift
            if not b & 0x80:
                return n
            shift += 7
            if shift > 63:
                raise CompactError("compact reply varint too long")

    def i32(self) -> int:
        n = self.varint() & 0xFFFFFFFF
        v = (n >> 1) ^ -(n & 1)
        return v - 2 ** 32 if v >= 2 ** 31 else v

    def i64(self) -> int:
        n = self.varint() & 0xFFFFFFFFFFFFFFFF
        v = (n >> 1) ^ -(n & 1)
        return v - 2 ** 64 if v >= 2 ** 63 else v


def parse_reply(data: bytes) -> dict:
    """{"ok": True, "id": str, "createdTime": int} or {"ok": False, "code": int}."""
    r = _Reader(data)
    if r.byte() != 1:                               # readBool: g() == 1
        return {"ok": False, "code": r.i32()}
    r.i32()                                          # read and dropped by the app
    msg_id = r.i64()
    created = r.i64()
    return {"ok": True, "id": str(msg_id), "createdTime": created}
