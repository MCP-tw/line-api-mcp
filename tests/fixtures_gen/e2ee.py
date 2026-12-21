import base64
import copy
import hashlib
import itertools
import json
import tempfile
from pathlib import Path

from _out import write

from src.android import e2ee as A
from src.native import e2ee as E

ME, PEER, OTHER, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "c" * 32, "c" + "d" * 32
KEY_IDS = {ME: 11, PEER: 22, OTHER: 33}
PRIV = {m: hashlib.sha256(m.encode()).digest() for m in KEY_IDS}
PUB = {m: E.public_of(p) for m, p in PRIV.items()}
GROUP_PRIV = hashlib.sha256(b"group").digest()


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        return b64(bytes(v))
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    return v


def deterministic_random():
    counter = itertools.count(1)
    E.os.urandom = lambda n: bytes((next(counter) * 31 + i) % 256 for i in range(n))
    keys = itertools.count(1)
    A.generate_key = lambda: (lambda p: (p, E.public_of(p)))(hashlib.sha256(b"gen%d" % next(keys)).digest())


def public_key(mid):
    return {"keyId": KEY_IDS[mid], "keyData": b64(PUB[mid])}


def group_key(receiver, receiver_key_id=None, creator=OTHER, gid=7, wrapped=None, spec=2):
    shared = E.shared_secret(PRIV[creator], PUB[receiver])
    return {"keyVersion": 1, "groupKeyId": gid, "creator": creator, "creatorKeyId": KEY_IDS[creator],
            "receiver": receiver, "receiverKeyId": receiver_key_id or KEY_IDS[receiver],
            "encryptedSharedKey": b64(wrapped or E.wrap_group_key(shared, GROUP_PRIV)),
            "allowedTypes": [0, 15], "specVersion": spec}


class TalkError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"code={code}")


class Device:
    def __init__(self, d: Path):
        self.e2ee_keys_file = d / "android_e2ee_keys.json"
        self.tokens_file = d / "android_tokens.json"


class FakeClient:
    platform = "android"
    e2ee_policy = None

    def __init__(self, mid, responses, d: Path):
        self.mid, self.responses, self.calls, self.counters = mid, responses, [], {}
        self.device = Device(d)

    def next_counter(self, key, start=1, max_value=2 ** 31 - 1):
        n = self.counters.get(key, start - 1) + 1
        self.counters[key] = start if n > max_value else n
        return self.counters[key]

    def _answer(self, name, *args):
        self.calls.append([name, *jsonable(list(args))])
        r = self.responses[name].pop(0)
        if "err" in r:
            raise TalkError(r["err"])
        return copy.deepcopy(r["ok"])

    def negotiate_e2ee_public_key(self, mid):
        return self._answer("negotiateE2EEPublicKey", mid)

    def get_e2ee_public_key(self, mid, ver, kid):
        return self._answer("getE2EEPublicKey", mid, ver, kid)

    def get_last_e2ee_public_keys(self, chat):
        return self._answer("getLastE2EEPublicKeys", chat)

    def get_last_e2ee_group_shared_key(self, ver, chat):
        return self._answer("getLastE2EEGroupSharedKey", ver, chat)

    def get_e2ee_group_shared_key(self, ver, chat, gid):
        return self._answer("getE2EEGroupSharedKey", ver, chat, gid)

    def register_e2ee_group_key(self, ver, chat, mids, kids, wrapped):
        self.calls.append(["registerE2EEGroupKey", ver, chat, list(mids), list(kids)])
        r = self.responses["registerE2EEGroupKey"].pop(0)
        if "err" in r:
            raise TalkError(r["err"])
        i = mids.index(self.mid)
        return {"keyVersion": 1, "creator": self.mid, "creatorKeyId": KEY_IDS[self.mid], "receiver": self.mid,
                "receiverKeyId": kids[i], "encryptedSharedKey": wrapped[i], **r["echo"]}


