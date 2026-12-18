"""NativeClient offline: a fake legy decodes each TCompact request and answers it.

Checks method names / argument field ids (read from the app binary), ProfileService getProfile
on /PFS4, token refresh on 119, X-Line-Next-Access, the Mac Message fields ("l"+UUID id, no
hasContent / sessionId), the persistent reqSeq, E2EE send (encrypted chunks + contentType /
e2eeVersion / e2eeMark) + decrypt on receive, the bounded E2EE error handling, reply / mention
metadata, read receipts (sessionId 0) and sync long polling. No network.
"""
import base64
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.native import config, e2ee as E, keychain as KC  # noqa: E402
from src.native import client as NC  # noqa: E402
from src.native.client import NativeClient, SeqStore  # noqa: E402
from src.native.transport import NativeError, NativeTransport  # noqa: E402
from src.common.thrift import types  # noqa: E402
from src.common.thrift.protocol import TCompactProtocol, _read_struct, _write_struct_fields  # noqa: E402

ME, PEER = "u" + "a" * 32, "u" + "b" * 32
FRIEND2, BOT, BLOCKED = "u" + "f" * 32, "u" + "e" * 32, "u" + "9" * 32
GROUPS = ["c" + c * 32 for c in "1234"]
RELATION_METHODS = {"getUserFriendIds", "getBotFriendIds", "getUserBlockIds", "getBotBlockIds",
                    "getUserRecommendIds", "getContactsV3"}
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
    def __init__(self, content=b"", status=200, headers=None):
        self.content, self.status_code, self.text, self.headers = content, status, "", headers or {}


class FakeLegy:
    def __init__(self, me_keys, peer_keys):
        self.calls = []
        self.me_keys, self.peer_keys = me_keys, peer_keys       # (kid, priv, pub)
        self.sent = []
        self.token_valid = "OLD"
        self.sync_round = 0
        self.send_errors = []          # TalkException codes for the next sendMessage calls
        self.next_access = None        # X-Line-Next-Access to put on the next reply
        self.sync_status = None
        self.timeouts = []
        self.refresh_errors = []       # declared exception codes for the next refresh calls
        self.refresh_issue = None      # tokenIssueTimeEpochSec in the refresh response
        self.retry_after = None        # (status, value): put retry-after on the next reply
        self.path = None
        self.fail_methods = set()      # full sync calls answered with a TalkException
        self.init_full_sync = True     # the initialising /S4 sync answers with fullSyncResponse
        self.config_map = {}           # getConfigurations configMap
        self.barriers = {}             # method → threading.Barrier (proves requests overlap)

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        r = TCompactProtocol.Reader(content)
        name, _, _ = r.read_message_begin()
        args = _read_struct(r)
        path = url.split("legy.line-apps.com", 1)[1]
        self.calls.append((path, name, args, dict(headers or {})))
        self.timeouts.append(timeout)
        self.path = path
        if self.retry_after:
            st, val = self.retry_after
            self.retry_after = None
            return Resp(status=st, headers={"Retry-After": val})
        if path == config.TOKEN_REFRESH_PATH:
            assert name == "refresh" and args[1][1] == b"REFRESH"
            if self.refresh_errors:
                return Resp(reply(name, [[12, 1, [[8, 1, self.refresh_errors.pop(0)], [11, 2, "later"]]]]))
            self.token_valid = "NEW"
            return Resp(reply(name, [[12, 0, [[11, 1, "NEW"], [10, 2, 3600], [11, 5, "REFRESH2"]]
                                      + ([[10, 4, self.refresh_issue]] if self.refresh_issue else [])]]))
        if path == config.SYNC_PATH and self.sync_status:
            return Resp(status=self.sync_status)
        if path == config.SYNC_PATH and getattr(self, "sync_errors", None):
            err = self.sync_errors.pop(0)            # ("status", n) or a TalkException code
            if isinstance(err, tuple):
                return Resp(status=err[1])
            return Resp(reply(name, [[12, 1, [[8, 1, err], [11, 2, "sync"]]]]))
        if path not in ("/S4", "/PFS4", config.SYNC_PATH, "/RE4", "/US4", "/BUDDY4", "/TSHOP4",
                        "/EXT/line-premium/common/thrift/status",
                        "/EXT/line-premium/common/thrift/line-premium-status",
                        "/EXT/line-premium/common/thrift/product-definition"):
            return Resp(status=403)
        assert (path == "/PFS4") == (name in ("getProfile", "getProfiles")), (path, name)
        assert (path == "/RE4") == (name in RELATION_METHODS), (path, name)
        assert (path == "/US4") == (name == "getSetting"), (path, name)
        assert (path == "/BUDDY4") == (name == "getBuddyDetail"), (path, name)
        if headers.get("x-line-access") != self.token_valid:
            return Resp(reply(name, [[12, 1, [[8, 1, 119], [11, 2, "token expired"]]]]))
        if name in self.fail_methods:
            return Resp(reply(name, [[12, 1, [[8, 1, 20], [11, 2, "INTERNAL_ERROR"]]]]))
        if name == "sendMessage" and self.send_errors:
            self.sent.append(args[2])
            self.seqs.append(args[1])
            return Resp(reply(name, [[12, 1, [[8, 1, self.send_errors.pop(0)], [11, 2, "e2ee"]]]]))
        h = getattr(self, "on_" + name)
        hdrs = {}
        if self.next_access:
            hdrs, self.token_valid = {"X-Line-Next-Access": self.next_access}, self.next_access
            self.next_access = None
        return Resp(reply(name, h(args)), headers=hdrs)

    seqs: list

    def on_getProfile(self, a):
        assert a == {1: {}}                            # GetProfileRequest without profileId
        return [[12, 0, [[12, 1, [[11, 1, ME], [11, 20, "我"]]]]]]

    def on_getEncryptedIdentity(self, a):
        assert a == {}
        return [[11, 0, "deadbeef" * 4]]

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
        self.seqs.append(a[1])
        return [[12, 0, [[11, 1, ME], [11, 2, m[2].decode()], [11, 4, "1234567890"], [10, 5, 1700000000001]]]]

    def on_sendChatChecked(self, a):
        assert a[2] == PEER.encode() and a[3] == b"1234567890" and a[4] == 0    # 4 sessionId byte 0
        self.seqs.append(a[1])
        return []

    def on_unsendMessage(self, a):
        assert a[2] == b"1234567890"
        self.unsend_seqs.append(a[1])
        return []

    unsend_seqs: list

    def on_getServerTime(self, a):
        assert a == {}
        return [[10, 0, 1764200000000]]

    def on_getMessageBoxes(self, a):
        # two pages: the first without minChatId (hasNext), the second from the first page's last box
        req = a[2]
        if 1 not in req:
            box = [[11, 1, PEER], [8, 2, 0], [10, 5, 7], [15, 7, [12, [message_fields(
                {"from": PEER, "to": ME, "id": "41", "text": "hi"})]]]]
            return [[12, 0, [[15, 1, [12, [box]]], [2, 2, True]]]]
        assert req[1] == PEER.encode()
        return [[12, 0, [[15, 1, [12, [[[11, 1, GROUPS[0]], [8, 2, 2]]]]], [2, 2, False]]]]

    # ── full sync (src/native/fullsync.py) ──

    def _wait(self, name):
        b = self.barriers.get(name)
        if b:
            b.wait()

    def on_getProfiles(self, a):
        assert a in ({1: {1: 4}}, {1: {1: 2}}), a      # full sync 4; session start (onSessionReady) 2
        return [[12, 0, [[15, 1, [12, [[[11, 1, ME], [11, 12, "JP"], [11, 20, "我"]]]]]]]]

    def on_getSettings(self, a):
        assert a in ({1: 4}, {1: 7}, {1: 2}, {1: 3}), a  # full sync 4; error 7; start 2; ops 3
        self.settings_calls = getattr(self, "settings_calls", []) + [a[1]]
        fields = [[10, 1, 123]]
        if getattr(self, "e2ee_enable", None) is not None:
            fields.append([2, 61, self.e2ee_enable])
        return [[12, 0, fields]]

    def on_getE2EEPublicKeys(self, a):
        assert not a
        return [[15, 0, [12, []]]]

    def on_getSetting(self, a):
        assert set(a) == {2} and set(a[2]) == {1}
        self._wait("getSetting")
        return [[12, 0, [[12, 1, [[10, 2, 1]]]]]]

    def _premium(self, a):
        assert a == {1: {}}                             # 1C 00 00: empty request
        return [[12, 0, [[10, 1, 0]]]]

    on_getPremiumStatus = on_getLinePremiumStatus = on_getDataRetention = _premium
    on_getProductTiersForClient = _premium

    def on_getChatEffectMetaList(self, a):
        return [[12, 0, [[15, 1, [12, []]]]]]

    def on_notifyUpdated(self, a):
        return []

    def on_getSubscriptionStatus(self, a):
        assert a == {2: {}} and self.path == "/TSHOP4"  # 2C 00 00
        return [[12, 0, [[2, 2, False]]]]

    def on_getConfigurations(self, a):
        return [[12, 0, [[10, 1, 77], [13, 2, [11, 11, dict(self.config_map)]]]]]

    def _ids(self, a, pages):
        req = a[1]
        token = req.get(1, b"").decode() or None
        if token is None:
            self._wait("ids")                          # the five first pages overlap
        mids, nxt = pages.get(token, ([], None))
        out = [[14, 1, [11, mids]]] + ([[11, 2, nxt]] if nxt else [])
        return [[12, 0, out]]

    def on_getUserFriendIds(self, a):
        return self._ids(a, {None: ([PEER], "p2"), "p2": ([FRIEND2], None)})

    def on_getBotFriendIds(self, a):
        return self._ids(a, {None: ([BOT], None)})

    def on_getUserBlockIds(self, a):
        return self._ids(a, {None: ([BLOCKED], None)})

    def on_getBotBlockIds(self, a):
        return self._ids(a, {})

    def on_getUserRecommendIds(self, a):
        return self._ids(a, {})

    def on_getContactsV3(self, a):
        self._wait("getContactsV3")
        names = {PEER: "維尼", FRIEND2: "小豬", BOT: "Bank", BLOCKED: "壞人"}
        out = []
        for t in a[1][1]:
            mid = t[1].decode()
            bot = mid == BOT
            entry = [[11, 1, mid], [8, 2, 2 if bot else 1],
                     [12, 3, [[10, 1, 1700000000000], [11, 2, names[mid]], [12, 4, [[11, 1, "status"]]]]],
                     [12, 4, [[12, 2 if bot else 1, [[11, 3, "暱稱"]] if mid == PEER else []]]]]
            if mid == BLOCKED:
                entry.append([12, 5, [[12, 1, []]]])
            out.append(entry)
        return [[12, 0, [[15, 1, [12, out]]]]]

    def on_getBuddyDetail(self, a):
        assert set(a) == {4}
        return [[12, 0, [[11, 1, a[4].decode()]]]]

    def on_getPreviousMessagesV2WithRequest(self, a):
        # full sync SyncType 8 (syncReason 4): the chat's history, newest first, ids <= end id
        hist = getattr(self, "history", {}).get(a[2][1].decode()) if a.get(3) == 4 else None
        if not hist:
            return [[15, 0, [12, []]]]
        end = a[2][2][2]
        page = sorted([m for m in hist if int(m["id"]) <= end], key=lambda m: -int(m["id"]))[:a[2][3]]
        return [[15, 0, [12, [message_fields(m) for m in page]]]]

    def on_getRecentMessagesV2(self, a):
        return [[15, 0, [12, []]]]

    def on_getMessageReadRange(self, a):
        if a[3] == 4:                                                  # full sync SyncType 8
            assert len(a[2]) == 1
            return [[15, 0, [12, []]]]
        assert a[2] == [b"c" + b"d" * 32] and a[3] == 8              # USER_INITIATED (0x101d794dc)
        return [[15, 0, [12, [[[11, 1, "c" + "d" * 32]]]]]]

    def on_getLastOpRevision(self, a):
        return [[10, 0, 500]]

    def on_getAllContactIds(self, a):
        return [[15, 0, [11, [PEER]]]]

    def on_getAllChatMids(self, a):
        return [[12, 0, [[14, 1, [11, GROUPS[:3]]], [14, 2, [11, GROUPS[3:]]]]]]

    def on_getChats(self, a):
        self._wait("getChats")
        chats = [[[8, 1, 1], [11, 2, m.decode()], [11, 6, "群組" + m.decode()[-1]],
                  [12, 8, [[12, 1, [[13, 4, [11, 10, {ME: 1, PEER: 2}]]]]]]] for m in a[1][1]]
        return [[12, 0, [[15, 1, [12, chats]]]]]

    def on_getContactsV2(self, a):
        return [[12, 0, []]]

    def on_sync(self, a):
        req = a[1]
        assert req[2] == 200 and 5 not in req and 6 not in req
        self.sync_revs = getattr(self, "sync_revs", []) + [(req.get(3), req.get(4))]
        if self.path == "/S4":                               # initialising sync → full sync 500
            self.init_revisions = getattr(self, "init_revisions", []) + [req[1]]
            if not self.init_full_sync:                      # an operation, no fullSyncResponse
                op = [[10, 1, 600], [10, 2, 1700000000002], [8, 3, 0]]
                return [[12, 0, [[12, 1, [[15, 1, [12, [op]]], [2, 2, False]]]]]]
            return [[12, 0, [[12, 2, [[15, 1, [8, [1]]], [10, 2, max(500, req[1])]]]]]]
        assert req[1] >= 500
        self.sync_round += 1
        if self.sync_round == 1:
            # peer sends us an encrypted message (operation type 26)
            m = self.peer_encrypted
            op = [[10, 1, 501], [10, 2, 1700000000002], [8, 3, 26], [12, 20, message_fields(m)]]
            return [[12, 0, [[12, 1, [[15, 1, [12, [op]]], [2, 2, False]]]]]]
        return [[12, 0, [[12, 1, [[15, 1, [12, []]], [2, 2, False]]]]]]


