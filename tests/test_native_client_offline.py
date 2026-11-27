"""NativeClient offline: a fake legy decodes each TCompact request and answers it.

Checks method names / argument field ids (read from the app binary), TalkService path discovery,
token refresh on 119, E2EE send (encrypted chunks on the wire) + decrypt on receive, reply /
mention metadata, read receipts and sync long polling. No network.
"""
import base64
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.native import config, e2ee as E, keychain as KC  # noqa: E402
from src.native.client import NativeClient  # noqa: E402
from src.native.transport import NativeTransport  # noqa: E402
from src.thrift import types  # noqa: E402
from src.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402

ME, PEER = "u" + "a" * 32, "u" + "b" * 32
b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731


def _fields(w, fields):
    """Like _write_struct_fields but writes bytes values of string fields as raw binary."""
    for ftype, fid, v in fields:
        if ftype == 11 and isinstance(v, (bytes, bytearray)):
            w.write_field_begin(types.BINARY, fid)
            w.write_binary(bytes(v))
        elif ftype == 12:
            w.write_field_begin(types.STRUCT, fid)
            w.write_struct_begin()
            _fields(w, v)
            w.write_field_stop()
            w.write_struct_end()
        elif ftype == 15 and v[0] == 12:
            w.write_field_begin(types.LIST, fid)
            w.write_list_begin(types.STRUCT, len(v[1]))
            for item in v[1]:
                w.write_struct_begin()
                _fields(w, item)
                w.write_field_stop()
                w.write_struct_end()
        else:
            _write_struct_fields(w, [[ftype, fid, v]])


def reply(name, fields):
    w = TCompactProtocol.Writer()
    w.write_message_begin(name, types.REPLY, 0)
    _fields(w, fields)
    w.write_field_stop()
    return w.getvalue()


def message_fields(m):
    f = [[11, 1, m["from"]], [11, 2, m["to"]], [8, 3, 0], [11, 4, m["id"]], [10, 5, 1700000000000],
         [8, 15, m.get("contentType", 0)], [13, 18, [11, 11, m.get("contentMetadata") or {}]]]
    if m.get("text"):
        f.append([11, 10, m["text"]])
    if m.get("chunks"):
        f.append([15, 20, [11, m["chunks"]]])
    return f


class Resp:
    def __init__(self, content=b"", status=200):
        self.content, self.status_code, self.text = content, status, ""


class FakeLegy:
    def __init__(self, me_keys, peer_keys):
        self.calls = []
        self.me_keys, self.peer_keys = me_keys, peer_keys       # (kid, priv, pub)
        self.sent = []
        self.token_valid = "OLD"
        self.sync_round = 0

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        args = _read_struct(r)
        path = url.split("legy.line-apps.com", 1)[1]
        self.calls.append((path, name, args, dict(headers or {})))
        if path == config.TOKEN_REFRESH_PATH:
            assert name == "refresh" and args[1][1] == b"REFRESH"
            self.token_valid = "NEW"
            return Resp(reply(name, [[12, 0, [[11, 1, "NEW"], [10, 2, 3600], [11, 5, "REFRESH2"]]]]))
        if path not in ("/S4", config.SYNC_PATH):
            return Resp(status=403)
        if headers.get("x-line-access") != self.token_valid:
            return Resp(reply(name, [[12, 1, [[8, 1, 119], [11, 2, "token expired"]]]]))
        h = getattr(self, "on_" + name)
        return Resp(reply(name, h(args)))

    def on_getProfile(self, a):
        assert a[1] == 0
        return [[12, 0, [[11, 1, ME], [11, 20, "我"]]]]

    def on_negotiateE2EEPublicKey(self, a):
        assert a[2] == PEER.encode()
        kid, _, pub = self.peer_keys
        return [[12, 0, [[15, 1, [8, [0, 15]]], [12, 2, [[8, 1, 1], [8, 2, kid], [11, 4, pub]]], [8, 3, 2]]]]

    def on_getE2EEPublicKey(self, a):
        assert a[2] == PEER.encode() and a[3] == 1 and a[4] == self.peer_keys[0]
        return [[12, 0, [[8, 1, 1], [8, 2, self.peer_keys[0]], [11, 4, self.peer_keys[2]]]]]

    def on_sendMessage(self, a):
        assert isinstance(a[1], int) and 2 in a
        m = a[2]
        self.sent.append(m)
        return [[12, 0, [[11, 1, ME], [11, 2, m[2].decode()], [11, 4, "1234567890"], [10, 5, 1700000000001]]]]

    def on_sendChatChecked(self, a):
        assert a[2] == PEER.encode() and a[3] == b"1234567890"
        return []

    def on_unsendMessage(self, a):
        assert a[2] == b"1234567890"
        return []

    def on_getMessageReadRange(self, a):
        assert a[2] == [b"c" + b"d" * 32] and a[3] == 0
        return [[15, 0, [12, [[[11, 1, "c" + "d" * 32]]]]]]

    def on_getLastOpRevision(self, a):
        return [[10, 0, 500]]

    def on_sync(self, a):
        req = a[1]
        assert req[1] >= 500 and req[2] == 100
        self.sync_round += 1
        if self.sync_round == 1:
            # peer sends us an encrypted message (operation type 26)
            m = self.peer_encrypted
            op = [[10, 1, 501], [10, 2, 1700000000002], [8, 3, 26], [12, 20, message_fields(m)]]
            return [[12, 0, [[12, 1, [[15, 1, [12, [op]]], [2, 2, False]]]]]]
        return [[12, 0, [[12, 1, [[15, 1, [12, []]], [2, 2, False]]]]]]