def manager(mid, responses, d: Path):
    keys = {m: {str(KEY_IDS[m]): {"keyId": KEY_IDS[m], "privateKey": b64(PRIV[m]), "publicKey": b64(PUB[m])}}
            for m in KEY_IDS}
    (d / "android_e2ee_keys.json").write_text(json.dumps(keys))
    return A.AndroidE2EE(FakeClient(mid, responses, d))


def summary(msg):
    chunks = [E._b(c) for c in msg.get("chunks") or []]
    out = {"contentMetadata": msg.get("contentMetadata"), "keys": sorted(msg)}
    if chunks:
        out["chunkLens"] = [len(c) for c in chunks]
        out["keyIds"] = [int.from_bytes(c, "big", signed=True) for c in chunks[3:5]]
        if msg["contentMetadata"].get("e2eeVersion") == "2":
            out["seq"] = int.from_bytes(chunks[2][:8], "big")
    return out


def run_op(e, op):
    kind = op["op"]
    if kind == "negotiate":
        return e.negotiate(op["chat"], force=op.get("force", False))
    if kind == "fetch_public_key":
        return e.fetch_public_key(op["mid"], op["keyId"])["keyData"]
    if kind == "fetch_group_key":
        return e.fetch_group_key(op["chat"], op["groupKeyId"])["private"]
    if kind == "register":
        sk = e.register_group_key(op["chat"])
        return None if sk is None else {k: sk[k] for k in ("groupKeyId", "receiverKeyId")}
    if kind == "mark_plain":
        return e.mark_plain(op["chat"])
    if kind == "drop_own_key":
        return e.drop_own_key()
    if kind == "encrypt":
        return summary(e.encrypt_message(copy.deepcopy(op["message"])))
    if kind == "decrypt":
        out = e.decrypt_messages([copy.deepcopy(op["message"])])[0]
        return {k: out.get(k) for k in ("text", "location", "contentMetadata", "chunks", "_e2eeError") if k in out}
    raise AssertionError(kind)


def scenario(name, ops, responses, mid=ME):
    deterministic_random()
    with tempfile.TemporaryDirectory() as d:
        e = manager(mid, copy.deepcopy(responses), Path(d))
        results = []
        for op in ops:
            if op["op"] == "reload":
                client = e.client
                e = A.AndroidE2EE(client)
                results.append({"op": op, "calls": []})
                continue
            start = len(e.client.calls)
            res = {"op": op}
            try:
                res["result"] = jsonable(run_op(e, op))
            except Exception as ex:
                res["error"] = str(ex)
                res["errorKind"] = type(ex).__name__
            res["calls"] = e.client.calls[start:]
            results.append(res)
        state = {chat: info for chat, info in e._negotiation.items()}
        return {"name": name, "mid": mid, "responses": responses, "results": results,
                "negotiation": state, "counters": e.client.counters}


def encrypted(sender, msg, info, d: Path, pk_of):
    deterministic_random()
    e = manager(sender, {}, d)
    to = msg["to"]
    if to[0] == "u":
        e._add_public_key(to, pk_of(to), info["allowedTypes"], info["specVersion"])
    else:
        e._store_group_key(to, {"groupKeyId": info["keyId"]}, GROUP_PRIV)
    e._set_state(to, info)
    return e, e.encrypt_message(copy.deepcopy(msg))