def make(tmp, e2ee=True):
    config.E2EE_KEYS_FILE = tmp / "keys.json"
    config.TOKENS_FILE = tmp / "native_tokens.json"     # counters go next to it
    config.DB_KEYS_FILE = tmp / "native_db_keys.json"
    me_priv, me_pub = E.generate_key()
    peer_priv, peer_pub = E.generate_key()
    KC.save_keys(ME, {11: {"keyId": 11, "privateKey": b64(me_priv), "publicKey": b64(me_pub)}})
    fake = FakeLegy((11, me_priv, me_pub), (22, peer_priv, peer_pub))
    fake.seqs = []
    fake.unsend_seqs = []
    NC._unsend_seq = 0                                   # a new process
    refreshed = []
    c = NativeClient("OLD", refresh_token="REFRESH", transport=NativeTransport(client=fake),
                     on_token_refresh=refreshed.append)
    if e2ee:
        e2ee_on(c)
    return c, fake, refreshed


def e2ee_on(c, enable=True, function_e2ee=None):
    """isE2EEAvailable: a cached full sync with Settings.e2eeEnable (61) and configMap."""
    from src.native import sync_cache
    data = sync_cache.load(c.cache_path())
    data["settings"] = {"61": enable}
    if function_e2ee is not None:
        conf = data.get("configurations") or {"revision": 0, "configMap": {}}
        conf["configMap"] = {**(conf.get("configMap") or {}), "function.e2ee": function_e2ee}
        data["configurations"] = conf
    sync_cache.save(c.cache_path(), data)
    if c.e2ee:
        c.e2ee.load_switch()                 # as stored at the start (ChatSecurity::initialize)


def test_profile_on_pfs4_and_refresh():
    with tempfile.TemporaryDirectory() as d:
        c, fake, refreshed = make(Path(d))
        assert c.mid == ME and c.talk_path == "/S4"
        assert [x[:2] for x in fake.calls] == [("/PFS4", "getProfile")]   # no path probing
        fake.token_valid = "OTHER"                     # server expires our token
        fake.token_valid = "NEW"
        assert c.get_profile()["displayName"] == "我"   # 119 → refresh → retry
        # refresh response carries refreshToken "REFRESH2": not taken (0x10145d918–0x10145da28)
        assert c.access_token == "NEW" and c.refresh_token == "REFRESH" and refreshed[-1]["accessToken"] == "NEW"
        assert refreshed[-1].get("refreshToken") in (None, "REFRESH")
        ref = [i for i, x in enumerate(fake.calls) if x[1] == "refresh"]
        assert len(ref) == 1 and fake.calls[ref[0]][3]["x-line-access"] == "OLD"   # old token
        assert fake.timeouts[ref[0]] == 35
        assert not any(x[1] == "reportRefreshedAccessToken" for x in fake.calls)
        assert c.get_encrypted_identity() == "deadbeef" * 4


def test_send_e2ee_reply_mention_and_receipts():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.token_valid = "OLD"
        text, meta = c.compose_mentions(["嗨 ", {"mid": PEER, "name": "維尼"}, "你好"])
        sent = c.send_message(PEER, text, metadata=meta, reply_to="99")
        wire = fake.sent[-1]
        assert 10 not in wire and len(wire[20]) == 5                         # text only inside chunks
        assert wire[18][b"e2eeVersion"] == b"2" and b"MENTION" in wire[18]
        assert wire[18][b"contentType"] == b"0" and wire[18][b"e2eeMark"] == b"2"
        assert wire[21] == b"99" and wire[22] == 3 and wire[24] == 1          # reply
        # LINE for Mac Message: "l" + upper-case CFUUID, toType, createdTime; no hasContent / sessionId
        assert re.fullmatch(rb"l[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}", wire[4])
        assert wire[3] == 0 and wire[5] > 1700000000000 and 14 not in wire and 19 not in wire
        assert 6 not in wire and 27 not in wire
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
        assert fake.seqs == [2, 538]                   # sendMessage: fresh install 2; sendChatChecked 538
        assert fake.unsend_seqs == [1]                 # unsendMessage: per-process counter from 1
        assert 3 in fake.calls[-3][2] and fake.calls[-3][2][4] == 0       # sendChatChecked sessionId 0


