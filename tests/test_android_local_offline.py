"""LINE for Android local state, offline (AUDIT_USER_ACTIONS): persistent E2EE negotiation and keys
(lh8.h0), the in-memory negative caches (lh8.t / lh8.r), no getLastE2EEPublicKeys after unwrapping a
group key, a group whose stored key is missing goes plain (h0.z), and the backend reading contacts /
groups / read ranges / the profile from android_local.json before asking the server. No network;
state files go to a temp dir.
"""
import base64
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.account.backend import LineError  # noqa: E402
from src.android.backend import AndroidBackend  # noqa: E402
from src.android.e2ee import AndroidE2EE, UnresolvableKey  # noqa: E402
from src.android.local_store import AndroidLocalStore, local_file  # noqa: E402
from src.android.local_db import AndroidLocalDB, db_file  # noqa: E402
from src.native import e2ee as E  # noqa: E402
from src.native import keychain as KC  # noqa: E402
from src.native.e2ee import E2EEError  # noqa: E402

ME, PEER, OTHER, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "c" * 32, "c" + "d" * 32


def b64(x: bytes) -> str:
    return base64.b64encode(x).decode()


class TalkError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"code={code}")


class FakeE2EEClient:
    platform = "android"

    def __init__(self, tmp: Path, pubs: dict, group_sk=None):
        self.mid = ME
        self.device = SimpleNamespace(tokens_file=tmp / "android_tokens.json",
                                      e2ee_keys_file=tmp / "android_e2ee_keys.json")
        self.pubs, self.group_sk, self.calls = pubs, group_sk, []
        self.bad_mids: set = set()

    def negotiate_e2ee_public_key(self, mid):
        self.calls.append(("negotiate", mid))
        kid, pub = self.pubs[mid]
        return {"allowedTypes": [0, 15], "publicKey": {"keyId": kid, "keyData": pub}, "specVersion": 2}

    def get_e2ee_public_key(self, mid, ver, kid):
        self.calls.append(("getE2EEPublicKey", mid, kid))
        if mid in self.bad_mids:
            raise TalkError(5)                                    # NOT_FOUND
        return {"keyId": kid, "keyData": self.pubs[mid][1]}

    def get_last_e2ee_public_keys(self, chat):
        self.calls.append(("getLastE2EEPublicKeys", chat))
        return {m: {"keyId": k, "keyData": p} for m, (k, p) in self.pubs.items()}

    def get_last_e2ee_group_shared_key(self, ver, chat):
        self.calls.append(("getLastE2EEGroupSharedKey", chat))
        return self.group_sk

    def get_e2ee_group_shared_key(self, ver, chat, gid):
        self.calls.append(("getE2EEGroupSharedKey", chat, gid))
        return {**self.group_sk, "groupKeyId": gid}

    def register_e2ee_group_key(self, ver, chat, mids, key_ids, wrapped):
        self.calls.append(("registerE2EEGroupKey", chat, tuple(mids), tuple(key_ids)))
        if getattr(self, "register_error", None):
            raise TalkError(self.register_error)
        i = mids.index(ME)
        return {"keyVersion": 1, "groupKeyId": 12, "creator": ME, "creatorKeyId": key_ids[i], "receiver": ME,
                "receiverKeyId": key_ids[i], "encryptedSharedKey": wrapped[i], "allowedTypes": [0, 15],
                "specVersion": 2}


def setup(tmp: Path):
    keys = {}
    for mid, kid in ((ME, 11), (PEER, 22), (OTHER, 33)):
        priv, pub = E.generate_key()
        keys[mid] = (kid, priv, pub)
    KC.save_keys(ME, {11: {"keyId": 11, "privateKey": b64(keys[ME][1]), "publicKey": b64(keys[ME][2])}},
                 tmp / "android_e2ee_keys.json")
    pubs = {m: (k[0], k[2]) for m, k in keys.items()}
    # a group key created by OTHER, wrapped for ME's key 11
    gpriv, _ = E.generate_key()
    wrapped = E.wrap_group_key(E.shared_secret(keys[OTHER][1], keys[ME][2]), gpriv)
    sk = {"keyVersion": 1, "groupKeyId": 9, "creator": OTHER, "creatorKeyId": 33, "receiver": ME,
          "receiverKeyId": 11, "encryptedSharedKey": wrapped, "allowedTypes": [0, 15], "specVersion": 2}
    return keys, pubs, sk