def body_cases():
    captured = []
    real_v1, real_v2 = E.encrypt_v1, E.encrypt_v2
    E.encrypt_v1 = lambda shared, pt, salt=None: (captured.append(pt), real_v1(shared, pt, salt))[1]
    E.encrypt_v2 = lambda shared, pt, aad, seq, salt=None: (captured.append(pt), real_v2(shared, pt, aad, seq, salt))[1]
    km = b64(bytes(range(32)))
    messages = [
        {"contentType": 0, "text": "嗨 1:1 / slash \u2028 sep \u2029 end", "contentMetadata": {}},
        {"contentType": 0, "text": "line1\nline2\ttab \"q\" \\ \x01", "contentMetadata": {"REPLACE": json.dumps({"sticon": {"resources": [{"S": 0, "E": 2}]}})}},
        {"contentType": 0, "text": "", "contentMetadata": {"REPLACE": "not json"}},
        {"contentType": 15, "location": {"title": "台北 101", "address": "信義路/五段", "latitude": 25.033964, "longitude": 121.564472}, "contentMetadata": {}},
        {"contentType": 1, "contentMetadata": {"ENC_KM": km, "FILE_NAME": "a.jpg"}},
        {"contentType": 14, "contentMetadata": {"ENC_KM": km, "FILE_NAME": "報告/v2.pdf", "FILE_SIZE": "10"}},
    ]
    out = []
    try:
        with tempfile.TemporaryDirectory() as d:
            for spec in (1, 2):
                for to in (PEER, GROUP):
                    for m in messages:
                        msg = {"from": ME, "to": to, "toType": 0 if to[0] == "u" else 2, "id": "local-1", **m}
                        info = {"specVersion": spec, "allowedTypes": [0, 1, 2, 3, 14, 15],
                                "keyId": KEY_IDS[to] if to[0] == "u" else 7}
                        captured.clear()
                        e, enc = encrypted(ME, msg, info, Path(d), public_key)
                        dec = e.decrypt_message(copy.deepcopy(enc))
                        out.append({"spec": spec, "message": msg, "plaintext": captured[0].decode(),
                                    "encrypted": jsonable(enc),
                                    "decrypted": jsonable(dec)})
    finally:
        E.encrypt_v1, E.encrypt_v2 = real_v1, real_v2
    return out


def primitives():
    a, b = PRIV[ME], PRIV[PEER]
    shared = E.shared_secret(a, PUB[PEER])
    assert shared == E.shared_secret(b, PUB[ME])
    pt = '{"text":"hello native"}'.encode()
    salt8, salt16 = bytes(range(8)), bytes(range(16, 32))
    _, ct1, mac = E.encrypt_v1(shared, pt, salt8)
    aad = E.v2_aad(PEER, ME, 11, 22, 0)
    E.os.urandom = lambda n: b"\xa1\xb2\xc3\xd4"[:n]
    _, ct2, nonce = E.encrypt_v2(shared, pt, aad, 42, salt16)
    wrapped = E.wrap_group_key(shared, GROUP_PRIV)
    errors = {}
    for name, fn in [("v1_mac", lambda: E.decrypt_v1(shared, salt8, ct1, bytes(16))),
                     ("v2_auth", lambda: E.decrypt_v2(shared, salt16, ct2[:-1] + bytes([ct2[-1] ^ 1]), nonce, aad)),
                     ("unwrap_length", lambda: E.unwrap_group_key(shared, E.wrap_group_key(shared, b"short"))),
                     ("unwrap_padding", lambda: E.unwrap_group_key(shared, bytes(32))),
                     ("unwrap_block", lambda: E.unwrap_group_key(shared, bytes(20)))]:
        try:
            fn()
        except Exception as ex:
            errors[name] = str(ex)
    return {"a_private": a.hex(), "b_private": b.hex(), "a_public": PUB[ME].hex(), "b_public": PUB[PEER].hex(),
            "shared": shared.hex(), "plaintext": pt.hex(), "v1": {"salt": salt8.hex(), "ct": ct1.hex(), "mac": mac.hex()},
            "v2": {"to": PEER, "from": ME, "sender_key_id": 11, "receiver_key_id": 22, "content_type": 0,
                   "aad": aad.hex(), "sequence": 42, "salt": salt16.hex(), "nonce": nonce.hex(), "ct": ct2.hex()},
            "group": {"private": GROUP_PRIV.hex(), "wrapped": wrapped.hex()}, "errors": errors}