def test_req_seq_persistent():
    """Mac: sendMessage one persistent counter (2, 3, … across restarts and chats, INT_MAX → 1);
    unsendMessage in memory per process from 1; sendChatChecked always 538."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        c.e2ee = None
        c.send_message(PEER, "a")
        c.send_message("c" + "d" * 32, "b")
        c.send_chat_checked(PEER, "1234567890")
        c.unsend_message("1234567890")
        c.unsend_message("1234567890")
        NC._unsend_seq = 0                             # restart: new process
        c2 = NativeClient("OLD", ME, transport=NativeTransport(client=fake), e2ee=False)
        c2.send_message(PEER, "c")
        c2.unsend_message("1234567890")
        c2.send_chat_checked(PEER, "1234567890")
        assert fake.seqs == [2, 3, 538, 4, 538]
        assert fake.unsend_seqs == [1, 2, 1]
        assert (Path(d) / "native_counters.json").exists()
        # overflow: the value after INT_MAX - 1 is 1 (restoreUnexpectedReqSeq)
        import json
        f = Path(d) / "native_counters.json"
        data = json.loads(f.read_text())
        data[f"{ME}:reqSeq"] = NC.I32_MAX - 1
        f.write_text(json.dumps(data))
        c2.send_message(PEER, "d")
        c2.send_message(PEER, "e")
        assert fake.seqs[-2:] == [1, 2]
        s = SeqStore(Path(d) / "x.json")
        assert [s.next("k"), s.next("k"), s.next("j")] == [1, 2, 1]
        assert s.next("w", max_value=2) == 1 and s.next("w", max_value=2) == 2 and s.next("w", max_value=2) == 1


def test_next_access_rotates_token():
    with tempfile.TemporaryDirectory() as d:
        c, fake, refreshed = make(Path(d))
        fake.next_access = "ROTATED"
        c.get_message_read_range(["c" + "d" * 32])
        assert c.access_token == "ROTATED" and c.token_v3["accessToken"] == "ROTATED"
        assert refreshed[-1]["accessToken"] == "ROTATED"
        c.get_message_read_range(["c" + "d" * 32])
        assert fake.calls[-1][3]["x-line-access"] == "ROTATED"


def test_plain_resend_drops_encrypted_only_keys():
    """98 on an encrypted flow-2 image: plaintext resend (resendType 2) keeps ENC_KM, drops FILE_NAME."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        kid, _, pub = fake.peer_keys
        fake.on_negotiateE2EEPublicKey = lambda a: [[12, 0, [[15, 1, [8, [0, 1, 15]]],
                                                             [12, 2, [[8, 1, 1], [8, 2, kid], [11, 4, pub]]],
                                                             [8, 3, 2]]]]       # images allowed
        fake.send_errors = [98]
        c.send_message(PEER, None, content_type=1, metadata={"SID": "emi", "OID": "o1", "ENC_KM": "k",
                                                             "FILE_NAME": "a.jpg"}, plain_drop=("FILE_NAME",))
        assert len(fake.sent) == 2
        meta = {k.decode() if isinstance(k, bytes) else k: v for k, v in (fake.sent[1].get(18) or {}).items()}
        assert "FILE_NAME" not in meta and "ENC_KM" in meta, meta


def test_e2ee_error_handling_bounded():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        # 82 forever: renegotiate and resend, at most 5 sendMessage calls (Mac), same reqSeq
        fake.send_errors = [82] * 10
        try:
            c.send_message(PEER, "hi")
            raise AssertionError("must fail")
        except Exception as e:
            assert getattr(e, "code", None) == 82
        assert len(fake.sent) == 5 and set(fake.seqs) == {2}
        assert sum(1 for x in fake.calls if x[1] == "negotiateE2EEPublicKey") == 5   # first + 4 retries
        # 97: no case in the app → fail at once, no plaintext resend
        fake.sent.clear()
        fake.send_errors = [97]
        try:
            c.send_message(PEER, "hi")
            raise AssertionError("must fail")
        except Exception as e:
            assert getattr(e, "code", None) == 97
        assert len(fake.sent) == 1
        # 83: nothing → fail
        fake.sent.clear()
        fake.send_errors = [83]
        try:
            c.send_message(PEER, "hi")
            raise AssertionError("must fail")
        except Exception as e:
            assert getattr(e, "code", None) == 83
        assert len(fake.sent) == 1
        # 88: E2EE off for the chat, plaintext
        fake.sent.clear()
        fake.send_errors = [88]
        c.send_message(PEER, "plain now")
        assert len(fake.sent) == 2 and 20 in fake.sent[0] and fake.sent[1][10] == "plain now".encode()
        assert 20 not in fake.sent[1] and b"e2eeVersion" not in fake.sent[1][18]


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
        syncs = [(x[0], fake.timeouts[i]) for i, x in enumerate(fake.calls) if x[1] == "sync"]
        # /S4 initialising sync (40 s) first, then the /SYNC4 long poll from nextRevision 500
        assert syncs[0] == ("/S4", 40) and syncs[1][0] == config.SYNC_PATH and fake.init_revisions == [0]
        assert [x for x in fake.calls if x[1] == "sync"][1][2][1][1] == 500
        # the initialising sync answered fullSyncResponse → the full sync ran before the long poll
        # (its LastRevision step is the only getLastOpRevision; polling itself never calls it)
        names = [x[1] for x in fake.calls]
        assert names.count("getLastOpRevision") == 1
        assert names.index("sync") < names.index("getLastOpRevision") < len(names) - 1 - names[::-1].index("sync")
        assert c.full_sync_result and c.full_sync_result["fullSyncReasons"] == [1]


def _poll_client(d):
    c, fake, _ = make(Path(d))
    waits = []
    c._poll_wait = lambda secs: waits.append(secs)   # PollingSession timers, recorded instead of slept
    return c, fake, waits


def _sync4(fake):
    return sum(1 for x in fake.calls if x[0] == config.SYNC_PATH)


def test_sync_5xx_retries_twice_then_stops():
    """PollingSession::performFailureAction: retryable failures restart polling after 5 s
    (max(5, min(30, 2n))), at most twice; the 3rd goes to the session (closeType 4) → raise."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, waits = _poll_client(d)
        fake.sync_status = 502
        try:
            c.listen(lambda op: None, start_revision=500)
            raise AssertionError("must raise")
        except Exception as e:
            assert getattr(e, "status", None) == 502
        assert _sync4(fake) == 3 and waits == [5, 5]


def test_sync_retry_counter_resets_on_success():
    with tempfile.TemporaryDirectory() as d:
        c, fake, waits = _poll_client(d)
        c._session_sync()
        fake.sync_round = 1                          # empty answers from now on
        fake.sync_errors = [("status", 500), ("status", 500)]

        def wait(secs):
            waits.append(secs)
            if len(waits) == 3:
                c.stop()
        c._poll_wait = wait
        c.listen(lambda op: None)
        assert waits == [5, 5, 2] and c._poll_failures == 0


def test_sync_fatal_talk_exception_and_420_stop_at_once():
    for err in (1, 8, 14, 50, ("status", 420)):
        with tempfile.TemporaryDirectory() as d:
            c, fake, waits = _poll_client(d)
            c._session_sync()
            fake.sync_errors = [err]
            try:
                c.listen(lambda op: None)
                raise AssertionError("must raise")
            except Exception as e:
                assert isinstance(e, NativeError), e
            assert _sync4(fake) == 1 and waits == [], err


def test_sync_other_talk_exception_is_retried():
    with tempfile.TemporaryDirectory() as d:
        c, fake, waits = _poll_client(d)
        c._session_sync()
        fake.sync_round = 1
        fake.sync_errors = [20]                      # not in the fatal table → retry after 5 s

        def wait(secs):
            waits.append(secs)
            if len(waits) == 2:
                c.stop()
        c._poll_wait = wait
        c.listen(lambda op: None)
        assert waits == [5, 2] and _sync4(fake) == 2


def test_sync_retry_after_stops_listening():
    with tempfile.TemporaryDirectory() as d:
        c, fake, waits = _poll_client(d)
        c._session_sync()
        fake.retry_after = (503, "30")
        try:
            c.listen(lambda op: None)
            raise AssertionError("must raise")
        except NativeError as e:
            assert e.status == 503
        assert waits == [] and _sync4(fake) == 1


def test_sync_long_poll_timeout_and_overlap_delay():
    """/SYNC4 timeout 36000 s; answers that move no revision delay the next poll min(10, 2n) s."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, waits = _poll_client(d)
        c._session_sync()
        fake.sync_round = 1                          # the fake now answers empty operation lists
        n = [0]

        def wait(secs):
            waits.append(secs)
            n[0] += 1
            if n[0] >= 6:
                c.stop()
        c._poll_wait = wait
        c.listen(lambda op: None)
        assert waits == [2, 4, 6, 8, 10, 10]
        i = next(i for i, x in enumerate(fake.calls) if x[0] == config.SYNC_PATH)
        assert fake.timeouts[i] == 36000


