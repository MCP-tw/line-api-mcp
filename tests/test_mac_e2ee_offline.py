"""LINE for Mac E2EE bookkeeping, offline (research AUDIT_MAC_E2EE.md): stored ChatE2EEKey records
reused after a restart, dummy record on a failed 1:1 negotiation, disabled chats stay plain, no
getLastE2EEPublicKeys after unwrapping a group key, failed key fetches not repeated, no other-key
fallback (previous group key or fail), recreateGroupKey limit 4, registerE2EEGroupKey errors →
plain, own key mismatch → disabled. No network; state files go to a temp dir.
"""
import base64
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.native import e2ee as E  # noqa: E402
from src.native import keychain as KC  # noqa: E402
from src.native.e2ee import E2EEError  # noqa: E402
from src.native.local_store import LocalStore, local_file  # noqa: E402
from src.native.mac_e2ee import MacE2EE  # noqa: E402

ME, PEER, OTHER, GROUP = "u" + "a" * 32, "u" + "b" * 32, "u" + "c" * 32, "c" + "d" * 32


def b64(x: bytes) -> str:
    return base64.b64encode(x).decode()


class TalkError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"code={code}")


class Fake:
    platform = "mac"

    def __init__(self, tmp, pubs, group_sk=None):
        self.mid = ME
        self.device = SimpleNamespace(tokens_file=tmp / "native_tokens.json",
                                      e2ee_keys_file=tmp / "native_e2ee_keys.json")
        self.pubs, self.group_sk, self.calls = pubs, group_sk, []
        self.negotiate_error = None
        self.last_group_error = None
        self.register_errors: list = []
        self.bad_mids: set = set()
        self.my_listed_key = None

    def negotiate_e2ee_public_key(self, mid):
        self.calls.append(("negotiateE2EEPublicKey", mid))
        if self.negotiate_error:
            raise TalkError(self.negotiate_error)
        kid, pub = self.pubs[mid]
        return {"allowedTypes": [0, 15], "publicKey": {"keyId": kid, "keyData": pub}, "specVersion": 2}

    def get_e2ee_public_key(self, mid, ver, kid):
        self.calls.append(("getE2EEPublicKey", mid, kid))
        if mid in self.bad_mids:
            raise TalkError(5)
        return {"keyId": kid, "keyData": self.pubs[mid][1]}

    def get_last_e2ee_public_keys(self, chat):
        self.calls.append(("getLastE2EEPublicKeys", chat))
        out = {m: {"keyId": k, "keyData": p} for m, (k, p) in self.pubs.items()}
        if self.my_listed_key:
            out[ME] = self.my_listed_key
        return out

    def get_last_e2ee_group_shared_key(self, ver, chat):
        self.calls.append(("getLastE2EEGroupSharedKey", chat))
        if self.last_group_error:
            raise TalkError(self.last_group_error)
        return self.group_sk

    def get_e2ee_group_shared_key(self, ver, chat, gid):
        self.calls.append(("getE2EEGroupSharedKey", chat, gid))
        return {**self.group_sk, "groupKeyId": gid}

    def register_e2ee_group_key(self, ver, chat, mids, kids, wrapped):
        self.calls.append(("registerE2EEGroupKey", chat))
        if self.register_errors:
            raise TalkError(self.register_errors.pop(0))
        i = mids.index(ME)
        return {"keyVersion": 1, "groupKeyId": 50, "creator": ME, "creatorKeyId": kids[i], "receiver": ME,
                "receiverKeyId": kids[i], "encryptedSharedKey": wrapped[i], "allowedTypes": [0, 15],
                "specVersion": 2}


def setup(tmp):
    keys = {m: (kid, *E.generate_key()) for m, kid in ((ME, 11), (PEER, 22), (OTHER, 33))}
    KC.save_keys(ME, {11: {"keyId": 11, "privateKey": b64(keys[ME][1]), "publicKey": b64(keys[ME][2])}},
                 tmp / "native_e2ee_keys.json")
    pubs = {m: (k[0], k[2]) for m, k in keys.items()}
    gpriv, _ = E.generate_key()
    sk = {"keyVersion": 1, "groupKeyId": 9, "creator": OTHER, "creatorKeyId": 33, "receiver": ME,
          "receiverKeyId": 11, "encryptedSharedKey": E.wrap_group_key(E.shared_secret(keys[OTHER][1], keys[ME][2]), gpriv),
          "allowedTypes": [0, 15], "specVersion": 2}
    return keys, pubs, sk


def names(calls):
    return [x[0] for x in calls]


MSG = {"from": ME, "to": PEER, "toType": 0, "contentType": 0, "text": "hi", "contentMetadata": {}}