def make(tmp):
    config.E2EE_KEYS_FILE = tmp / "keys.json"
    me_priv, me_pub = E.generate_key()
    peer_priv, peer_pub = E.generate_key()
    KC.save_keys(ME, {11: {"keyId": 11, "privateKey": b64(me_priv), "publicKey": b64(me_pub)}})
    fake = FakeLegy((11, me_priv, me_pub), (22, peer_priv, peer_pub))
    refreshed = []
    c = NativeClient("OLD", refresh_token="REFRESH", transport=NativeTransport(client=fake),
                     on_token_refresh=refreshed.append)
    return c, fake, refreshed


def test_profile_path_discovery_and_refresh():
    with tempfile.TemporaryDirectory() as d:
        c, fake, refreshed = make(Path(d))
        assert c.mid == ME and c.talk_path == "/S4"
        fake.token_valid = "OTHER"                     # server expires our token
        fake.token_valid = "NEW"
        assert c.get_profile()["displayName"] == "我"   # 119 → refresh → retry
        assert c.access_token == "NEW" and c.refresh_token == "REFRESH2" and refreshed[-1]["accessToken"] == "NEW"


def test_send_e2ee_reply_mention_and_receipts():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.token_valid = "OLD"
        text, meta = c.compose_mentions(["嗨 ", {"mid": PEER, "name": "維尼"}, "你好"])
        sent = c.send_message(PEER, text, metadata=meta, reply_to="99")
        wire = fake.sent[-1]
        assert 10 not in wire and len(wire[20]) == 5                         # text only inside chunks
        assert wire[18][b"e2eeVersion"] == b"2" and b"MENTION" in wire[18]
        assert wire[21] == b"99" and wire[22] == 3 and wire[24] == 1          # reply
        assert sent["id"] == "1234567890"
        # the peer can decrypt what we sent (shared = X25519(peer priv, my pub))
        kid, ppriv, _ = fake.peer_keys
        chunks = wire[20]
        shared = E.shared_secret(ppriv, fake.me_keys[2])
        aad = E.v2_aad(PEER, ME, 11, 22, 0)
        assert b"\xe7\xb6\xad\xe5\xb0\xbc" in E.decrypt_v2(shared, chunks[0], chunks[1], chunks[2], aad)  # "維尼"
        c.send_chat_checked(PEER, "1234567890")
        c.unsend_message("1234567890")
        assert c.get_message_read_range(["c" + "d" * 32])[0]["chatId"] == "c" + "d" * 32


def test_sync_receives_and_decrypts():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.token_valid = "OLD"
        kid, ppriv, ppub = fake.peer_keys
        shared = E.shared_secret(ppriv, fake.me_keys[2])
        salt, ct, nonce = E.encrypt_v2(shared, '{"text":"收到了嗎"}'.encode(), E.v2_aad(ME, PEER, 22, 11, 0), 1)
        fake.peer_encrypted = {"from": PEER, "to": ME, "id": "777", "contentMetadata": {"e2eeVersion": "2"},
                               "chunks": [salt, ct, nonce, E.be4(22), E.be4(11)]}
        got = []

        def on_op(op):
            got.append(op)
            c.stop()
        c.listen(on_op)
        assert got[0]["type"] == 26 and got[0]["message"]["text"] == "收到了嗎"
        sync_call = [x for x in fake.calls if x[1] == "sync"][0]
        assert sync_call[0] == config.SYNC_PATH and sync_call[2][1][1] == 500


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native client offline tests passed")