def test_read_request_params():
    """getMessageBoxes {3 activeOnly = 5 withUnreadCount, 6 = 1, 8 lastOpRevision} (no 4 / 7);
    getPreviousMessagesV2WithRequest {endMessageId.messageId = oldest − 1, count ≤ 100, 6 revision,
    no 4 / 5, syncReason 7}; getRecentMessagesV2 count ≤ 101. getLastOpRevision once per client."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        c.get_message_boxes(count=50, last_messages=5)
        names = [x[1] for x in fake.calls]
        # initialising /S4 sync (→ fullSyncResponse → full sync), then this getMessageBoxes
        assert fake.calls[names.index("sync")][0] == "/S4" and names[-1] == "getMessageBoxes"
        req = fake.calls[-1][2][2]
        assert req == {3: False, 5: False, 6: 1, 8: 500} and fake.calls[-1][2][3] == 4
        c.get_previous_messages(PEER, 1700000000000, 9000, count=500, with_read_count=True)
        call = fake.calls[-1]
        assert call[1] == "getPreviousMessagesV2WithRequest"
        assert call[2][2] == {1: PEER.encode(), 2: {1: 1700000000000, 2: 8999}, 3: 100, 6: 500}
        assert call[2][3] == 7                                            # INTERNAL
        c.get_recent_messages(PEER, 500)
        assert fake.calls[-1][2] == {2: PEER.encode(), 3: 101}
        assert [x[1] for x in fake.calls].count("getLastOpRevision") == 1   # the full sync's only
        assert [x[1] for x in fake.calls].count("sync") == 1               # once per client


def test_mac_refresh_timing_and_backoff():
    import time as _t
    with tempfile.TemporaryDirectory() as d:
        c, fake, refreshed = make(Path(d))
        now = int(_t.time())
        # not due: issue + duration − 60 s still ahead → no refresh
        c.token_v3 = {"tokenIssueTimeEpochSec": now, "durationUntilRefreshInSec": 120,
                      "refreshApiRetryPolicy": {"initialDelayInMillis": 1000, "maxDelayInMillis": 8000,
                                                "multiplier": 2.0, "jitterRate": 0.0}}
        c.get_message_read_range(["c" + "d" * 32])
        assert "refresh" not in [x[1] for x in fake.calls]
        # due inside the 60 s margin → refresh first (old token, 35 s), then the call with the new one
        c.token_v3["durationUntilRefreshInSec"] = 50
        fake.refresh_issue = now
        c.get_message_read_range(["c" + "d" * 32])
        names = [x[1] for x in fake.calls]
        assert names[-2:] == ["refresh", "getMessageReadRange"]
        assert fake.calls[-2][3]["x-line-access"] == "OLD" and fake.timeouts[-2] == 35
        assert fake.calls[-1][3]["x-line-access"] == "NEW" and refreshed[-1]["accessToken"] == "NEW"
        assert c.token_v3["tokenIssueTimeEpochSec"] == now and c.token_v3["durationUntilRefreshInSec"] == 3600
        n = len(fake.calls)
        c.get_message_read_range(["c" + "d" * 32])                         # 3600 s ahead: no refresh
        assert [x[1] for x in fake.calls[n:]] == ["getMessageReadRange"]

    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        now = int(_t.time())
        c.token_v3 = {"tokenIssueTimeEpochSec": now - 1000, "durationUntilRefreshInSec": 100,
                      "refreshApiRetryPolicy": {"initialDelayInMillis": 1000, "maxDelayInMillis": 8000,
                                                "multiplier": 2.0, "jitterRate": 0.0}}
        # _exType 5 / _exCode 1001 → retry only after the policy delay (1000 ms), not at once
        fake.refresh_errors = [1001]
        c.get_message_read_range(["c" + "d" * 32])
        c.get_message_read_range(["c" + "d" * 32])
        assert [x[1] for x in fake.calls].count("refresh") == 1
        assert c._mac_refresh_retry_ms == 2000 and c._refresh_retry_at > _t.time()
        # another code → no retry, no more timer refreshes
        c._refresh_retry_at = 0
        fake.refresh_errors = [5]
        c.get_message_read_range(["c" + "d" * 32])
        c.get_message_read_range(["c" + "d" * 32])
        assert [x[1] for x in fake.calls].count("refresh") == 2 and c._mac_refresh_stopped
        # no tokenIssueTimeEpochSec: no timer refresh at all
        c2, fake2, _ = make(Path(d))
        c2.token_v3 = {"durationUntilRefreshInSec": 10}
        c2.get_message_read_range(["c" + "d" * 32])
        assert "refresh" not in [x[1] for x in fake2.calls]


def test_mac_no_refresh_on_401():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.sync_status = 401
        try:
            c.sync_once(500)
        except Exception as e:
            assert getattr(e, "status", None) == 401
        assert "refresh" not in [x[1] for x in fake.calls]


def test_mac_sync_reasons():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        c.get_all_contact_ids()
        c.get_all_chat_mids()
        c.get_chats(["c" + "d" * 32])
        c.get_contacts([PEER])
        by = {x[1]: x[2] for x in fake.calls}
        assert by["getAllContactIds"][1] == 4 and by["getAllChatMids"][2] == 4
        assert by["getChats"][2] == 4 and by["getContactsV2"][2] == 4


def test_retry_after_stops_every_request():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.retry_after = (503, "1")
        for _ in range(3):
            try:
                c.get_message_read_range(["c" + "d" * 32])
                raise AssertionError("must raise")
            except Exception as e:
                assert getattr(e, "status", None) == 503
        n = len(fake.calls)
        try:
            c.sync_once(500)                       # long poll / refresh too: refused locally
        except Exception as e:
            assert getattr(e, "local", False)
        import time as _t
        _t.sleep(1.1)                              # no automatic resume after retry-after seconds
        try:
            c.get_message_read_range(["c" + "d" * 32])
        except Exception as e:
            assert getattr(e, "local", False)
        assert len(fake.calls) == n == 2           # getProfile + the first request only


def test_mac_nonce_counter_per_chat():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        c.send_message(PEER, "a")
        c.send_message(PEER, "b")
        seqs = [int.from_bytes(m[20][2][:8], "big") for m in fake.sent]
        assert seqs == [1, 2] and c.e2ee._next_nonce_counter("c" + "d" * 32) == 1
        import json
        data = json.loads((Path(d) / "native_counters.json").read_text())
        assert data[f"{ME}:e2eeSeq:{PEER}"] == 2


def test_e2ee_without_reply_drops_text_and_relation():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        c.send_message(PEER, "hello")
        wire = fake.sent[-1]
        assert 20 in wire and 10 not in wire                     # text erased (not "")
        assert 21 not in wire and 22 not in wire and 24 not in wire


class _E2EEFake:
    """Minimal client for NativeE2EE (no counters → in-memory nonce counter)."""

    def __init__(self, platform, pubs, regroup_errors=0, max_attempts=5):
        from src.native.client import E2EEPolicy
        self.platform, self.mid, self.pubs, self.registers = platform, ME, pubs, 0
        self.regroup_errors = regroup_errors
        self.e2ee_policy = E2EEPolicy((), (), (), max_attempts)

    def negotiate_e2ee_public_key(self, mid):
        kid, pub = self.pubs[mid]
        return {"allowedTypes": [0, 1, 14, 15], "publicKey": {"keyId": kid, "keyData": pub}, "specVersion": 2}

    def get_last_e2ee_public_keys(self, chat):
        return {m: {"keyId": k, "keyData": p} for m, (k, p) in self.pubs.items()}

    def register_e2ee_group_key(self, *a):
        self.registers += 1
        e = Exception("recreate")
        e.code = 99
        raise e


def test_e2ee_metadata_and_bounded_group_key():
    with tempfile.TemporaryDirectory() as d:
        config.E2EE_KEYS_FILE = Path(d) / "keys.json"
        me_priv, me_pub = E.generate_key()
        _, peer_pub = E.generate_key()
        KC.save_keys(ME, {11: {"keyId": 11, "privateKey": b64(me_priv), "publicKey": b64(me_pub)}})
        pubs = {ME: (11, me_pub), PEER: (22, peer_pub)}
        msg = {"from": ME, "to": PEER, "contentType": 0, "text": "x", "contentMetadata": {}}
        fmsg = {"from": ME, "to": PEER, "contentType": 14, "contentMetadata": {"ENC_KM": "k", "FILE_NAME": "a.txt"}}
        imsg = {"from": ME, "to": PEER, "contentType": 1, "contentMetadata": {"ENC_KM": "k", "FILE_NAME": "a.jpg"}}
        mac = E.NativeE2EE(_E2EEFake("mac", pubs))
        m = mac.encrypt_message(msg)["contentMetadata"]
        assert m == {"contentType": "0", "e2eeVersion": "2", "e2eeMark": "2"}
        seq1 = int.from_bytes(mac.encrypt_message(msg)["chunks"][2][:8], "big")
        assert seq1 == 2                                  # nonce counter starts at 1
        andr = E.NativeE2EE(_E2EEFake("android", pubs, max_attempts=3))
        assert andr.encrypt_message(msg)["contentMetadata"] == {"e2eeVersion": "2"}
        shared = E.shared_secret(me_priv, peer_pub)

        def body(enc, to=PEER):
            ch = enc["chunks"]
            return E.decrypt_v2(shared, ch[0], ch[1], ch[2], E.v2_aad(to, ME, 11, 22, enc["contentType"]))
        assert b'"fileName"' in body(andr.encrypt_message(fmsg))          # FILE: fileName
        assert b'"fileName"' not in body(andr.encrypt_message(imsg))      # image: none on Android
        assert b'"fileName"' in body(mac.encrypt_message(imsg))
        # 99 on registerE2EEGroupKey: bounded, no endless recursion
        for platform, n in (("mac", 5), ("android", 3)):
            fake = _E2EEFake(platform, pubs, max_attempts=n)
            mgr = E.NativeE2EE(fake)
            try:
                mgr.register_group_key("c" + "d" * 32)
            except Exception as e:
                assert getattr(e, "code", None) == 99
            assert fake.registers == n
            fake.registers = 0
            try:
                mgr.register_group_key("c" + "d" * 32, attempts=1)
            except Exception:
                pass
            assert fake.registers == 1


# ── LINE for Mac full sync + cache (src/native/fullsync.py, sync_cache.py) ──

def _full_names(fake):
    return [x[1] for x in fake.calls]


def test_full_sync_order_params_parallel_cache():
    import threading
    from src.account import Account
    from src.common.pacing import Pacer
    from src.native import fullsync as FS
    from src.native.backend import NativeBackend
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.config_map = {"limit.sync.contacts": "2", "limit.sync.groups": "2"}
        # every request of a parallel group must be in flight at once, or the barrier breaks
        fake.barriers = {"ids": threading.Barrier(5, timeout=5), "getSetting": threading.Barrier(6, timeout=5),
                         "getContactsV3": threading.Barrier(2, timeout=5), "getChats": threading.Barrier(3, timeout=5)}
        data = c.sync_cache()                          # empty cache → initialising /S4 sync → full sync
        steps = data["steps"]
        assert {k: v["status"] for k, v in steps.items()} == {
            "2": "ok", "5": "ok", "0": "ok", "6": "ok", "7": "ok", "1": "ok", "4": "ok",
            "9": "ok", "10": "ok", "8": "ok"}, steps
        # SyncType 9: updatePremiumInfo(7) — switch off: getDataRetention only, after the chat list
        assert steps["9"]["sent"] == ["getDataRetention"]
        names = _full_names(fake)
        assert names.index("getDataRetention") > max(i for i, n in enumerate(names) if n == "getMessageBoxes")
        first = {n: names.index(n) for n in set(names)}
        # SyncType order 2, 5, 0, 6, 7, 1, 4 (one after the other)
        order = ["getLastOpRevision", "getProfiles", "getSettings", "getSetting", "getConfigurations"]
        assert [first[n] for n in order] == sorted(first[n] for n in order)
        last_cfg = first["getConfigurations"]
        step1 = [i for i, n in enumerate(names) if n in RELATION_METHODS | {"getAllChatMids", "getChats", "getBuddyDetail"}]
        assert min(step1) > last_cfg and max(step1) < first["getMessageBoxes"]
        assert max(i for i, n in enumerate(names) if n == "getSetting") < last_cfg
        for n in ("getAllContactIds", "getContactsV2"):
            assert n not in names
        # SyncType 8 last: one read range per chat (PEER, the member group), then the history
        assert min(i for i, n in enumerate(names) if n == "getMessageReadRange") > first["getDataRetention"]
        assert sorted(x[2][2][0].decode() for x in fake.calls if x[1] == "getMessageReadRange") == \
            sorted([PEER, GROUPS[0]])
        assert max(i for i, n in enumerate(names) if n == "getMessageReadRange") < \
            min(i for i, n in enumerate(names) if n == "getPreviousMessagesV2WithRequest")
        by = lambda n: [x for x in fake.calls if x[1] == n]          # noqa: E731
        assert by("getLastOpRevision")[0][2] == {}
        assert by("getProfiles")[0][0] == "/PFS4"
        assert sorted(x[2][2][1].decode() for x in by("getSetting")) == sorted(FS.USER_SETTING_KEYS)
        assert by("getConfigurations")[0][2] == {2: 0, 3: b"", 4: b"", 5: b"", 6: b"", 7: 3}   # no onLogin(3) yet: ""
        # Relation ids: blockStatus 0 / deleteFilter 2 always written, page token only when paging
        assert [x[2] for x in by("getUserFriendIds")] == [{1: {2: 0}}, {1: {1: b"p2", 2: 0}}]
        assert [x[2] for x in by("getBotFriendIds")] == [{1: {2: 0}}]
        assert [x[2] for x in by("getUserBlockIds")] == [{1: {2: 2}}]
        assert [x[2] for x in by("getBotBlockIds")] == [{1: {2: 2}}]
        assert [x[2] for x in by("getUserRecommendIds")] == [{1: {2: 0}}]
        assert by("getAllChatMids")[0][2] == {1: {1: True, 2: True}, 2: 4}
        # getContactsV3: batches of limit.sync.contacts (2), syncReason 4, checkUserStatusStrictly false
        v3 = by("getContactsV3")
        assert sorted(sorted(t[1].decode() for t in x[2][1][1]) for x in v3) == sorted(
            [sorted([PEER, FRIEND2]), sorted([BOT, BLOCKED])])
        assert all(x[2][1][2] == 4 and x[2][1][3] is False for x in v3)
        # getChats: member chats then invited, batches of limit.sync.groups (2), members / invitees
        chats = by("getChats")
        assert sorted([m.decode() for m in x[2][1][1]] for x in chats) == sorted(
            [GROUPS[:2], GROUPS[2:3], GROUPS[3:]])
        assert all(x[2][1][2] is True and x[2][1][3] is True and x[2][2] == 4 for x in chats)
        # getBuddyDetail only for the bot (userType 2 with a profile snapshot)
        assert [x[2] for x in by("getBuddyDetail")] == [{4: BOT.encode()}]
        # getMessageBoxes paged by hasNext, minChatId = the last box id, lastOpRevision 500
        boxes = by("getMessageBoxes")
        assert [x[2][2] for x in boxes] == [{3: False, 5: False, 6: 1, 8: 500},
                                            {1: PEER.encode(), 3: False, 5: False, 6: 1, 8: 500}]
        assert all(x[2][3] == 4 for x in boxes)
        # the cache file
        path = Path(d) / f"native_cache_{ME}.json"
        assert path.exists()
        if sys.platform != "win32":
            assert (path.stat().st_mode & 0o777) == 0o600
        assert data["lastRequestedSyncType"] == 8 and data["syncCompletedMessageWrapupList"] is True
        assert data["lastLineContactsSyncDateV2"] > 0 and data["configurations"]["revision"] == 77
        # reads come from the cache: no request at all
        n = len(fake.calls)
        b = NativeBackend(c)
        assert b.all_contact_ids() == [PEER, FRIEND2, BOT]
        ct = b.contacts([PEER, BOT, BLOCKED, "u" + "0" * 32])
        assert ct[PEER]["displayName"] == "維尼" and ct[PEER]["displayNameOverridden"] == "暱稱"
        assert ct[BOT]["capableBuddy"] and ct[BLOCKED]["isBlocked"] and len(ct) == 3
        assert b.all_chat_mids() == GROUPS[:3] and b.all_chat_mids(True) == GROUPS
        assert b.groups([GROUPS[0]])[GROUPS[0]]["chatName"] == "群組1"
        mb = b.message_boxes()
        assert [x["id"] for x in mb] == [PEER, GROUPS[0]] and mb[0]["lastMessages"][0]["text"] == "hi"
        a = Account(b, Pacer(enabled=False))
        assert a.search_contacts("暱稱")["contacts"][0]["mid"] == PEER
        assert a.search_groups("群組")["total_groups"] == 3
        assert a.get_group_members(GROUPS[0])["members"][1]["display_name"] == "維尼"
        r = a.list_recent_chats()
        assert r["chats"][0]["name"] == "暱稱" and r["cache"]["steps"]["1"] == "ok"
        # only the joined Square chats are fetched (once, on first use of the chat list)
        assert [x[1] for x in fake.calls[n:]] in ([], ["getJoinedSquareChats"]), fake.calls[n:]
        # a later fullSyncResponse sends the stored configuration revision
        c._full_sync_pending = [1]
        c._run_pending_full_sync()
        assert by("getConfigurations")[-1][2][2] == 77


def test_mac_e2ee_switch_off_sends_plain():
    """isE2EEAvailable false (no stored Settings.e2eeEnable, or function.e2ee "N"): needToEncrypt
    is false, the message goes plain and nothing is negotiated (SendMessageTask 0x101fbcda4)."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        c.send_message(PEER, "hi")
        e2ee_on(c, function_e2ee="N")
        c.send_message(PEER, "hi")
        names = [x[1] for x in fake.calls]
        assert names.count("sendMessage") == 2 and "negotiateE2EEPublicKey" not in names
        e2ee_on(c, function_e2ee="Y")
        c.send_message(PEER, "hi")
        assert "negotiateE2EEPublicKey" in [x[1] for x in fake.calls]