def test_records_reused_after_restart():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = Fake(tmp, pubs, sk)
        e = MacE2EE(c)
        assert e.encrypt_message(MSG)["chunks"] and e.encrypt_message({**MSG, "to": GROUP, "toType": 2})["chunks"]
        # no getLastE2EEPublicKeys after unwrapping the group key (only recreateGroupKey calls it)
        assert names(c.calls) == ["negotiateE2EEPublicKey", "getLastE2EEGroupSharedKey", "getE2EEPublicKey"]
        c2 = Fake(tmp, pubs, sk)
        e2 = MacE2EE(c2)                                         # a new process
        assert e2.encrypt_message(MSG)["chunks"] and e2.encrypt_message({**MSG, "to": GROUP, "toType": 2})["chunks"]
        assert c2.calls == []
        e2.negotiate(PEER, force=True)                           # 82 / 84 / 86
        assert names(c2.calls) == ["negotiateE2EEPublicKey"]


def test_failed_negotiation_and_disabled_chats_stay_plain():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = Fake(tmp, pubs, sk)
        c.negotiate_error = 81
        e = MacE2EE(c)
        try:                                                     # this message is dropped (cancelAll)
            e.encrypt_message(MSG)
        except TalkError:
            pass
        else:
            raise AssertionError("failed negotiation sent plain")
        assert e.encrypt_message(MSG) is MSG                     # dummy stored → later messages plain
        c2 = Fake(tmp, pubs, sk)
        assert MacE2EE(c2).encrypt_message(MSG) is MSG and c2.calls == []    # lastNegotiationTime > 0
        # 88 / 90 / 100 disable the chat in memory only (0x101d65960, no insertOrUpdate): plain
        # in this process, the stored record again after a restart
        c3 = Fake(tmp, pubs, sk)
        e3 = MacE2EE(c3)
        e3.negotiate(GROUP)
        e3.mark_plain(GROUP)
        assert e3.negotiate(GROUP) is None
        c4 = Fake(tmp, pubs, sk)
        assert MacE2EE(c4).negotiate(GROUP)["keyId"] == 9 and c4.calls == []
        # other group errors than NOT_FOUND: nothing stored, the message is not sent encrypted
        c5 = Fake(tmp, pubs, sk)
        c5.last_group_error = 10
        e5 = MacE2EE(c5)
        other_group = "c" + "e" * 32
        try:
            e5.negotiate(other_group)
        except TalkError:
            pass
        else:
            raise AssertionError("group error swallowed")
        assert other_group not in LocalStore(local_file(tmp / "native_tokens.json"), ME).section("e2ee").get("chats", {})


def test_key_fetches_not_repeated_and_no_other_key():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = Fake(tmp, pubs, sk)
        c.bad_mids.add(PEER)
        e = MacE2EE(c)
        for _ in range(3):
            try:
                e.fetch_public_key(PEER, 22)
            except (TalkError, E2EEError):
                pass
        assert names(c.calls) == ["getE2EEPublicKey"]            # < 3 s since the last request
        import src.native.mac_e2ee as ME2
        for _ in range(6):                                       # 3 s apart: at most 4 requests in all
            k = e._failed_user[(PEER, 22)]
            e._failed_user[(PEER, 22)] = (k[0], k[1] - ME2.USER_KEY_RETRY_INTERVAL)
            try:
                e.fetch_public_key(PEER, 22)
            except (TalkError, E2EEError):
                pass
        assert names(c.calls) == ["getE2EEPublicKey"] * 4
        c.calls.clear()
        # wrapped for a key this device does not have: no fallback to another private key
        c.group_sk = {**sk, "receiverKeyId": 99}
        for _ in range(2):
            try:
                e.fetch_group_key(GROUP, 9)
            except E2EEError:
                pass
        assert names(c.calls).count("getE2EEGroupSharedKey") == 1
        # latest key undecryptable: previous key kept ("USE PREVIOUS KEY"), else cancelled
        c2 = Fake(tmp, pubs, sk)
        e2 = MacE2EE(c2)
        assert e2.negotiate(GROUP)["keyId"] == 9
        assert e2._unwrap(GROUP, {**sk, "groupKeyId": 10, "receiverKeyId": 99})["keyId"] == 9
        try:
            e2._unwrap("c" + "f" * 32, {**sk, "receiverKeyId": 99})
        except E2EEError:
            pass
        else:
            raise AssertionError("decrypted with another key")