def test_negotiation_persists():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        keys, pubs, sk = setup(tmp)
        c = FakeE2EEClient(tmp, pubs, sk)
        e = AndroidE2EE(c)
        info = e.negotiate(PEER)
        assert info["keyId"] == 22 and c.calls == [("negotiate", PEER)]
        e.negotiate(GROUP)
        # h0.l(): no getLastE2EEPublicKeys after unwrapping (only h0.b() registration calls it)
        assert [x[0] for x in c.calls] == ["negotiate", "getLastE2EEGroupSharedKey", "getE2EEPublicKey"]
        msg = {"from": ME, "to": PEER, "toType": 0, "contentType": 0, "text": "hi", "contentMetadata": {}}
        assert e.encrypt_message(msg)["chunks"]
        # a new process: the stored state is used, nothing is negotiated again (h0.B() false)
        c2 = FakeE2EEClient(tmp, pubs, sk)
        e2 = AndroidE2EE(c2)
        assert e2.negotiate(PEER)["keyId"] == 22 and e2.negotiate(GROUP)["keyId"] == 9
        assert e2.encrypt_message(msg)["chunks"]
        gmsg = {**msg, "to": GROUP, "toType": 2}
        assert e2.encrypt_message(gmsg)["chunks"] and c2.calls == []
        # forced (82/84/86/88/90 resend): negotiated again
        e2.negotiate(PEER, force=True)
        assert c2.calls == [("negotiate", PEER)]
        # 98 / 100 → h0.z(chat): "not encrypted, checked", stored
        e2.mark_plain(PEER)
        assert AndroidE2EE(FakeE2EEClient(tmp, pubs, sk)).negotiate(PEER) is None


def test_group_key_missing_goes_plain():
    """mk8.b.a(): group enabled, but the stored keyId has no local group key → h0.z, plain."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        e = AndroidE2EE(FakeE2EEClient(tmp, pubs, sk))
        e.negotiate(GROUP)
        store = AndroidLocalStore(local_file(tmp / "android_tokens.json"), ME)
        store.put("e2ee", "groupKeys", {})                    # the key row is gone
        c2 = FakeE2EEClient(tmp, pubs, sk)
        e2 = AndroidE2EE(c2)
        assert e2.negotiate(GROUP) is None and c2.calls == []
        msg = {"from": ME, "to": GROUP, "toType": 2, "contentType": 0, "text": "hi", "contentMetadata": {}}
        assert e2.encrypt_message(msg) is msg
        assert AndroidE2EE(FakeE2EEClient(tmp, pubs, sk)).negotiate(GROUP) is None     # stays checked


def test_negative_caches():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = FakeE2EEClient(tmp, pubs, sk)
        c.bad_mids.add(PEER)
        e = AndroidE2EE(c)
        for _ in range(3):                                    # lh8.t: one request, then no more
            try:
                e.fetch_public_key(PEER, 22)
            except (TalkError, UnresolvableKey):
                pass
        assert c.calls == [("getE2EEPublicKey", PEER, 22)]
        # lh8.r: the creator key is unresolvable → CREATOR_KEY_UNAVAILABLE, no second request
        c.bad_mids.add(OTHER)
        for _ in range(2):
            try:
                e.fetch_group_key(GROUP, 9)
            except (TalkError, UnresolvableKey):
                pass
        assert [x[0] for x in c.calls[1:]] == ["getE2EEGroupSharedKey", "getE2EEPublicKey"]
        # wrapped for a key this device does not have → MY_KEY_MISSING, nothing retried
        c.group_sk = {**sk, "receiverKeyId": 99}
        for _ in range(2):
            try:
                e.fetch_group_key(GROUP, 10)
            except (E2EEError, UnresolvableKey):
                pass
        assert [x for x in c.calls if x[0] == "getE2EEGroupSharedKey"][1:] == [("getE2EEGroupSharedKey", GROUP, 10)]
        # the latest key not wrapped for us: h0.l registers a new group key (b(chat))
        fc = FakeE2EEClient(tmp, pubs, {**sk, "receiverKeyId": 99})
        try:
            AndroidE2EE(fc).negotiate(GROUP)
        except Exception:                      # noqa: BLE001 — the fake may not answer the registration
            pass
        assert "getLastE2EEPublicKeys" in [x[0] for x in fc.calls]


class FakeBackendClient:
    """Just what AndroidBackend's local-first reads use."""

    def __init__(self, tmp: Path):
        self.mid = ME
        self.e2ee = None
        self.local = AndroidLocalStore(local_file(tmp / "android_tokens.json"), ME)
        self.local_db = AndroidLocalDB(db_file(tmp / "android_tokens.json"), ME)
        self.calls = []

    def send_chat_checked(self, chat, mid):
        self.calls.append(("sendChatChecked", chat, mid))

    def get_contacts(self, mids, sync_reason=8):
        self.calls.append(("getContactsV3", tuple(mids), sync_reason))
        return {m: {"mid": m, "displayName": m[:4]} for m in mids}

    def get_chats(self, mids, with_members=True, with_invitees=True):
        self.calls.append(("getChats", tuple(mids)))
        return [{"chatMid": m, "chatName": "G"} for m in mids]

    def get_message_read_range(self, mids):
        self.calls.append(("getMessageReadRange", tuple(mids)))
        return [{"chatId": m, "ranges": {PEER: [{"startMessageId": "1", "endMessageId": "100"}]}} for m in mids]

    def get_profile(self, sync_reason=1):
        self.calls.append(("getProfile", sync_reason))
        return {"mid": ME, "displayName": "Me"}