def test_mac_startup_get_e2ee_public_keys():
    """Session start (AUDIT_MAC_E2EE §16): getEncryptedIdentity → getServerTime → getProfiles(2)
    → [getE2EEPublicKeys] → onLogin getConfigurations(…, 0) → [getE2EEPublicKeys]; once per
    process; after a QR login the first two steps were part of the login."""
    from src.native import backend as NB
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        NB._STARTED.clear()
        NB._QR_LOGINS.clear()
        n = len(fake.calls)                              # (make() resolved the mid with getProfile)
        NB._mac_startup(c)
        NB._mac_startup(c)
        calls = fake.calls[n:]
        assert [x[1] for x in calls] == ["getEncryptedIdentity", "getServerTime", "getProfiles",
                                         "getSettings", "getConfigurations", "getChatEffectMetaList",
                                         "notifyUpdated", "getDataRetention",
                                         "getSubscriptionStatus"], calls   # E2EE, premium off
        assert calls[3][2] == {1: 2}                                         # getSettings(2) 15 04 00
        assert calls[5][2] == {1: {0, 1}} or calls[5][2] == {1: [0, 1]}, calls[5][2]   # set<i32> {0, 1}
        assert calls[6][2] == {2: 0, 3: {2: b"MAC", 3: config.full_version().encode()}, 4: b"", 5: b""}
        assert calls[2][0] == "/PFS4" and calls[2][2] == {1: {1: 2}}
        assert calls[4][2] == {2: 0, 3: b"", 4: b"JP", 5: b"CN", 6: b"", 7: 0}   # Profile.regionCode
        assert c.config_regions == ("", "JP", "CN", "")
        assert json.loads(config.DB_KEYS_FILE.read_text())                   # key saved again
        assert c.session_profile["regionCode"] == "JP"
        # E2EE available (stored and in the getSettings answer): getE2EEPublicKeys after getSettings,
        # after the getSettings answer (behind onLogin's requests) and after the getConfigurations answer
        e2ee_on(c)
        fake.e2ee_enable = True
        NB._STARTED.clear()
        c.profile_region_code = None
        n = len(fake.calls)
        NB._mac_startup(c)
        calls = fake.calls[n:]
        assert [x[1] for x in calls] == ["getEncryptedIdentity", "getServerTime", "getProfiles", "getSettings",
                                         "getE2EEPublicKeys", "getConfigurations", "getChatEffectMetaList",
                                         "getE2EEPublicKeys", "getE2EEPublicKeys", "getSubscriptionStatus"], calls
        # (getDataRetention stored as loaded, notifyUpdated sent for this version: not again)
        assert calls[5][2] == {2: 77, 3: b"", 4: b"JP", 5: b"CN", 6: b"", 7: 0}   # stored revision
        # after a QR login in this process that got getServerTime: from getProfiles(2) on
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        n = len(fake.calls)
        NB._mac_startup(c)
        assert [x[1] for x in fake.calls[n:]] == ["getProfiles", "getSettings", "getE2EEPublicKeys",
                                                  "getConfigurations", "getChatEffectMetaList",
                                                  "getE2EEPublicKeys", "getE2EEPublicKeys",
                                                  "getSubscriptionStatus"]
        # the getSettings answer turns E2EE off: no getE2EEPublicKeys after it
        fake.e2ee_enable = False
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        n = len(fake.calls)
        NB._mac_startup(c)
        assert [x[1] for x in fake.calls[n:]] == ["getProfiles", "getSettings", "getE2EEPublicKeys",
                                                  "getConfigurations", "getChatEffectMetaList",
                                                  "getSubscriptionStatus"]
        fake.e2ee_enable = True
        # premium switch on (configMap from getConfigurations), regionCode JP: getPremiumStatus and
        # getProductTiersForClient; a failed call is asked again on the next start
        fake.config_map = {"function.premium.common.service": "y"}
        fake.fail_methods.add("getDataRetention")         # first failure ends the update
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        premium_store = __import__("src.native.premium", fromlist=["x"])._store(c)
        premium_store.put("premium", "premiumDataRetention", {"loadStatus": 2})
        n = len(fake.calls)
        NB._mac_startup(c)
        # (stored settings had E2EE off from the run before: no getE2EEPublicKeys right after getSettings)
        assert [x[1] for x in fake.calls[n:]][6:] == ["getPremiumStatus", "getDataRetention",
                                                       "getSubscriptionStatus"], fake.calls[n:]
        fake.fail_methods.discard("getDataRetention")
        premium_store.put("premium", "premiumStatus", None)
        premium_store.put("premium", "premiumDataRetention", {"loadStatus": 1})
        fake.fail_methods.add("getProductTiersForClient")
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        n = len(fake.calls)
        NB._mac_startup(c)
        calls = fake.calls[n:]
        assert [x[1] for x in calls] == ["getProfiles", "getSettings", "getE2EEPublicKeys", "getConfigurations",
                                         "getChatEffectMetaList", "getE2EEPublicKeys", "getE2EEPublicKeys",
                                         "getPremiumStatus", "getProductTiersForClient",
                                         "getSubscriptionStatus"], calls
        assert calls[7][0] == "/EXT/line-premium/common/thrift/status"
        assert calls[8][0] == "/EXT/line-premium/common/thrift/product-definition"
        fake.fail_methods.discard("getProductTiersForClient")
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        c.profile_region_code = "TW"
        fake.on_getProfiles = lambda a: [[12, 0, [[15, 1, [12, [[[11, 1, ME], [11, 12, "TW"]]]]]]]]
        n = len(fake.calls)
        NB._mac_startup(c)
        assert [x[1] for x in fake.calls[n:]][-2:] == ["getProductTiersForClient", "getSubscriptionStatus"]
        from src.native import premium
        premium._store(c).put("premium", "premiumStatus", {"loadStatus": 2})
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = True
        n = len(fake.calls)
        NB._mac_startup(c)
        calls = fake.calls[n:]
        assert [x[1] for x in calls][-2:] == ["getLinePremiumStatus", "getSubscriptionStatus"], calls
        assert calls[-2][0] == "/EXT/line-premium/common/thrift/line-premium-status"
        del fake.on_getProfiles
        fake.config_map = {}
        # a QR login without getServerTime: the session never became ready
        NB._STARTED.clear()
        NB._QR_LOGINS[c.mid] = False
        n = len(fake.calls)
        NB._mac_startup(c)
        assert fake.calls[n:] == []
        # getServerTime failing ends the chain
        NB._STARTED.clear()
        fake.fail_methods.add("getServerTime")
        n = len(fake.calls)
        NB._mac_startup(c)
        assert [x[1] for x in fake.calls[n:]] == ["getEncryptedIdentity", "getServerTime"]
        fake.fail_methods.discard("getServerTime")
        # getConfigurations failing: the queued getChatEffectMetaList still goes, nothing after it
        NB._STARTED.clear()
        fake.fail_methods.add("getConfigurations")
        n = len(fake.calls)
        NB._mac_startup(c)
        assert [x[1] for x in fake.calls[n:]][3:] == ["getSettings", "getE2EEPublicKeys", "getConfigurations",
                                                      "getChatEffectMetaList", "getE2EEPublicKeys"], fake.calls[n:]
        fake.fail_methods.discard("getConfigurations")
        # a new version: notifyUpdated again, with the stored local revision
        from src.native import fullsync as FSY
        FSY._local(c).put("session", "lastRevision", 321)
        old = config.APP_BUILD
        config.APP_BUILD = "9999"
        try:
            NB._STARTED.clear()
            n = len(fake.calls)
            NB._mac_startup(c)
            nu = [x for x in fake.calls[n:] if x[1] == "notifyUpdated"]
            assert len(nu) == 1 and nu[0][2][2] == 321 and nu[0][2][3][3] == b"26.5.0.9999", nu
        finally:
            config.APP_BUILD = old
        assert getattr(c, "_chat_effect_timer", None) is None        # no 24 h re-sync timer