def scenarios():
    text = lambda to, t="hi": {"from": ME, "to": to, "toType": 0 if to[0] == "u" else 2,  # noqa: E731
                               "contentType": 0, "text": t, "contentMetadata": {}}
    neg = {"ok": {"allowedTypes": [0, 15], "publicKey": public_key(PEER), "specVersion": 2}}
    peer_pk = {"ok": public_key(PEER)}
    other_pk = {"ok": public_key(OTHER)}
    with tempfile.TemporaryDirectory() as d:
        from_peer = encrypted(PEER, {**text(ME, "從 peer 來"), "from": PEER},
                              {"specVersion": 2, "allowedTypes": [0, 15], "keyId": 11}, Path(d), public_key)[1]
        from_peer_v1 = encrypted(PEER, {**text(ME, "v1 來"), "from": PEER},
                                 {"specVersion": 1, "allowedTypes": [0, 15], "keyId": 11}, Path(d), public_key)[1]
        from_other = encrypted(OTHER, {**text(GROUP, "群組"), "from": OTHER},
                               {"specVersion": 2, "allowedTypes": [0, 15], "keyId": 7}, Path(d), public_key)[1]
    tampered = copy.deepcopy(from_peer)
    tampered["contentType"] = 15
    sticker = {"from": ME, "to": PEER, "toType": 0, "contentType": 7, "contentMetadata": {"STKID": "1"}}
    image_plain = {"from": ME, "to": PEER, "toType": 0, "contentType": 1, "contentMetadata": {}}
    return [
        scenario("negotiate_user", [{"op": "negotiate", "chat": PEER}, {"op": "negotiate", "chat": PEER},
                                    {"op": "reload"}, {"op": "negotiate", "chat": PEER},
                                    {"op": "negotiate", "chat": PEER, "force": True}],
                 {"negotiateE2EEPublicKey": [neg, neg]}),
        scenario("negotiate_user_plain", [{"op": "negotiate", "chat": PEER}, {"op": "encrypt", "message": text(PEER)}],
                 {"negotiateE2EEPublicKey": [{"ok": {"allowedTypes": []}}]}),
        scenario("negotiate_user_error", [{"op": "negotiate", "chat": PEER}, {"op": "negotiate", "chat": PEER}],
                 {"negotiateE2EEPublicKey": [{"err": 81}, neg]}),
        scenario("negotiate_group_existing", [{"op": "negotiate", "chat": GROUP},
                                              {"op": "encrypt", "message": text(GROUP)},
                                              {"op": "reload"}, {"op": "encrypt", "message": text(GROUP)}],
                 {"getLastE2EEGroupSharedKey": [{"ok": group_key(ME)}], "getE2EEPublicKey": [other_pk]}),
        scenario("negotiate_group_register", [{"op": "negotiate", "chat": GROUP},
                                              {"op": "encrypt", "message": text(GROUP)}],
                 {"getLastE2EEGroupSharedKey": [{"err": 5}],
                  "getLastE2EEPublicKeys": [{"ok": {m: public_key(m) for m in (ME, PEER, OTHER)}}],
                  "registerE2EEGroupKey": [{"echo": {"groupKeyId": 9, "allowedTypes": [0, 15], "specVersion": 1}}]}),
        scenario("negotiate_group_foreign_receiver", [{"op": "negotiate", "chat": GROUP}],
                 {"getLastE2EEGroupSharedKey": [{"ok": group_key(ME, receiver_key_id=99)}],
                  "getLastE2EEPublicKeys": [{"ok": {m: public_key(m) for m in (ME, OTHER)}}],
                  "registerE2EEGroupKey": [{"echo": {"groupKeyId": 8, "allowedTypes": [0], "specVersion": 2}}]}),
        scenario("register_retry_plain", [{"op": "negotiate", "chat": GROUP}, {"op": "encrypt", "message": text(GROUP)}],
                 {"getLastE2EEGroupSharedKey": [{"err": 5}],
                  "getLastE2EEPublicKeys": [{"ok": {m: public_key(m) for m in (ME, PEER)}}],
                  "registerE2EEGroupKey": [{"err": 98}]}),
        scenario("register_no_members", [{"op": "register", "chat": GROUP}], {"getLastE2EEPublicKeys": [{"ok": {}}]}),
        scenario("register_updates_peer_key", [{"op": "negotiate", "chat": PEER}, {"op": "register", "chat": GROUP}],
                 {"negotiateE2EEPublicKey": [{"ok": {"allowedTypes": [0], "publicKey": {**public_key(PEER), "keyId": 21}}}],
                  "getLastE2EEPublicKeys": [{"ok": {m: public_key(m) for m in (PEER, ME)}}],
                  "registerE2EEGroupKey": [{"echo": {"groupKeyId": 3, "allowedTypes": [0, 15]}}]}),
        scenario("register_own_key_mismatch", [{"op": "register", "chat": GROUP}],
                 {"getLastE2EEPublicKeys": [{"ok": {ME: {**public_key(ME), "keyId": 12}, PEER: public_key(PEER)}}]}),
        scenario("public_key_negative_cache", [{"op": "fetch_public_key", "mid": PEER, "keyId": 22},
                                               {"op": "fetch_public_key", "mid": PEER, "keyId": 22},
                                               {"op": "fetch_public_key", "mid": OTHER, "keyId": 33},
                                               {"op": "fetch_public_key", "mid": OTHER, "keyId": 33},
                                               {"op": "fetch_public_key", "mid": ME, "keyId": 11},
                                               {"op": "drop_own_key"},
                                               {"op": "fetch_public_key", "mid": PEER, "keyId": 22}],
                 {"getE2EEPublicKey": [{"err": 5}, {"err": 81}, other_pk, peer_pk]}),
        scenario("group_key_my_key_missing", [{"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7},
                                              {"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7}],
                 {"getE2EEGroupSharedKey": [{"ok": group_key(ME, receiver_key_id=99)}]}),
        scenario("group_key_creator_unavailable", [{"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7},
                                                   {"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7}],
                 {"getE2EEGroupSharedKey": [{"ok": group_key(ME)}], "getE2EEPublicKey": [{"err": 9}]}),
        scenario("group_key_undecryptable", [{"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7},
                                             {"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7}],
                 {"getE2EEGroupSharedKey": [{"ok": group_key(ME, wrapped=bytes(48))}], "getE2EEPublicKey": [other_pk]}),
        scenario("group_key_fetch", [{"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7},
                                     {"op": "fetch_group_key", "chat": GROUP, "groupKeyId": 7}],
                 {"getE2EEGroupSharedKey": [{"ok": group_key(ME)}], "getE2EEPublicKey": [other_pk]}),
        scenario("decrypt", [{"op": "decrypt", "message": jsonable(from_peer)},
                             {"op": "decrypt", "message": jsonable(from_peer_v1)},
                             {"op": "decrypt", "message": jsonable(tampered)},
                             {"op": "decrypt", "message": jsonable(from_other)},
                             {"op": "decrypt", "message": {**jsonable(from_peer), "contentType": 7}},
                             {"op": "decrypt", "message": {**jsonable(from_peer), "chunks": jsonable(from_peer["chunks"][:4])}},
                             {"op": "decrypt", "message": text(PEER)}],
                 {"getE2EEPublicKey": [peer_pk, other_pk], "getE2EEGroupSharedKey": [{"ok": group_key(ME)}]}),
        scenario("sticker_and_counter", [{"op": "encrypt", "message": sticker}, {"op": "encrypt", "message": text(PEER)},
                                         {"op": "encrypt", "message": image_plain},
                                         {"op": "encrypt", "message": {**text(PEER), "contentType": 15, "text": None,
                                                                       "location": {"title": "x"}}},
                                         {"op": "mark_plain", "chat": PEER}, {"op": "encrypt", "message": text(PEER)}],
                 {"negotiateE2EEPublicKey": [neg]}),
    ]


if __name__ == "__main__":
    write("e2ee.json", {"accounts": {m: {"keyId": KEY_IDS[m], "private": b64(PRIV[m])} for m in KEY_IDS},
                        "primitives": primitives(), "bodies": body_cases(), "scenarios": scenarios()})