def test_recreate_group_key_rules():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        # NOT_FOUND → recreate; 99 repeats it, at most 4 per chat
        c = Fake(tmp, pubs, sk)
        c.last_group_error = 5
        c.register_errors = [99, 99, 99, 99, 99]
        e = MacE2EE(c)
        try:
            e.negotiate(GROUP)
        except E2EEError as err:
            assert "limit" in str(err)
        else:
            raise AssertionError("no limit")
        assert names(c.calls).count("getLastE2EEPublicKeys") == 4
        # registerE2EEGroupKey 98 / 100 / others → chat disabled, plain
        g2 = "c" + "1" * 32
        c2 = Fake(tmp, pubs, sk)
        c2.last_group_error = 5
        c2.register_errors = [98]
        e2 = MacE2EE(c2)
        assert e2.negotiate(g2) is None and e2.negotiate(g2) is None
        # success: stored, used without requests later
        g3 = "c" + "2" * 32
        c3 = Fake(tmp, pubs, sk)
        c3.last_group_error = 5
        assert MacE2EE(c3).negotiate(g3)["keyId"] == 50
        c4 = Fake(tmp, pubs, sk)
        assert MacE2EE(c4).negotiate(g3)["keyId"] == 50 and c4.calls == []
        # own key in getLastE2EEPublicKeys differs from ours → disabled, stop
        g4 = "c" + "3" * 32
        c5 = Fake(tmp, pubs, sk)
        c5.last_group_error = 5
        c5.my_listed_key = {"keyId": 11, "keyData": E.generate_key()[1]}
        try:
            MacE2EE(c5).negotiate(g4)
        except E2EEError as err:
            assert "differs" in str(err)
        else:
            raise AssertionError("own key mismatch ignored")
        assert "registerE2EEGroupKey" not in names(c5.calls)


def test_decrypt_keys_used_for_sending():
    """§11 A1 / A3: keys fetched while decrypting are stored and used to send, no negotiation; a
    peer key from getE2EEPublicKey gives specVersion 1; text is always allowed; latest = max keyId."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = Fake(tmp, pubs, sk)
        e = MacE2EE(c)
        e.fetch_public_key(PEER, 22)
        e.fetch_group_key(GROUP, 9)
        c.calls.clear()
        info = e.negotiate(PEER)
        assert info == {"specVersion": 1, "allowedTypes": [0], "keyId": 22}
        enc = e.encrypt_message(MSG)
        assert enc["contentMetadata"]["e2eeVersion"] == "1" and e.negotiate(GROUP)["keyId"] == 9
        assert c.calls == []
        # a disabled chat is enabled again by a key with data (addE2EEPublicKey)
        e.mark_plain(PEER)
        assert e.negotiate(PEER) is None
        e._public_keys[PEER].pop(22)
        e.fetch_public_key(PEER, 22)
        assert e.negotiate(PEER)["keyId"] == 22


def test_global_switch():
    """isE2EEAvailable = functionE2EE && e2eeEnable, two in-memory flags: loaded from what is
    stored when created (nothing stored → e2eeEnable off, function.e2ee on), changed only by
    onGetSettings (re-reads the stored settings) and onServerConfigurationUpdated (the answer's
    configMap), each skipped while the other request of the error path is in flight."""
    from src.native import sync_cache
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, pubs, sk = setup(tmp)
        c = Fake(tmp, pubs, sk)
        c.cache_path = lambda: tmp / f"native_cache_{ME}.json"
        e = MacE2EE(c)
        assert e.available() is False and e.function_e2ee and not e.e2ee_enable    # fresh install
        for settings, cmap, want in (({"61": True}, {}, True), ({"61": True}, {"function.e2ee": "n"}, False),
                                     ({"61": True}, {"function.e2ee": "Y"}, True), ({}, {}, False)):
            sync_cache.save(c.cache_path(), {"settings": settings, "configurations": {"configMap": cmap}})
            assert MacE2EE(c).available() is want, (settings, cmap)            # stored → next start
        # stored without a notification (full sync step 0): this session's flag stays
        e = MacE2EE(c)
        sync_cache.save(c.cache_path(), {"settings": {"61": True}})
        assert e.available() is False
        assert e.on_get_settings() is True and e.available() is True          # onGetSettings re-reads
        assert e.on_configurations({"function.e2ee": "N"}) and e.available() is False
        assert e.on_configurations({}) and e.available() is True              # missing key → on
        # error path 82 / 99 with both in flight: the first answer is skipped
        e.config_pending_at = e.settings_pending_at = 1.0
        assert e.on_configurations({"function.e2ee": "N"}) is False and e.function_e2ee is True
        assert e.config_pending_at == 0 and e.on_get_settings() is True and e.settings_pending_at == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all mac e2ee offline tests passed")