def test_mac_premium_purchase_op_ignored():
    """op 47 "line-premium" no longer triggers updatePremiumInfo (MCP scope only): nothing is sent."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        n = len(fake.calls)
        c._apply_sync({"operationResponse": {"operations": [{"revision": 4, "type": 47,
                                                             "param1": "line-premium"}]}}, initial=False)
        assert fake.calls[n:] == []


def test_mac_e2ee_switch_refresh():
    """handleE2EEErrorCodeInternal: a plain send answered 82 while the switch is off → getSettings(7)
    (only the flag that is off), getE2EEPublicKeys, then negotiate and resend encrypted; 87 / 89
    always send getConfigurations(…, 0) then getSettings(7), each answer followed by the key
    exchange; 82 / 99 skip a request still unanswered from less than 60 s ago."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        e2ee_on(c, enable=False)
        fake.e2ee_enable = True
        fake.send_errors = [82]
        c.send_message(PEER, "hi")
        names = [x[1] for x in fake.calls]
        assert names[names.index("sendMessage"):] == ["sendMessage", "getSettings", "getE2EEPublicKeys",
                                                      "negotiateE2EEPublicKey", "sendMessage"], names
        assert fake.settings_calls == [7] and len(fake.sent[-1][20]) == 5      # resent encrypted
        assert c.e2ee.settings_pending_at == 0                                  # answered: cleared
        # 87: configurations (syncReason 0, region strings unset) first, then settings
        n = len(fake.calls)
        fake.send_errors = [87]
        c.send_message(PEER, "hi")
        got = [x for x in fake.calls[n:] if x[1] in ("getSettings", "getConfigurations", "getE2EEPublicKeys")]
        assert [x[1] for x in got] == ["getConfigurations", "getE2EEPublicKeys", "getSettings",
                                       "getE2EEPublicKeys"], [x[1] for x in got]
        assert got[0][2][7] == 0 and got[0][2][5] == b""
        # 89 right after: 87 / 89 are not throttled
        n = len(fake.calls)
        fake.send_errors = [89]
        try:
            c.send_message(PEER, "hi")      # the chat is disabled (87): a plain send answered 89 fails
        except NativeError:
            pass
        assert [x[1] for x in fake.calls[n:] if x[1] in ("getSettings", "getConfigurations")] == \
            ["getConfigurations", "getSettings"]
    # 82 with the switch off and no answer: the request stays in flight, not sent again for 60 s
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        e2ee_on(c, enable=False)
        fake.fail_methods.add("getSettings")
        for _ in range(2):
            n = len(fake.calls)
            fake.send_errors = [82]
            try:
                c.send_message(PEER, "hi")
            except NativeError:
                pass
            sent = [x[1] for x in fake.calls[n:] if x[1] == "getSettings"]
            assert sent == (["getSettings"] if _ == 0 else []), sent
        assert c.e2ee.settings_pending_at > 0 and not c.e2ee_available()
        c.e2ee.settings_pending_at -= 61                                        # 60 s later
        n = len(fake.calls)
        fake.send_errors = [82]
        try:
            c.send_message(PEER, "hi")
        except NativeError:
            pass
        assert [x[1] for x in fake.calls[n:]].count("getSettings") == 1