def test_backend_local_first():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = FakeBackendClient(tmp)
        b = AndroidBackend(c)
        # contacts / groups / own profile: local only (no app user action asks the server for them)
        assert b.contacts([PEER, OTHER]) == {} and b.profile == {} and c.calls == []
        try:
            b.groups([GROUP])
        except LineError:
            pass
        else:
            raise AssertionError("group fetched")
        assert c.calls == []
        # the member list asks with 1, and only for mids not stored (xm3.d.m)
        assert b.group_member_contacts([PEER, "u" + "e" * 32])
        assert b.group_member_contacts([PEER]) and c.calls == [("getContactsV3", (PEER, "u" + "e" * 32), 1)]
        assert b.contacts([PEER])[PEER]["displayName"] == "ubbb"          # stored now
        c.calls.clear()
        assert b.read_ranges(PEER) == b.read_ranges(PEER)
        assert c.calls == [("getMessageReadRange", (PEER,))]
        c.local.save_profile({"mid": ME, "displayName": "Me"})
        c.local.put_many("groups", {GROUP: {"chatMid": GROUP, "chatName": "G"}})
        # a new process: everything comes from android_local.json
        c2 = FakeBackendClient(tmp)
        b2 = AndroidBackend(c2)
        assert b2.profile["displayName"] == "Me" and b2.groups([GROUP])[GROUP]["chatName"] == "G"
        b2.contacts([PEER]), b2.read_ranges(PEER), b2.read_ranges(GROUP)
        assert c2.calls == [("getMessageReadRange", (GROUP,))]


def test_account_without_history():
    """Account on a backend without history: no history request, sent messages stay known."""
    from src.account.account import Account
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        c = FakeBackendClient(tmp)
        b = AndroidBackend(c)
        a = Account(b)
        a.pacer.enabled = False
        # history is the local chat_history (android_local.db): empty, no request
        assert a.get_messages(PEER)["messages"] == [] and a.search_messages(PEER, "x")["matches"] == []
        assert c.calls == []
        a._remember_sent(PEER, {"id": "77", "from": ME, "to": PEER, "createdTime": "1700000000000",
                                "contentType": 0, "text": "hi", "contentMetadata": {}})
        assert a.find_message(PEER, "77") and a.find_message(PEER, "78") is None
        assert c.local_db.message("77")["text"] == "hi"           # sent → chat_history (kk8.e4)
        assert c.local_db.chat(PEER)["message_count"] == 0         # own message: not unread
        st = a.get_read_status(PEER)
        assert [m["id"] for m in st["messages"]] == ["77"] and st["messages"][0]["read_count"] == 1
        a.get_read_status(PEER, refresh=True)
        assert [x[0] for x in c.calls].count("getMessageReadRange") == 1
        try:
            a.unsend_message(PEER, "78")
        except LookupError as e:
            assert "not found" in str(e)
        assert not any(x[0].startswith("getPrevious") for x in c.calls)


class ErrClient(FakeE2EEClient):
    """getLastE2EEGroupSharedKey / negotiateE2EEPublicKey answering a TalkException."""

    def __init__(self, tmp, pubs, sk=None, negotiate_error=None, group_error=None, no_key=False):
        super().__init__(tmp, pubs, sk)
        self.negotiate_error, self.group_error, self.no_key = negotiate_error, group_error, no_key

    def negotiate_e2ee_public_key(self, mid):
        if self.negotiate_error:
            self.calls.append(("negotiate", mid))
            raise TalkError(self.negotiate_error)
        if self.no_key:
            self.calls.append(("negotiate", mid))
            return {"allowedTypes": [], "specVersion": 2}
        return super().negotiate_e2ee_public_key(mid)

    def get_last_e2ee_group_shared_key(self, ver, chat):
        if self.group_error:
            self.calls.append(("getLastE2EEGroupSharedKey", chat))
            raise TalkError(self.group_error)
        return super().get_last_e2ee_group_shared_key(ver, chat)


