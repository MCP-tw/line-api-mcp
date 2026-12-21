from _out import write

from src.common.thrift import types
from src.common.thrift.protocol import TBinaryProtocol, TCompactProtocol, ThriftException
from src.native.media import talk_meta


def compact_fixture() -> dict:
    w = TCompactProtocol.Writer()
    w.write_message_begin("getProfile", types.CALL, 1)
    w.write_struct_begin()
    w.write_field_begin(types.I32, 1)
    w.write_i32(2)
    w.write_field_begin(types.I64, 2)
    w.write_i64(-123456789012345)
    w.write_bool_field(3, True)
    w.write_bool_field(4, False)
    w.write_field_begin(types.BINARY, 5)
    w.write_string("你好 LINE")
    w.write_field_begin(types.BINARY, 25)
    w.write_binary(bytes([0, 1, 0xFE, 0xFF]))
    w.write_field_begin(types.I16, 26)
    w.write_i16(-32000)
    w.write_field_begin(types.BYTE, 27)
    w.write_byte(-5)
    w.write_field_begin(types.DOUBLE, 28)
    w.write_double(3.141592653589793)
    w.write_field_begin(types.LIST, 29)
    w.write_list_begin(types.I32, 3)
    for x in (0, -1, 150):
        w.write_i32(x)
    w.write_field_begin(types.MAP, 30)
    w.write_map_begin(types.BINARY, types.I32, 2)
    w.write_string("a")
    w.write_i32(1)
    w.write_string("b")
    w.write_i32(-2)
    w.write_field_stop()
    w.write_struct_end()
    w.write_message_end()
    complex_hex = w.getvalue().hex()

    sync = TCompactProtocol.write_request(
        "sync", [[12, 1, [[10, 1, 12345], [8, 2, 100], [10, 3, 0], [10, 4, 99], [13, 6, [8, 10, {1: 500}]]]]], 1)

    w2 = TCompactProtocol.Writer()
    w2.write_list_begin(types.I32, 16)
    for i in range(16):
        w2.write_i32(i)

    return {"complex_message_hex": complex_hex, "write_request_sync_hex": sync.hex(),
            "large_list_hex": w2.getvalue().hex()}


def compact_reply(name: str, msg_type: int, fields: list) -> bytes:
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, msg_type, 1)
    from src.common.thrift.protocol import _write_struct_fields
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


def decode(reader, data: bytes) -> dict:
    try:
        return {"fields": [[k, jsonable(v)] for k, v in reader(data).items()]}
    except ThriftException as e:
        return {"exception": {"message": e.message if isinstance(e.message, str) else e.message.decode(),
                              "code": e.code, "text": str(e)}}


def binary_fixture() -> dict:
    requests = [
        ("getRSAKeyInfo", [[8, 1, 1]], 0),
        ("loginZ", [[12, 2, [[8, 1, 2], [11, 2, "user@example.com"], [11, 3, ""], [2, 4, True],
                             [11, 5, "1.2.3.4"], [11, 6, "SM-X710"], [11, 8, "端末"], [3, 9, -3],
                             [6, 10, -300], [4, 11, 2.5], [10, 12, -1234567890123]]]], 7),
        ("withCollections", [[13, 1, [11, 8, {"a": 1, "b": -2}]], [15, 2, [11, ["x", "yz"]]],
                             [15, 3, [12, [[[8, 1, 5]], [[11, 2, "s"]]]]], [14, 4, [8, [1, 2]]],
                             [11, 5, None]], 2147483647),
    ]
    return {
        "requests": [{"method": m, "seqid": s, "params": jsonable(p),
                      "hex": TBinaryProtocol.write_request(m, p, s).hex()} for m, p, s in requests],
        "talk_meta": [{"message_id": m, "platform": pf, "value": talk_meta(m, pf)}
                      for m in ("123456789012345", "/a+b") for pf in ("android", "mac")],
    }


def compact_replies() -> list:
    replies = [
        ("getProfile", types.REPLY, [[12, 0, [[11, 1, "u0123"], [11, 20, "Name"], [10, 3, 5]]]]),
        ("getProfile", types.EXCEPTION, [[11, 1, "unknown method"], [8, 2, 1]]),
        ("sendMessage", types.REPLY, [[12, 1, [[8, 1, 10], [11, 2, "AUTHENTICATION_FAILED"]]]]),
    ]
    out = []
    for r in replies:
        raw = compact_reply(*r)
        out.append({"hex": raw.hex(), "decoded": decode(TCompactProtocol.read_response, raw)})
    return out


if __name__ == "__main__":
    write("thrift_compact.json", {**compact_fixture(), "replies": compact_replies()})
    write("thrift_binary.json", binary_fixture())