def test_mac_e2ee_switch_paths():
    """The in-memory switch: a full sync's getSettings answer is stored but does not change it
    (no notification), its getConfigurations answer does (+ getE2EEPublicKeys); UPDATE_SETTINGS
    (36) → getSettings(3); NOTIFIED_FORCE_SYNC (42, "1" / "0") → getConfigurations(0) then
    getSettings(3); the cache keeps the stored Settings when a later full sync fails step 0."""
    from src.native import sync_cache
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        e2ee_on(c, enable=False)
        assert not c.e2ee_available()
        fake.e2ee_enable = True
        data = c.sync_cache()                              # initialising sync → full sync
        assert data["settings"]["61"] is True and data["steps"]["0"]["status"] == "ok"
        assert not c.e2ee_available()                      # stored only (step 0 does not notify)
        names = _full_names(fake)
        i = names.index("getConfigurations")
        assert "getE2EEPublicKeys" not in names[i:i + 2]   # step 7 notified, but E2EE still off
        # UPDATE_SETTINGS without params: nothing; with param1: getSettings(3) → on + key exchange
        n = len(fake.calls)
        c._apply_sync({"operationResponse": {"operations": [{"revision": 900, "type": 36}]}}, initial=False)
        assert [x[1] for x in fake.calls[n:]] == []
        c._apply_sync({"operationResponse": {"operations": [{"revision": 901, "type": 36, "param1": "x"}]}},
                      initial=False)
        assert [x[1] for x in fake.calls[n:]] == ["getSettings", "getE2EEPublicKeys"]
        assert fake.settings_calls[-1] == 3 and c.e2ee_available()
        # NOTIFIED_FORCE_SYNC: only "1" / "0"
        fake.config_map = {"function.e2ee": "N"}
        for p1, p3, want in (("2", "0", []), ("1", "", []),
                             ("1", "0", ["getConfigurations", "getSettings"])):
            n = len(fake.calls)
            c._apply_sync({"operationResponse": {"operations": [
                {"revision": 902, "type": 42, "param1": p1, "param3": p3}]}}, initial=False)
            assert [x[1] for x in fake.calls[n:]] == want, (p1, p3)
        assert not c.e2ee_available()                      # function.e2ee "N" from the answer
        # a later full sync whose getSettings fails keeps the stored Settings
        fake.fail_methods.add("getSettings")
        c._full_sync_pending = []
        c._run_pending_full_sync()
        assert sync_cache.load(c.cache_path())["settings"]["61"] is True


def test_mac_unread_counters():
    """LINE for Mac unread counters (ChatMergeTask): seeded by the full sync chat list
    (lastSeenMessageId vs the last message: at least 1), +1 per counted RECEIVE_MESSAGE (not old,
    not a duplicate, not CHATEVENT, not a finished call), -1 for a destroyed unread message,
    0 on SEND_CHAT_CHECKED / SEND_CHAT_REMOVED; kept in the cache file; no request of its own."""
    from src.account import Account
    from src.common.pacing import Pacer
    from src.native.backend import NativeBackend
    FS_MAX = 0x7FFFFFFFFFFFFFFF

    def recv(rev, mid, frm=PEER, to=ME, ct=0, meta=None, to_type=0):
        return {"revision": rev, "type": 26, "message": {
            "from": frm, "to": to, "toType": to_type, "id": str(mid), "createdTime": 1700000000000 + mid,
            "contentType": ct, "contentMetadata": meta or {}, "text": f"m{mid}"}}

    def ops(*o):
        return {"operationResponse": {"operations": list(o)}}

    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        # SyncType 8: PEER's history (box lastSeenMessageId 7): 41 and 9 count, 8 is mine, 5 is
        # older than lastSeen; the group (no lastSeenMessageId) has 150 messages: 3 pages
        fake.history = {PEER: [{"from": PEER, "to": ME, "id": "41", "text": "hi"},
                               {"from": PEER, "to": ME, "id": "9", "text": "a"},
                               {"from": ME, "to": PEER, "id": "8", "text": "b"},
                               {"from": PEER, "to": ME, "id": "5", "text": "c"}],
                        GROUPS[0]: [{"from": FRIEND2, "to": GROUPS[0], "id": str(i), "text": "x"}
                                    for i in range(100, 250)]}
        c.sync_cache()
        st = c.unread_state()
        assert st[PEER]["count"] == 2 and st[PEER]["exact"] is True and st[PEER]["checkedId"] == "7"
        assert st[GROUPS[0]]["count"] == 0 and st[GROUPS[0]]["exact"] is True
        prev = [x[2] for x in fake.calls if x[1] == "getPreviousMessagesV2WithRequest"]
        grp = [r[2] for r in prev if r[2][1] == GROUPS[0].encode()]
        assert [r[2][2] for r in grp] == [FS_MAX, 150, 100] and all(r[3] == 100 for r in grp)
        assert all(r[3] == 4 for r in prev)
        b = NativeBackend(c)
        boxes = {x["id"]: x for x in b.message_boxes()}
        assert boxes[PEER]["unreadCount"] == 2 and boxes[PEER]["unreadExact"] is True
        assert boxes[GROUPS[0]]["unreadCount"] == 0
        c._apply_sync(ops({"revision": 999, "type": 40, "param1": PEER, "param2": "41"}), initial=False)
        c._apply_sync(ops(recv(999, 41)), initial=False)               # the box's message: ignored
        assert c.unread_state()[PEER]["count"] == 0
        c._apply_sync(ops(recv(999, 41)), initial=False)
        st = c.unread_state()
        st[PEER].update(count=1, exact=False)                          # as before: seeded state
        from src.native import sync_cache as SC
        data = SC.load(c.cache_path()); data["unread"] = st; SC.save(c.cache_path(), data)
        n = len(fake.calls)
        c._apply_sync(ops(recv(1000, 42), recv(1000, 42), recv(1001, 40)), initial=False)
        assert c.unread_state()[PEER]["count"] == 2                    # duplicate / older: not counted
        c._apply_sync(ops(recv(1002, 43, ct=18), recv(1003, 44, ct=6, meta={"RESULT": "NORMAL"}),
                          recv(1004, 45, ct=6, meta={"RESULT": "CANCELED"}),
                          recv(1005, 46, ct=6, meta={"GC_EVT_TYPE": "E", "RESULT": "x"})), initial=False)
        st = c.unread_state()[PEER]
        assert st["count"] == 3 and st["lastMessageId"] == "46"
        c._apply_sync(ops({"revision": 1006, "type": 65, "param1": PEER, "param2": "45"},
                          {"revision": 1007, "type": 65, "param1": PEER, "param2": "999"}), initial=False)
        assert c.unread_state()[PEER]["count"] == 2                    # only a known unread message
        c._apply_sync(ops({"revision": 1008, "type": 40, "param1": PEER, "param2": "46"}), initial=False)
        st = c.unread_state()[PEER]
        assert st["count"] == 0 and st["exact"] is True and st["checkedId"] == "46"
        c._apply_sync(ops(recv(1009, 47), {"revision": 1010, "type": 40, "param1": PEER, "param2": "10"}),
                      initial=False)
        assert c.unread_state()[PEER]["count"] == 1                    # an older checked id is ignored
        # a group chat known only from operations
        c._apply_sync(ops(recv(1011, 50, frm=FRIEND2, to=GROUPS[1], to_type=2)), initial=False)
        assert c.unread_state()[GROUPS[1]]["count"] == 1
        boxes = {x["id"]: x for x in b.message_boxes()}
        assert boxes[GROUPS[1]]["unreadCount"] == 1 and boxes[GROUPS[1]]["lastMessages"][0]["id"] == "50"
        assert boxes[PEER]["lastMessages"][0]["id"] == "47"            # newer than the cached box
        u = Account(b, Pacer(enabled=False)).list_unread(exclude_official=False)
        assert {x["chat_id"]: x["unread"] for x in u["chats"]} == {PEER: 1, GROUPS[1]: 1}
        c._apply_sync(ops({"revision": 1012, "type": 41, "param1": GROUPS[1]}), initial=False)
        assert c.unread_state()[GROUPS[1]]["count"] == 0
        assert [x[1] for x in fake.calls[n:]] == []                    # nothing asked of the server
        # kept across a restart, and through the next full sync (its box is the same last message)
        c2 = NativeClient("OLD", ME, transport=NativeTransport(client=fake), e2ee=False)
        assert c2.unread_state()[PEER]["count"] == 1
        c2._full_sync_pending = []
        c2._run_pending_full_sync()
        assert c2.unread_state()[PEER]["count"] == 2 and c2.unread_state()[PEER]["exact"] is True  # recounted