def test_negotiation_errors_not_stored():
    """h0.s / h0.l do not catch a TalkException: it propagates and the chat stays unchecked (M2).
    Only "no public key" (s) and 98 / 100 from registration (b) store "not encrypted, checked"."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        for kw, chat in (({"negotiate_error": 10}, PEER), ({"group_error": 10}, GROUP)):
            c = ErrClient(tmp, pubs, sk, **kw)
            e = AndroidE2EE(c)
            try:
                e.negotiate(chat)
            except TalkError as err:
                assert err.code == 10
            else:
                raise AssertionError("error swallowed")
            assert chat not in e._negotiation
            c2 = ErrClient(tmp, pubs, sk, **kw)
            try:
                AndroidE2EE(c2).negotiate(chat)                   # a new process asks again
            except TalkError:
                pass
            assert len(c2.calls) == 1
        c = ErrClient(tmp, pubs, sk, no_key=True)
        assert AndroidE2EE(c).negotiate(PEER) is None
        c2 = ErrClient(tmp, pubs, sk)
        assert AndroidE2EE(c2).negotiate(PEER) is None and c2.calls == []        # stored: checked


def test_group_not_found_registers_once():
    """h0.l(): NOT_FOUND → h0.b() exactly once (M3): getLastE2EEPublicKeys → registerE2EEGroupKey,
    wrapped for every member with our current key; the answer carrying our wrapped key is the group
    key we generated. A 99 from the registration is not retried here."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        keys, pubs, sk = setup(tmp)
        c = ErrClient(tmp, pubs, sk, group_error=5)
        e = AndroidE2EE(c)
        info = e.negotiate(GROUP)
        assert [x[0] for x in c.calls] == ["getLastE2EEGroupSharedKey", "getLastE2EEPublicKeys",
                                           "registerE2EEGroupKey"], c.calls
        reg = c.calls[-1]
        assert set(reg[2]) == {ME, PEER, OTHER} and dict(zip(reg[2], reg[3]))[ME] == 11
        assert info["keyId"] == 12 and 12 in e._group_keys[GROUP]
        gmsg = {"from": ME, "to": GROUP, "toType": 2, "contentType": 0, "text": "hi", "contentMetadata": {}}
        out = e.encrypt_message(gmsg)
        assert out["chunks"] and int.from_bytes(out["chunks"][4], "big") == 12
        # every member can unwrap it with its own key (the key we generated)
        gpriv = e._group_keys[GROUP][12]["private"]
        wrapped_peer = E.wrap_group_key(E.shared_secret(keys[ME][1], keys[PEER][2]), gpriv)
        assert E.unwrap_group_key(E.shared_secret(keys[PEER][1], keys[ME][2]), wrapped_peer) == gpriv
        # stored: a new process uses it without a request
        c2 = FakeE2EEClient(tmp, pubs, sk)
        assert AndroidE2EE(c2).negotiate(GROUP)["keyId"] == 12 and c2.calls == []
        # 99 from registerE2EEGroupKey: propagates after one round
        c3 = ErrClient(tmp, pubs, sk, group_error=5)
        c3.register_error = 99
        try:
            AndroidE2EE(c3).negotiate("c" + "f" * 32)
        except TalkError as err:
            assert err.code == 99
        else:
            raise AssertionError("no error")
        assert [x[0] for x in c3.calls].count("registerE2EEGroupKey") == 1
        # 98 / 100 from registerE2EEGroupKey: h0.z(chat), not encrypted
        c4 = ErrClient(tmp, pubs, sk, group_error=5)
        c4.register_error = 100
        assert AndroidE2EE(c4).negotiate("c" + "e" * 32) is None
        assert AndroidE2EE(FakeE2EEClient(tmp, pubs, sk)).negotiate("c" + "e" * 32) is None


def test_register_own_key_mismatch():
    """h0.b(): our own entry must carry the current key id, else nh8.a and nothing is registered."""
    from src.android.e2ee import OwnKeyMissing
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        pubs = {**pubs, ME: (99, pubs[ME][1])}
        c = FakeE2EEClient(tmp, pubs, sk)
        try:
            AndroidE2EE(c).register_group_key(GROUP)
        except OwnKeyMissing:
            pass
        else:
            raise AssertionError("registered")
        assert [x[0] for x in c.calls] == ["getLastE2EEPublicKeys"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all android local-state offline tests passed")