def test_mac_unread_message_filter_and_subprofile():
    """count_message: mine, UNSENT, CHATEVENT, finished calls are not unread; SyncType 10 sends
    nothing for a single-profile account and fails (nothing sent) with several profiles."""
    from src.native import sync_cache as SC
    from src.native.fullsync import MacFullSync, StepFailed
    m = {"from": PEER, "to": ME, "id": "1", "contentType": 0}
    assert SC.count_message(m, ME) and not SC.count_message({**m, "from": ME}, ME)
    assert not SC.count_message({**m, "contentMetadata": {"UNSENT": "true"}}, ME)
    assert not SC.count_message({**m, "contentType": 18}, ME)
    assert SC.count_message({**m, "contentType": 6, "contentMetadata": {"RESULT": "CANCELED"}}, ME)
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        fs = MacFullSync(c)
        fs.data["profiles"] = [{"mid": ME}, {"mid": ME + "x"}]
        assert fs._step_10() == {"sent": []}                       # premium switch off
        SC.save(c.cache_path(), {"configurations": {"configMap": {"function.premium.common.service": "Y"}}})
        n = len(fake.calls)
        try:
            fs._step_10()
            raise AssertionError("must fail")
        except StepFailed:
            pass
        fs.data["profiles"] = [{"mid": ME}]
        assert fs._step_10() == {"sent": []} and len(fake.calls) == n


def test_mac_global_events():
    """processSyncCmdResponseForUEN: events' lastRevision > 0 replaces lastGlobalRevision /
    lastIndividualRevision (sent in the next sync); a GlobalEvent of type 11 schedules
    getConfigurations(…, 0) after its delay (0 with maxDelayHardLimit), one job at a time."""
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        assert (c._global_rev, c._individual_rev) == (0, 0)
        resp = {"operationResponse": {
            "globalEvents": {"events": {"11": {"type": 11, "maxDelayHardLimit": True},
                                        "1": {"type": 1, "maxDelayHardLimit": True}}, "lastRevision": 77},
            "individualEvents": {"events": [3], "lastRevision": 55}}}
        n = len(fake.calls)
        c._apply_sync(resp, initial=False)
        assert (c._global_rev, c._individual_rev) == (77, 55)
        job = c._global_event_jobs.get(1)
        job.join(5)
        assert [x[1] for x in fake.calls[n:]] == ["getConfigurations"]
        assert [x[2] for x in fake.calls[n:]][0][7] == 0
        c._apply_sync({"operationResponse": {"globalEvents": {"lastRevision": 0}}}, initial=False)
        assert c._global_rev == 77                                       # 0 does not replace it
        # a delayed job is not added twice
        c._mac_events({"globalEvents": {"events": {"11": {"type": 11, "minDelayInMinutes": 5,
                                                          "maxDelayInMinutes": 5}}}})
        first = c._global_event_jobs[1]
        c._mac_events({"globalEvents": {"events": {"11": {"type": 11, "maxDelayHardLimit": True}}}})
        assert c._global_event_jobs[1] is first and 299 <= first.interval <= 300
        first.cancel()
        fake.sync_round = 99
        c.sync_once(500, c._global_rev, c._individual_rev)
        assert fake.sync_revs[-1] == (77, 55)


def test_full_sync_not_requested():
    from src.account.backend import LineError
    from src.native.backend import NativeBackend
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d), e2ee=False)
        fake.init_full_sync = False
        b = NativeBackend(c)
        for call in (lambda: b.contacts([PEER]), b.all_chat_mids, b.message_boxes):
            try:
                call()
                raise AssertionError("must raise")
            except LineError as e:
                assert "伺服器未要求全量同步" in str(e)
        assert _full_names(fake) == ["getProfile", "sync"]               # one initialising sync only
        assert not (Path(d) / f"native_cache_{ME}.json").exists()


def test_full_sync_failure_not_retried_and_continues():
    from src.account.backend import LineError
    from src.native.backend import NativeBackend
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.fail_methods = {"getSettings", "getContactsV3"}
        data = c.sync_cache()
        st = {k: v["status"] for k, v in data["steps"].items()}
        assert st["0"] == "failed" and st["1"] == "failed" and st["6"] == "ok" and st["4"] == "ok"
        names = _full_names(fake)
        assert names.count("getSettings") == 1 and names.count("getContactsV3") == 1   # no retry
        assert "getBuddyDetail" not in names
        assert data["groupsStatus"] == "ok" and data["contactsStatus"].startswith("failed")
        b = NativeBackend(c)
        try:
            b.contacts([PEER])
            raise AssertionError("must raise")
        except LineError as e:
            assert "did not get the contacts" in str(e)
        assert b.groups([GROUPS[0]]) and b.message_boxes()
        assert names.count("sync") == 1                                  # not restarted


def test_full_sync_legacy_branch_sends_nothing():
    with tempfile.TemporaryDirectory() as d:
        c, fake, _ = make(Path(d))
        fake.config_map = {"function.client_internal.use_getcontacts_v3": "n"}
        data = c.sync_cache()
        assert data["steps"]["1"]["status"] == "failed" and "legacy" in data["steps"]["1"]["error"]
        names = _full_names(fake)
        assert not (set(names) & (RELATION_METHODS | {"getAllChatMids", "getChats", "getBuddyDetail",
                                                       "getAllContactIds", "getContactsV2"}))
        assert data["steps"]["4"]["status"] == "ok"


def test_mac_config_int64_like_0x1013a9890():
    from src.native.backend import mac_config_int64 as f
    D = 86400000
    assert f(None, D) == D and f("", D) == D and f("abc!", D) == 0xABC and f("zz", D) == D
    assert f("3600000", D) == 3600000 and f(" 42ms", D) == 42 and f("1" * 20, D) == D
    assert f("0x10", D) == 16 and f("-1", D) == 0xFFFFFFFF            # "%x" / "%ull": low 32 bits
    assert f("9" * 19, D) == (1 << 63) - 1                             # strtoll saturates


def test_mac_unsend_time_limit_from_stored_configurations():
    import time as _t
    from src.account.account import Account
    from src.native import sync_cache as SC
    from src.native.backend import NativeBackend
    from src.android.backend import AndroidBackend
    with tempfile.TemporaryDirectory() as d:
        c, _, _ = make(Path(d))
        b = NativeBackend(c)
        assert b.unsend_time_limit_ms(PEER) == 86400000                   # no configMap → default
        SC.save(c.cache_path(), {"configurations": {"configMap": {
            "function.chatroom.message.unsend.timelimit": "60000",
            "function.square.chatroom.message.unsend.timelimit": "120000"}}})
        assert b.unsend_time_limit_ms(PEER) == 60000 and b.unsend_time_limit_ms(GROUPS[0]) == 60000
        assert b.unsend_time_limit_ms("m" + "1" * 32) == 120000           # Square key
        a = object.__new__(AndroidBackend)
        a.c = c
        assert a.unsend_time_limit_ms(PEER) == 86400000                   # Android unchanged

        class B:                                                          # Account passes chat_id
            unsend_limit_per_chat = True
            history_supported = True
            mid = ME
            sent = []
            def unsend_time_limit_ms(self, chat_id): return 60000
            def unsend(self, mid): self.sent.append(mid)
        acc = object.__new__(Account)
        acc.b, acc._recent = B(), {}
        import threading
        acc._lock = threading.RLock()
        acc.pacer = type("P", (), {"before_unsend": lambda self: None})()
        now = int(_t.time() * 1000)
        msgs = {"old": {"id": "old", "from": ME, "createdTime": now - 61000},
                "new": {"id": "new", "from": ME, "createdTime": now - 1000}}
        acc.find_message = lambda chat, mid: msgs.get(mid)
        try:
            acc.unsend_message(PEER, "old")
            raise AssertionError("must refuse")
        except ValueError as e:
            assert "too late" in str(e) and "1 min" in str(e)
        assert acc.unsend_message(PEER, "new")["unsent"] and B.sent == ["new"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native client offline tests passed")
