"""LINE for Android tablet mode (ANDROIDSECONDARY), offline: a fake legy answers the TCompact calls.

Checks the identity headers read from the 26.19.0 app, the QR login with the Android values
(systemName / modelName = Build.MODEL, strict hashKeyChain / PKCS7 key chain, no DB key), the
transport rules (503 retry-after, x-lc, X-Line-Next-Access ignored, x-line-access-refresh-required),
the per-call syncReason values and batch sizes, getContactsV3 on /RE4, full-sync-only list calls
switched off, chat history switched off (getPreviousMessagesV2WithRequest is full sync only), the
compact message protocol (/CA5, /ECA5) byte for byte with routing per yk8.a.c, the two seq
counters (chat_history id, wk8.n0 reqSeq), the token refresh round with bounded retries, events
switched off and the platform registration. No network; state files go to a temp dir.
"""
import base64
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

from test_native_offline import FakeLegy, Resp, key_chain_plain, read_call, reply  # noqa: E402

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.account import get_platform  # noqa: E402
from src.account.backend import LineError  # noqa: E402
from src.android import config as A  # noqa: E402
from src.android.backend import AndroidBackend, AndroidPlatform  # noqa: E402
from src.android.client import AndroidClient, contact_from_v3  # noqa: E402
from src.native import keychain  # noqa: E402
from src.native.qr_login import NativeQRLogin  # noqa: E402
from src.native.transport import NativeError, NativeTransport  # noqa: E402

ME = "u" + "0" * 32
FRIENDS = ["u" + c * 32 for c in "abcde"]


def use_tmp(tmp: Path):
    A.TOKENS_FILE = tmp / "android_tokens.json"
    A.CERT_FILE = tmp / "android_sqr_cert"
    A.E2EE_KEYS_FILE = tmp / "android_e2ee_keys.json"
    A.DB_KEYS_FILE = tmp / "android_db_keys.json"


# the 19 keys in the order java.util.HashSet<a95.e> iterates them (printed by OpenJDK for the same
# puts: HashSet<String> of the provider order, then HashSet<a95.e> with ArrayList[true, k, false].hashCode())
JAVA_BULK_ORDER = [
    "hometab.effect.enabled", "chat.ai.talk.suggestions.communication.agreement", "premium.appfont.fontid",
    "calendar.scheduling.agent.enabled", "chat.silentmessage", "theme.currentid",
    "googleassistant.sync.address.book", "account.login.channel.twofactor.forced", "chat.swipetoreply.enabled",
    "chat.autobackup.frequency", "sticon.keyboard.order", "googleassistant.recommendation.sync.shown",
    "premium.appicon", "account.login.emailpassword.allowed", "sticker.preview", "chat.effect.enabled",
    "chat.scrollpreview.enabled", "sticker.keyboard.order", "chat.calendarhyperlink.enabled"]


def setting_value(v=True):
    """a95.g response {1: a95.f {1: a95.m {1: a95.p {1: booleanValue}, 2: updateTimeMillis}}}."""
    return [[12, 1, [[12, 1, [[12, 1, [[2, 1, v]]], [10, 2, 1700000000000]]]]]]


# after getSettings only notifyRegistrationComplete (the app's later background tasks are not sent)
LATER_TASKS = ["notifyRegistrationComplete"]
# the same account logged in again: the same
LATER_TASKS_AGAIN = ["notifyRegistrationComplete"]


class PostLoginAnswers:
    """The post-login calls (gg5.m) for a fake legy: getProfile, bulkGetSetting, getConfigurations,
    getSettings. fail = {method: TalkException code or "error-key"}; config / e2ee_enable answers."""

    def __init__(self, fail=None, config=None, e2ee_enable=True, revision=7):
        self.fail = dict(fail or {})
        self.config = {"function.e2ee": "Y", "function.media.message.flow.v2.image": "Y"} if config is None else config
        self.e2ee_enable, self.revision = e2ee_enable, revision

    # notifyRegistrationComplete: path and answer
    EXTRA = {
        "notifyRegistrationComplete": ("/S4", []),
    }

    def answer(self, path, name, args, headers):
        if name in self.EXTRA or name in getattr(self, "extra", {}):
            want, fields = {**self.EXTRA, **getattr(self, "extra", {})}[name]
            assert path in ((want,) if isinstance(want, str) else want), (path, name)
            code = self.fail.get(name)
            if isinstance(code, int):
                return Resp(reply(name, [[12, 1, [[8, 1, code], [11, 2, "x"]]]]))
            return Resp(reply(name, fields(args) if callable(fields) else fields))
        if name not in ("getProfile", "bulkGetSetting", "getConfigurations", "getSettings"):
            return None
        assert headers["x-line-access"] in ("ACCESS-A", "TOKEN")
        assert path == ("/US4" if name == "bulkGetSetting" else "/S4"), (path, name)
        code = self.fail.get(name)
        if isinstance(code, int):
            return Resp(reply(name, [[12, 1, [[8, 1, code], [11, 2, "x"]]]]))
        if name == "getProfile":
            return Resp(reply(name, [[12, 0, [[11, 1, ME], [11, 20, "Me"], [11, 12, "TW"]]]]))
        if name == "bulkGetSetting":
            keys = [e[1].decode() for e in args[2][1]]
            values = {k: setting_value() for k in keys}
            if code == "error-key":
                values[keys[0]] = [[12, 2, [[8, 1, 1]]]]                    # a95.g error union
            return Resp(reply(name, [[12, 0, [[13, 1, [11, 12, values]]]]]))
        if name == "getConfigurations":
            return Resp(reply(name, [[12, 0, [[10, 1, self.revision], [13, 2, [11, 11, self.config]]]]]))
        return Resp(reply(name, [[12, 0, [[2, 61, self.e2ee_enable]] if self.e2ee_enable is not None else []]]))


class FakeAndroidLegy(FakeLegy):
    def __init__(self, bad_hash=False, post_login=None, **kw):
        super().__init__(**kw)
        self.bad_hash = bad_hash
        self.seqid = 1                                   # org.apache.thrift.m.c: ++seqid from 0
        self.post_login = post_login or PostLoginAnswers()

    def get(self, url, headers, timeout=None):
        raise AssertionError(f"no REST GET is sent after an Android login: {url}")

    def post(self, url, content=None, headers=None, timeout=None):
        name, args = read_call(content)
        if name == "getEncryptedIdentity":
            raise AssertionError("the Android client must not ask for the Mac DB key")
        path = url.split("legy.line-apps.com", 1)[1]
        ans = self.post_login.answer(path, name, args, dict(headers or {}))
        if ans is not None:
            from src.common.thrift.protocol import TCompactProtocol
            assert TCompactProtocol.Reader(content).read_message_begin()[2] == 1      # seqid 1, /US4 too
            self.calls.append((url, name, args, dict(headers or {})))
            return ans
        if name != "qrCodeLoginV2ForSecure":
            return super().post(url, content, headers, timeout)
        req = args[1]
        self.calls.append((url, name, req, dict(headers or {})))
        assert url.endswith(A.SQR_PATH)
        from src.common.thrift.protocol import TCompactProtocol
        assert TCompactProtocol.Reader(content).read_message_begin()[2] == 1
        assert req[2] == req[3] == A.MODEL.encode() and req[4] is True and req[5] == b"NONCE-1"
        shared = self.phone.shared(base64.b64decode(self.qr_secret))
        key, iv = keychain.channel_key_iv(shared)
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        ct = enc.update(key_chain_plain([{"keyId": 77, "pub": b"\x01" * 32, "priv": b"\x02" * 32}])) + enc.finalize()
        h = keychain.key_chain_hash(key, ct)
        if self.bad_hash:
            h = bytes(16)
        meta = {"encryptedKeyChain": base64.b64encode(ct).decode(), "hashKeyChain": base64.b64encode(h).decode(),
                "keyId": "77", "publicKey": self.phone.public_b64, "e2eeVersion": "1", "errorCode": "SUCCESS"}
        return Resp(reply(name, [[12, 0, [
            [11, 1, "CERT-A"],
            [12, 3, [[11, 1, "ACCESS-A"], [11, 2, "REFRESH-A"], [10, 3, 604800], [11, 5, "LSID"]]],
            [11, 4, ME],
            [13, 10, [11, 11, meta]],
        ]]]))


def login(fake, tmp):
    use_tmp(tmp)
    pins, log = [], []

    def on_qr(url):
        from urllib.parse import parse_qs, urlsplit
        fake.qr_secret = parse_qs(urlsplit(url).query)["secret"][0]

    t = NativeTransport(client=fake, device=A.ANDROID_TABLET)
    res = NativeQRLogin(transport=t, status=log.append, on_qr=on_qr, on_pin=pins.append).login()
    return res, pins, log


def test_headers():
    h = NativeTransport.base_headers(A.ANDROID_TABLET)
    assert h["x-line-application"] == "ANDROIDSECONDARY\t26.19.0\tAndroid OS\t14"
    assert h["user-agent"] == "Line/26.19.0"
    assert h["x-lal"] == "zh-Hant_TW" and h["x-lpv"] == "1" and h["content-type"] == "application/x-thrift"
    assert "accept-language" not in h and "x-hmac" not in h
    assert A.lal("zh_CN") == "zh-Hans_CN" and A.lal("en_US") == "en_US" and A.lal("in_ID") == "id_ID"
    assert A.lal("ja") == "ja"
    # Mac unchanged
    assert NativeTransport.base_headers()["x-line-application"].startswith("DESKTOPMAC\t")


def test_login():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        fake = FakeAndroidLegy()
        res, pins, log = login(fake, tmp)
        names = [c[1] for c in fake.calls]
        assert names[:2] == ["createSession", "createQrCodeForSecure"], names
        assert "qrCodeLoginV2ForSecure" in names and pins == ["123456"]
        assert res.mid == ME and res.access_token == "ACCESS-A" and res.e2ee_key_ids == [77]
        assert res.encrypted_identity is None and res.db_key_error is None
        assert not A.CERT_FILE.exists()                  # the app never presents a certificate again
        import json
        tok = json.loads(A.TOKENS_FILE.read_text())
        assert tok["device_type"] == "ANDROIDSECONDARY" and tok["app"].startswith("ANDROIDSECONDARY\t")
        assert "77" in json.loads(A.E2EE_KEYS_FILE.read_text())[ME]
        assert not A.DB_KEYS_FILE.exists()
        assert not any(p.name.startswith("native_") for p in tmp.iterdir())
        # post-login sync (gg5.m): getProfile(2) → bulkGetSetting (/US4) → getConfigurations → getSettings(2)
        i = names.index("qrCodeLoginV2ForSecure")
        assert names[i + 1:] == ["getProfile", "bulkGetSetting", "getConfigurations", "getSettings"] + LATER_TASKS, names
        assert res.post_login["result"] == "Success" and any("post-login sync: Success" in x for x in log)
        conf = json.loads((tmp / "android_configurations.json").read_text())[ME]
        assert conf["configMap"]["function.e2ee"] == "Y" and conf["e2eeEnable"] is True

        # verifyCertificate is always sent with "" (eg5.q0.w7), even with a certificate on disk
        fake2 = FakeAndroidLegy(with_cert_ok=True)
        A.CERT_FILE.write_text("CERT-OLD")
        _, pins2, _ = login(fake2, tmp)
        verify = next(c for c in fake2.calls if c[1] == "verifyCertificate")
        assert verify[2][2] == b"" and pins2 == ["123456"]
        # a configuration is stored for this account now (o2.a false): hg5.b skips getConfigurations
        n2 = [c[1] for c in fake2.calls]
        assert n2[n2.index("qrCodeLoginV2ForSecure") + 1:] == ["getProfile", "bulkGetSetting", "getSettings"] + LATER_TASKS_AGAIN

        # any verifyCertificate error other than code 2 ends the login (gg5.f.h)
        fake3 = FakeAndroidLegy(verify_code=5, poll_timeouts=0)
        try:
            login(fake3, tmp)
        except NativeError as e:
            assert e.code == 5
        else:
            raise AssertionError("login went on")
        assert [c[1] for c in fake3.calls][-1] == "verifyCertificate"


def test_transport_503_and_x_lc():
    """503 + retry-after: the path is refused locally for that long, nothing is retried; x-lc on a
    200 is taken as the status (bb0.h$b / bb0.d). No httpx Accept on the wire."""
    sent = []

    class Fake:
        def __init__(self):
            self.answers = []

        def post(self, url, content=None, headers=None, timeout=None):
            sent.append(url)
            return self.answers.pop(0)

    f = Fake()
    t = NativeTransport(client=f, device=A.ANDROID_TABLET)
    f.answers = [Resp(b"", status=503, headers={"Retry-After": "30"})]
    for _ in range(2):
        try:
            t.call("/S4", "getProfile", [])
        except NativeError as e:
            assert e.status == 503
        else:
            raise AssertionError("no error")
    assert len(sent) == 1                                  # second call refused without sending
    f.answers = [Resp(reply("getProfile", [[12, 0, []]]))]
    t.call("/RE4", "getContactsV3", [])                    # other paths are not blocked
    f.answers = [Resp(reply("getProfile", [[12, 0, []]]), headers={"x-lc": "410"})]
    try:
        t.call("/RE4", "getContactsV3", [])
    except NativeError as e:
        assert e.status == 410
    else:
        raise AssertionError("x-lc ignored")

    real = NativeTransport(device=A.ANDROID_TABLET)
    req = real.client.build_request("POST", real.host + "/S4", content=b"")
    real.close()
    assert "accept" not in {k.lower() for k in req.headers} and req.headers["user-agent"] == "Line/26.19.0"
    assert A.ANDROID_TABLET.profile_path is None and A.ANDROID_TABLET.auth_paths == ("/RS4",)


def test_hash_key_chain_mismatch():
    with tempfile.TemporaryDirectory() as d:
        res, _, _ = login(FakeAndroidLegy(bad_hash=True), Path(d))
        assert res.e2ee_key_ids == [] and "hashKeyChain" in (res.e2ee_error or "")


def test_key_chain_strict():
    """eg5.z0: no hashKeyChain → not decrypted; AES/CBC/PKCS7Padding → bad padding rejected.
    LINE for Mac (strict=False) keeps decrypting without a hash and ignores the padding."""
    from test_native_offline import key_chain_plain as plain_chain
    phone, me = keychain.CurveKey(), keychain.CurveKey()
    key, iv = keychain.channel_key_iv(phone.shared(me.public_bytes))

    def meta_for(plain, with_hash=True):
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        ct = enc.update(plain) + enc.finalize()
        m = {"encryptedKeyChain": base64.b64encode(ct).decode(), "publicKey": phone.public_b64}
        if with_hash:
            m["hashKeyChain"] = base64.b64encode(keychain.key_chain_hash(key, ct)).decode()
        return m

    good = plain_chain([{"keyId": 5, "pub": b"\x01" * 32, "priv": b"\x02" * 32}])
    assert list(keychain.unwrap_key_chain(me, meta_for(good), strict=True)) == [5]
    no_hash = meta_for(good, with_hash=False)
    assert list(keychain.unwrap_key_chain(me, no_hash)) == [5]                 # Mac: unchanged
    try:
        keychain.unwrap_key_chain(me, no_hash, strict=True)
    except keychain.KeyChainError as e:
        assert "hashKeyChain" in str(e)
    else:
        raise AssertionError("decrypted without hashKeyChain")
    bad_pad = good[:-1] + b"\x05"                                              # last byte not PKCS7
    assert list(keychain.unwrap_key_chain(me, meta_for(bad_pad))) == [5]       # Mac ignores the tail
    try:
        keychain.unwrap_key_chain(me, meta_for(bad_pad), strict=True)
    except keychain.KeyChainError as e:
        assert "PKCS7" in str(e)
    else:
        raise AssertionError("bad padding accepted")
    assert A.ANDROID_TABLET.keychain_strict is True
    from src.native.device import MAC
    assert MAC.keychain_strict is False


def test_next_access_ignored_and_refresh_required():
    """No dex reads X-Line-Next-Access (Android keeps its token); LINE for Mac still rotates.
    x-line-access-refresh-required reaches on_refresh_required with the token the request used."""
    from src.native.device import MAC

    class Fake:
        def post(self, url, content=None, headers=None, timeout=None):
            return Resp(reply("getProfile", [[12, 0, []]]),
                        headers={"X-Line-Next-Access": "NEW", "x-line-access-refresh-required": ""})

    seen, rotated = [], []
    t = NativeTransport(client=Fake(), device=A.ANDROID_TABLET)
    t.on_next_access, t.on_refresh_required = rotated.append, seen.append
    t.call("/S4", "getProfile", [], headers={"x-line-access": "OLD"})
    assert rotated == [] and t.access_token is None and seen == ["OLD"]
    m = NativeTransport(client=Fake(), device=MAC)
    m.on_next_access, m.on_refresh_required = rotated.append, seen.append
    m.call("/S4", "getProfile", [], headers={"x-line-access": "OLD"})
    assert rotated == ["NEW"] and seen == ["OLD"]                              # Mac: no refresh-required
    assert A.ANDROID_TABLET.honor_next_access is False and MAC.honor_next_access is True


class FakeTalk:
    """legy answering the Android client's TalkService / RelationService calls."""

    def __init__(self):
        self.calls = []

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        name, args = read_call(content)
        path = url.split("legy.line-apps.com", 1)[1]
        self.calls.append((path, name, args))
        assert headers["x-line-access"] == "TOKEN"
        if name == "getUserFriendIds":
            assert path == "/RE4"
            page = args[1].get(1)
            if page is None:
                assert args[1] == {}                                       # first page: empty request
                return Resp(reply(name, [[12, 0, [[14, 1, [11, FRIENDS[:3]]], [11, 2, "P2"]]]]))
            assert page == b"P2" and 2 not in args[1]                       # blockStatus never set
            return Resp(reply(name, [[12, 0, [[14, 1, [11, FRIENDS[3:]]]]]]))
        if name == "getContactsV3":
            assert path == "/RE4"
            req = args[1]
            mids = [e[1].decode() for e in req[1]]
            assert req[2] == 8 and req[3] is False and len(mids) <= 100            # USER_ACTION, strict false
            out = []
            for i, m in enumerate(mids):
                friend = [[12, 1, [[10, 1, 1], [11, 3, "Nick"]]]] if i == 0 else [[12, 3, []]]
                out.append([[11, 1, m], [8, 2, 2 if i == 1 else 1],
                            [12, 3, [[11, 2, f"Name{i}"], [12, 4, [[11, 1, f"status{i}"]]], [11, 3, f"/p/{i}"]]],
                            [12, 4, friend], [12, 5, [[12, 3, []]]]])
            return Resp(reply(name, [[12, 0, [[15, 1, [12, out]]]]]))
        assert path == "/S4", (path, name)
        if name == "getProfile":
            assert args == {1: 1}                                             # syncReason UNKNOWN
            return Resp(reply(name, [[12, 0, [[11, 1, ME], [11, 20, "Me"]]]]))
        if name == "getChats":
            assert args[1][2] is True and args[1][3] is True and args[2] == 8, args
            assert len(args[1][1]) <= 100
            return Resp(reply(name, [[12, 0, [[15, 1, [12, [[[11, 2, m.decode()]] for m in args[1][1]]]]]]]))
        if name == "getAllChatMids":
            assert args[2] == 4                                               # FULL_SYNC
            member, invited = args[1][1], args[1][2]
            return Resp(reply(name, [[12, 0, [[14, 1, [11, ["c1"] if member else []]],
                                               [14, 2, [11, ["c2"] if invited else []]]]]]))
        if name == "getMessageReadRange":
            assert args[3] == 1 and 1 <= len(args[2]) <= 10, args            # UNSURE, ≤ 10 chat ids
            return Resp(reply(name, [[15, 0, [12, [[[11, 1, c.decode()]] for c in args[2]]]]]))
        if name == "getPreviousMessagesV2WithRequest":
            assert args[3] == 8
            req = args[2]
            assert req[3] == 100 and 4 not in req and 5 not in req and 6 not in req     # ke8.b1 / kb$a
            self.anchor = req[2]
            top = 900 if req[2][2] == A_LONG_MAX else req[2][2]
            msgs = [[[11, 1, FRIENDS[0]], [11, 2, ME], [11, 4, str(i)], [10, 5, 1700000000000 + i],
                     [10, 6, 1700000000000 + i], [11, 10, f"m{i}"]] for i in (top, top - 1)]
            return Resp(reply(name, [[15, 0, [12, msgs]]]))
        if name == "sendChatChecked":
            assert args[2] == FRIENDS[0].encode() and args[4] == 0, args    # {1 seq, 2 chat, 3 id, 4 0}
            return Resp(reply(name, []))
        raise AssertionError((path, name))


A_LONG_MAX = 2 ** 63 - 1


def client(fake):
    return AndroidClient("TOKEN", ME, transport=NativeTransport(client=fake, device=A.ANDROID_TABLET), e2ee=False)


def test_sync_reasons_and_batches():
    """getMessageReadRange 1 (≤ 10 ids per call), getContactsV3 8 (≤ 100), getChats 8 with members
    and invitees, one chat per call (syncGroup, zm3.d.i), getProfile 1 only when called directly.
    No call uses a class-wide value; a client without the mid is refused (no getProfile for it)."""
    fake = FakeTalk()
    try:
        AndroidClient("TOKEN", None, transport=NativeTransport(client=fake, device=A.ANDROID_TABLET), e2ee=False)
    except ValueError:
        pass
    else:
        raise AssertionError("client without mid")
    assert fake.calls == []
    c = client(fake)
    chats = [f"c{i:032x}" for i in range(23)]
    got = c.get_message_read_range(chats)
    rr = [x for x in fake.calls if x[1] == "getMessageReadRange"]
    assert [len(x[2][2]) for x in rr] == [10, 10, 3] and len(got) == 23
    users = [f"u{i:032x}" for i in range(250)]
    c.get_contacts(users)
    assert [len(x[2][1][1]) for x in fake.calls if x[1] == "getContactsV3"] == [100, 100, 50]
    groups = c.get_chats(chats[:3] * 2)
    gc = [x for x in fake.calls if x[1] == "getChats"]
    assert [len(x[2][1][1]) for x in gc] == [1, 1, 1] and len(groups) == 3
    c.get_profile()
    assert fake.calls[-1][1] == "getProfile" and AndroidClient.sync_reason is None
    for call in (c.get_e2ee_public_keys, c.get_server_time):              # no APK caller
        n = len(fake.calls)
        try:
            call()
        except NotImplementedError:
            pass
        else:
            raise AssertionError("sent")
        assert len(fake.calls) == n


def test_relation_service():
    fake = FakeTalk()
    c = client(fake)
    assert c.device is A.ANDROID_TABLET and c.talk_path == "/S4"
    contacts = c.get_contacts(FRIENDS[:3])
    a, b, x = (contacts[m] for m in FRIENDS[:3])
    assert a == {"mid": FRIENDS[0], "displayName": "Name0", "displayNameOverridden": "Nick",
                 "statusMessage": "status0", "picturePath": "/p/0", "userType": 1, "capableBuddy": False,
                 "isFriend": True, "isBlocked": False, "contactStatus": "FRIEND"}, a
    assert b["capableBuddy"] is True and b["isFriend"] is False and "displayNameOverridden" not in b
    assert x["displayName"] == "Name2"
    assert contact_from_v3({1: b"u1"}) == {"mid": "u1", "capableBuddy": False, "isFriend": False,
                                           "isBlocked": False, "contactStatus": "UNSPECIFIED"}
    assert "getContactsV2" not in [c_[1] for c_ in fake.calls]


def test_full_sync_lists_off():
    """getUserFriendIds / getAllChatMids / getMessageBoxes are FULL_SYNC-only in the app: refused
    (nothing sent) unless the full-sync variant is asked for, which follows the app exactly."""
    fake = FakeTalk()
    c = client(fake)
    for call in (c.get_all_contact_ids, c.get_user_friend_ids, c.get_all_chat_mids, c.get_message_boxes):
        try:
            call()
        except NotImplementedError as e:
            assert "FULL_SYNC" in str(e)
        else:
            raise AssertionError("full-sync list call made")
    assert fake.calls == []
    assert c.get_user_friend_ids(full_sync=True) == FRIENDS
    res = c.get_all_chat_mids(full_sync=True)
    calls = [x for x in fake.calls if x[1] == "getAllChatMids"]
    assert [x[2][1] for x in calls] == [{1: True, 2: False}, {1: False, 2: True}]     # xm3.d$f: two calls
    assert res == {"memberChatMids": ["c1"], "invitedChatMids": ["c2"]}


def test_history_local():
    """The app reads chats from its local database; getPreviousMessagesV2WithRequest only runs in its
    full sync / repair / backup restore (ke8.b1). The chat list and history come from
    android_local.db: no request is made."""
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        fake = FakeTalk()
        c = client(fake)
        b = AndroidBackend(c)
        assert b.message_boxes() == [] and b.recent_messages(FRIENDS[4]) == []
        assert b.previous_messages(FRIENDS[4], {"id": "500", "createdTime": 1}) == []
        for i in range(3):
            c.local_db.add_message(FRIENDS[4], {"id": str(500 + i), "from": FRIENDS[4], "to": ME, "toType": 0,
                                                "createdTime": 1700000000000 + i, "contentType": 0,
                                                "text": f"m{i}"}, count_unread=True)
        box = b.message_boxes()[0]
        assert box["id"] == FRIENDS[4] and box["unreadCount"] == "3" and box["lastSeenMessageId"] == "0"
        assert [m["id"] for m in box["lastMessages"]] == ["502", "501", "500"]
        assert [m["id"] for m in b.previous_messages(FRIENDS[4], {"id": "502", "createdTime": 1700000000002},
                                                     count=1)] == ["501"]
        assert fake.calls == []


def test_account_on_android():
    """Account rules on top: chat list / unread / history from the local database (no request),
    friend and group lists switched off with a reason; reading a chat with unread messages sends
    sendChatChecked once and clears the local count (am3.l0)."""
    from src.account.account import Account
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        fake = FakeTalk()
        c = client(fake)
        a = Account(AndroidBackend(c))
        a.pacer.enabled = False
        assert a.get_messages(FRIENDS[0])["messages"] == [] and a.search_messages(FRIENDS[0], "m")["matches"] == []
        assert a.list_recent_chats()["chats"] == [] and a.list_unread()["chats"] == []
        assert fake.calls == []
        for call in (a.search_groups, a.search_contacts):
            n = len(fake.calls)
            try:
                call()
            except NotImplementedError:
                pass
            else:
                raise AssertionError(f"{call.__name__} on Android")
            assert [x[1] for x in fake.calls[n:]] in ([], ["getContactsV3"]), fake.calls[n:]
        c.local_db.add_message(FRIENDS[0], {"id": "900", "from": FRIENDS[0], "to": ME, "toType": 0,
                                            "createdTime": 1700000000000, "contentType": 0, "text": "hello"},
                               count_unread=True)
        chats = a.list_recent_chats(refresh=True)["chats"]
        assert chats[0]["chat_id"] == FRIENDS[0] and chats[0]["unread"] == 1
        assert chats[0]["last_message"]["text"] == "hello"
        un = a.list_unread(refresh=True)
        assert un["unread_messages"] == 1 and un["chats"][0]["latest_messages"][0]["text"] == "hello"
        n = len(fake.calls)
        got = a.get_messages(FRIENDS[0], refresh=True)
        assert [m["text"] for m in got["messages"]] == ["hello"] and got["read_receipt_sent"]
        assert [x[1] for x in fake.calls[n:]] == ["sendChatChecked"]
        assert c.local_db.chat(FRIENDS[0])["read_message_count"] == 1
        assert a.list_recent_chats(refresh=True)["chats"][0]["unread"] == 0
        n = len(fake.calls)
        a.get_messages(FRIENDS[0], refresh=True)
        assert fake.calls[n:] == []                                   # nothing new to mark read


# ── compact protocol ──

TO = "u0123456789abcdef0123456789abcdef"
TO_BYTES = bytes.fromhex("0123456789abcdef0123456789abcdef")


def zz(n: int, bits: int = 64) -> bytes:
    """Independent zigzag varint (for building replies in the tests)."""
    v = ((n << 1) ^ (n >> (bits - 1))) & ((1 << bits) - 1)
    out = bytearray()
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def test_compact_bytes():
    """Byte vectors derived from LegacyTalkServiceClientImpl.L2()/K2() and vs8.c by hand."""
    from src.android import compact as CP
    # seq 1234 → zigzag 2468 → a4 13; "hi": UTF-8 (2) <= UTF-16BE (4) → EF BB BF 68 69; EMTVER none → 1 → 02
    assert CP.text_v2_body(1234, TO, "hi", {}) == bytes.fromhex("0200a413") + TO_BYTES + bytes.fromhex(
        "05efbbbf6869" "02")
    # 你好: UTF-8 6 bytes > UTF-16BE 4 bytes → FE FF 4F 60 59 7D; group 'c' → 02; seq 1 → 02; EMTVER 4 → 08
    assert CP.text_v2_body(1, "c" + TO[1:], "你好", {"EMTVER": "4"}) == bytes.fromhex("020202") + TO_BYTES + \
        bytes.fromhex("06feff4f60597d" "08")
    # equal length (e.g. "é": UTF-8 2, UTF-16BE 2) → UTF-8; seq 64 → zigzag 128 → 80 01; room 'r' → 01
    assert CP.text_v2_body(64, "r" + TO[1:], "é", {"EMTVER": "x"}) == bytes.fromhex("02018001") + TO_BYTES + \
        bytes.fromhex("05efbbbfc3a9" "02")
    assert CP.emoticon_version({"EMTVER": "+3"}) == 3 and CP.emoticon_version({"EMTVER": "5"}) == 1
    assert [CP.to_type(x) for x in ("u1", "c1", "r1", "m1", "p1", "s1", "t1", "v1", "C1", "")] == \
        [0, 2, 1, 4, 5, 3, 7, 6, 0, 0]
    # ECA5: 05 type, toType, seq, mid, e2eeVersion, z(salt) z(ct) z(nonce), G(sender) G(receiver)
    chunks = [b"\x11" * 16, b"\x22" * 20, b"\x33" * 12, (7).to_bytes(4, "big"), (-2).to_bytes(4, "big", signed=True)]
    body = CP.e2ee_body(CP.E2EE_TEXT_V1, 300, TO, {"e2eeVersion": "2"}, chunks)
    assert body == bytes.fromhex("0500d804") + TO_BYTES + b"\x02" + b"\x10" + chunks[0] + b"\x14" + chunks[1] + \
        b"\x0c" + chunks[2] + bytes.fromhex("0e" "03")             # zigzag(7)=14, zigzag(-2)=3
    loc = CP.e2ee_body(CP.E2EE_LOCATION_V1, 1, "c" + TO[1:], {"e2eeVersion": "1"}, chunks)
    assert loc[:3] == bytes.fromhex("060202") and loc[19] == 1
    # reply (f3 case 8)
    assert CP.parse_reply(b"\x01" + zz(0, 32) + zz(5000) + zz(1700000000001)) == \
        {"ok": True, "id": "5000", "createdTime": 1700000000001}
    assert CP.parse_reply(bytes.fromhex("01" "00" "904e" "82a0abfef962")) == \
        {"ok": True, "id": "5000", "createdTime": 1700000000001}
    assert CP.parse_reply(b"\x00" + zz(82, 32)) == {"ok": False, "code": 82}
    assert CP.parse_reply(bytes.fromhex("00a401")) == {"ok": False, "code": 82}


def test_compact_routing():
    """yk8.a.c(): plain text → TEXT_V2; reply / appExtension / MENTION / STICON_OWNERSHIP /
    RICHMENU_CHECK / NOTIFICATION_DISABLED / PREMIUM_MUTE_MESSAGE → not compact; plain location →
    not compact; E2EE text / location → ECA5 types; E2EE media → not compact; sticker → STICKER_V2."""
    from src.android import compact as CP
    m = {"to": TO, "contentType": 0, "contentMetadata": {}, "text": "x"}
    assert CP.classify(m) == CP.TEXT_V2
    assert CP.classify({**m, "contentMetadata": {"EMTVER": "2"}}) == CP.TEXT_V2
    mention = '{"MENTIONEES":[{"S":"0","E":"3","M":"%s"}]}' % TO
    for meta in ({"MENTION": mention}, {"STICON_OWNERSHIP": "[]"}, {"STICON_OWNERSHIP": ""},
                 {"RICHMENU_CHECK": "1"}, {"RICHMENU_CHECK": "TRUE"}, {"NOTIFICATION_DISABLED": "true"},
                 {"PREMIUM_MUTE_MESSAGE": "1"}):
        assert CP.classify({**m, "contentMetadata": meta}) == CP.NOT_COMPACT, meta
    assert CP.classify({**m, "contentMetadata": {"NOTIFICATION_DISABLED": "1"}}) == CP.TEXT_V2   # parseBoolean
    assert CP.classify({**m, "messageRelationType": 3}) == CP.NOT_COMPACT
    assert CP.classify({**m, "appExtensionType": 1}) == CP.NOT_COMPACT
    assert CP.classify({**m, "location": {"title": "x"}}) == CP.NOT_COMPACT
    assert CP.classify({**m, "contentType": 15, "location": {"title": "x"}}) == CP.NOT_COMPACT
    assert CP.classify({**m, "contentType": 7}) == CP.STICKER_V2
    e = {**m, "contentMetadata": {"e2eeVersion": "2"}}
    assert CP.classify(e) == CP.E2EE_TEXT_V1 and CP.classify({**e, "contentType": 15}) == CP.E2EE_LOCATION_V1
    assert CP.classify({**e, "contentType": 1}) == CP.NOT_COMPACT
    assert CP.classify({**e, "contentMetadata": {"e2eeVersion": "2", "MENTION": mention}}) == CP.NOT_COMPACT
    try:
        CP.classify({**m, "contentMetadata": {"MENTION": "not json"}})
    except CP.CompactError:
        pass
    else:
        raise AssertionError("unknown MENTION shape routed")


class FakeSend:
    """legy for the Android send / read-receipt / token paths (TCompact and compact protocol)."""

    def __init__(self, send_errors=(), compact_errors=()):
        self.calls, self.send_errors, self.compact_errors = [], list(send_errors), list(compact_errors)
        self.refresh_answers = []            # Resp or Exception, used in order, then success
        self.report_answers = []

    def close(self):
        pass

    def post(self, url, content=None, headers=None, timeout=None):
        path = url.split("legy.line-apps.com", 1)[1]
        if path in ("/CA5", "/ECA5"):
            self.calls.append((path, "compact", content, dict(headers or {})))
            if self.compact_errors:
                return Resp(b"\x00" + zz(self.compact_errors.pop(0), 32))
            return Resp(b"\x01" + zz(0, 32) + zz(6000 + len(self.calls)) + zz(1700000000002))
        name, args = read_call(content)
        self.calls.append((path, name, args, dict(headers or {})))
        if name in ("refresh", "reportRefreshedAccessToken"):
            assert path == A.TOKEN_REFRESH_PATH
            queue = self.refresh_answers if name == "refresh" else self.report_answers
            if queue:
                a = queue.pop(0)
                if isinstance(a, Exception):
                    raise a
                return a
            if name == "refresh":
                assert args[1] == {1: b"REFRESH"}
                return Resp(reply(name, [[12, 0, [[11, 1, "TOKEN2"], [10, 2, 3600], [10, 4, 1]]]]))
            return Resp(reply(name, [[12, 0, []]]))
        assert path == "/S4", path
        if name == "sendMessage" and self.send_errors:
            return Resp(reply(name, [[12, 1, [[8, 1, self.send_errors.pop(0)], [11, 2, "x"]]]]))
        if name == "sendMessage":
            return Resp(reply(name, [[12, 0, [[11, 4, "5000"], [10, 5, 1700000000001]]]]))
        if name in ("sendChatChecked", "unsendMessage", "getMessageReadRange"):
            return Resp(reply(name, [[15, 0, [12, []]]] if name == "getMessageReadRange" else []))
        raise AssertionError((path, name))


def android(fake, tmp, **kw):
    use_tmp(tmp)
    from src.android import client as AC
    AC._REQ_SEQ.clear()                          # a new process
    return AndroidClient("TOKEN", ME, transport=NativeTransport(client=fake, device=A.ANDROID_TABLET),
                         e2ee=False, **kw)


def test_send_routing_and_seq():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        # plain text → /CA5, header x-lai = seq, no query, body = L2()
        sent = c.send_message(TO, "hi")
        path, _, body, headers = fake.calls[-1]
        assert path == "/CA5" and headers["x-lai"] == "1" and headers["x-line-access"] == "TOKEN"
        assert body == bytes.fromhex("020002") + TO_BYTES + bytes.fromhex("05efbbbf686902")
        assert sent["id"] == "6001" and sent["createdTime"] == 1700000000002
        # mention / reply / plain location / sticker / image → sendMessage on /S4, same seq counter
        text, meta = c.compose_mentions(["hey ", {"mid": TO, "name": "A"}])
        c.send_message(TO, text, metadata=meta)
        c.send_message(TO, "re", reply_to="77")
        c.send_message(TO, None, content_type=15)
        c.send_message(TO, None, content_type=7, metadata={"STKID": "1"})
        c.send_message(TO, None, content_type=1, metadata={"OID": "x", "EMPTY": ""})
        s4 = [x for x in fake.calls if x[1] == "sendMessage"]
        assert [x[2][1] for x in s4] == [2, 3, 4, 5, 6]                    # chat_history id from 1
        m = s4[1][2][2]
        assert 3 not in m and 4 not in m                                   # no toType, no id
        assert m[5] == 0 and m[6] == 0 and m[14] is False and m[19] == 0 and m[27] == []
        assert m[10] == b"re" and m[21] == b"77" and m[22] == 3 and m[24] == 1
        assert m[18] == {b"NOTIFICATION_DISABLED": b"null"}                # jk8.m1.a() via j1.t
        mm = s4[0][2][2][18]                                               # mention: MENTION first (eh8.b.L)
        assert list(mm) == [b"MENTION", b"NOTIFICATION_DISABLED"] and mm[b"NOTIFICATION_DISABLED"] == b"null"
        assert s4[2][2][2][18] == {}                                       # location (j1.k): no metadata
        assert s4[4][2][2][14] is True and s4[4][2][2][18] == {b"OID": b"x"}       # IMAGE: hasContent
        # unsend / sendChatChecked: wk8.n0 reqSeq, first value in a fresh install 1001
        c.send_chat_checked(TO, "5000")
        assert fake.calls[-1][2] == {1: 1001, 2: TO.encode(), 3: b"5000", 4: 0}
        c.unsend_message("5000")
        assert fake.calls[-1][2][1] == 1002
        # restart (new process): send counter continues, reqSeq = stored + 1000
        c2 = android(fake, Path(d))
        c2.send_message(TO, "again")
        assert fake.calls[-1][3]["x-lai"] == "7"
        c2.send_chat_checked(TO, "5000")
        assert fake.calls[-1][2][1] == 2001                                # 1001 was stored at first use
        import json
        data = json.loads((Path(d) / "android_counters.json").read_text())
        assert data[f"{ME}:chatHistoryId"] == 7 and data[f"{ME}:reqSeq"] == 2001


def test_req_seq_rules():
    """wk8.n0: +1 in process, stored at multiples of 1000, back to 1 past 2147482647; an old shared
    counter value is continued by the send counter."""
    import json
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        use_tmp(Path(d))
        f = Path(d) / "android_counters.json"
        f.write_text(json.dumps({f"{ME}:reqSeq": 41}))                     # earlier shared counter
        c = android(fake, Path(d))
        assert c._next_seq() == 42                                         # no reuse of old seqs
        assert c._req_seq() == 1041                                        # n0: 41 + 1000
        data = json.loads(f.read_text())
        assert data[f"{ME}:reqSeq"] == 1041 and data[f"{ME}:chatHistoryId"] == 42
        for _ in range(958):
            c._req_seq()
        assert json.loads(f.read_text())[f"{ME}:reqSeq"] == 1041            # 1999: not stored yet
        assert c._req_seq() == 2000 and json.loads(f.read_text())[f"{ME}:reqSeq"] == 2000
        f.write_text(json.dumps({f"{ME}:reqSeq": 2147481700, f"{ME}:chatHistoryId": 1}))
        c3 = android(fake, Path(d))
        assert c3._req_seq() == 1 and json.loads(f.read_text())[f"{ME}:reqSeq"] == 1
        assert c3._req_seq() == 2
        assert c3._next_seq() == 2                                         # n0 flag: no migration


class StubE2EE:
    """Stands in for NativeE2EE: encrypts to fixed chunks, records the policy actions."""

    def __init__(self):
        self.actions, self.plain = [], set()

    def encrypt_message(self, msg):
        if msg["to"] in self.plain:
            return msg
        out = {k: v for k, v in msg.items() if k not in ("text", "location")}
        out["contentMetadata"] = {**msg["contentMetadata"], "e2eeVersion": "2"}
        out["chunks"] = [b"\x11" * 16, b"\x22" * 4, b"\x33" * 12, (7).to_bytes(4, "big"), (9).to_bytes(4, "big")]
        return out

    def drop_own_key(self):
        self.actions.append(("drop_own_key",))

    def mark_plain(self, to):
        self.actions.append(("plain", to))
        self.plain.add(to)

    def negotiate(self, to, force=False):
        self.actions.append(("negotiate", to))

    def register_group_key(self, to, attempts=1):
        self.actions.append(("regroup", to))

    def decrypt_messages(self, m):
        return m


def e2ee_on(c):
    """lh8.c.b() true: getSettings e2eeEnable and function.e2ee "Y" stored for the account."""
    c.state.set_e2ee_enable(True)
    c.state.apply_configurations(1, {"function.e2ee": "Y"})


def test_e2ee_compact_and_policy():
    """Encrypted text → /ECA5 (K2()); failures follow lh8.k.c(): 82 renegotiate, 87 plaintext
    (the resend is then /CA5), same seq every time, at most 3 attempts; 83 / 97 fail at once."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend(compact_errors=[82, 87])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        e2ee_on(c)
        sent = c.send_message(TO, "secret")
        paths = [x[0] for x in fake.calls]
        assert paths == ["/ECA5", "/ECA5", "/CA5"], paths
        assert {x[3]["x-lai"] for x in fake.calls} == {"1"}                # same seq on resend
        assert fake.calls[0][2] == bytes.fromhex("050002") + TO_BYTES + b"\x02" + b"\x10" + b"\x11" * 16 + \
            b"\x04" + b"\x22" * 4 + b"\x0c" + b"\x33" * 12 + bytes.fromhex("0e12")
        # 87 E2EE_SENDER_DISABLED: generalkv E2EE_ENABLE false (lh8.k), resend in plain text
        assert c.e2ee.actions == [("negotiate", TO)] and sent["id"] == "6003"
        assert "e2eeVersion" not in (sent.get("contentMetadata") or {})     # went out plain in the end
        assert c.state.e2ee_enable is False and not c.e2ee_send_enabled()
        # three failures → stop after the third attempt
        fake2 = FakeSend(compact_errors=[82, 84, 86, 82])
        c2 = android(fake2, Path(d))
        c2.e2ee = StubE2EE()
        e2ee_on(c2)
        try:
            c2.send_message(TO, "x")
        except NativeError as e:
            assert e.code == 86
        else:
            raise AssertionError("no error")
        assert len(fake2.calls) == 3
        for code in (83, 97):
            fake3 = FakeSend(compact_errors=[code])
            c3 = android(fake3, Path(d))
            c3.e2ee = StubE2EE()
            e2ee_on(c3)
            try:
                c3.send_message(TO, "x")
            except NativeError as e:
                assert e.code == code
            else:
                raise AssertionError("no error")
            assert len(fake3.calls) == 1


def test_events_off():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        for call in (lambda: c.listen(lambda op: None), lambda: c.iter_messages(), c.get_last_op_revision,
                     lambda: c.sync_once(0)):
            try:
                r = call()
                if hasattr(r, "__next__"):
                    next(r)
            except NotImplementedError as e:
                assert "/PUSH/1/subs" in str(e) or "push" in str(e).lower()
            else:
                raise AssertionError("events not switched off")
        assert fake.calls == []


def test_e2ee_policy():
    from src.android.client import ANDROID_E2EE_POLICY as P
    assert P.max_attempts == 3 and 87 in P.plain and 97 not in P.plain | P.renegotiate | P.regroup
    assert 83 not in P.plain | P.renegotiate | P.regroup and {82, 84, 86, 88, 90} == P.renegotiate


# ── token refresh ──

V3 = {"accessToken": "TOKEN", "refreshToken": "REFRESH", "durationUntilRefreshInSec": 10}


def refresh_client(fake, d, saved=None, **kw):
    import time as _t
    c = android(fake, Path(d), refresh_token="REFRESH", token_v3=dict(kw.pop("v3", V3)),
                on_token_refresh=(saved.append if saved is not None else None),
                token_saved_at=kw.pop("saved_at", _t.time() - 3600), **kw)
    c.sleeps = []
    c._sleep = c.sleeps.append
    return c


def test_shared_login_between_processes():
    """Ours: every MCP server uses the same android_tokens.json. One refresh serves all of them, and
    an old token never deletes the shared login."""
    import threading
    from src.android.backend import AndroidPlatform
    from src.android.client import RefreshBusy
    from src.common import token_store as TS
    from src.native.transport import NativeError
    wiped, real_wipe = [], AndroidPlatform.wipe_local
    AndroidPlatform.wipe_local = staticmethod(wiped.append)
    try:
        with tempfile.TemporaryDirectory() as d:
            use_tmp(Path(d))
            F = A.ANDROID_TABLET.tokens_file
            TS.save({"auth_token": "TOKEN", "refresh_token": "REFRESH", "mid": ME, "token_v3": V3, "login_at": 1}, F)

            def client():
                fake = FakeSend()
                c = refresh_client(fake, d)
                c.on_token_refresh = lambda v3: TS.save_token_v3(v3, path=F)
                assert c._shared
                return c, fake
            (a, fa), (b, fb), (e, fe) = client(), client(), client()
            a.get_message_read_range([FRIENDS[0]])
            assert TS.load(F)["auth_token"] == "TOKEN2"
            assert b.saved_state() == "refreshed"
            b.renew_token()                                        # already done: nothing sent
            assert not fb.calls and b.access_token == "TOKEN2" and b.token_v3["accessToken"] == "TOKEN2"
            e.get_message_read_range([FRIENDS[0]])                 # takes it before its own call
            assert [(x[1], x[3]["x-line-access"]) for x in fe.calls] == [("getMessageReadRange", "TOKEN2")]

            # another process is refreshing right now: the scheduled round is left to it
            with a._refresh_lock(0):
                def held():
                    try:
                        b.renew_token(wait_s=0)
                    except RefreshBusy:
                        out.append("busy")
                out = []
                t = threading.Thread(target=held); t.start(); t.join()
                assert out == ["busy"] and not fb.calls

            # logged in again by another process: not taken over, not refreshed, not wiped
            TS.save({**TS.load(F), "auth_token": "NEWLOGIN", "login_at": 2}, F)
            n = len(fa.calls)
            assert not a.adopt_saved_token() and a.saved_state() == "other"
            try:
                a.renew_token()
                raise AssertionError("refreshed an old login")
            except NativeError as err:
                assert "another process" in str(err)
            a._maybe_force_logout(NativeError("x", code=8, declared=True))
            assert not wiped and len(fa.calls) == n and TS.load(F)["auth_token"] == "NEWLOGIN"
            F.unlink()                                             # logged out elsewhere
            assert a.saved_state() == "other"
            # the current token refused: wiped as before
            TS.save({"auth_token": "TOKEN", "mid": ME, "token_v3": V3}, F)
            c, _ = client()
            c._maybe_force_logout(NativeError("x", code=8, declared=True))
            assert wiped == [ME]
    finally:
        AndroidPlatform.wipe_local = real_wipe


def test_refresh_round_order():
    """qa0.p.m(): report(current, retried) → refresh(old x-line-access) → save → report(new) once."""
    import time as _t
    with tempfile.TemporaryDirectory() as d:
        saved = []
        fake = FakeSend()
        c = refresh_client(fake, d, saved)
        c.get_message_read_range([FRIENDS[0]])
        names = [(x[1], x[2].get(1) if isinstance(x[2], dict) else None, x[3]["x-line-access"]) for x in fake.calls]
        assert names == [("getMessageReadRange", None, "TOKEN"),
                         ("reportRefreshedAccessToken", {1: b"TOKEN"}, "TOKEN"),
                         ("refresh", {1: b"REFRESH"}, "TOKEN"),
                         ("reportRefreshedAccessToken", {1: b"TOKEN2"}, "TOKEN2")], names
        assert c.access_token == "TOKEN2" and saved[-1]["tokenRefreshTimeEpochSec"] > _t.time() + 3000
        assert saved[-1]["refreshToken"] == "REFRESH"                       # no field 5 → kept
        c.get_message_read_range([FRIENDS[0]])                             # not due any more
        assert [x[1] for x in fake.calls][4:] == ["getMessageReadRange"]
        # not due yet (receipt time + duration in the future): no refresh
        fake2 = FakeSend()
        c3 = refresh_client(fake2, d, saved_at=_t.time())
        c3.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake2.calls] == ["getMessageReadRange"]
        # tokenIssueTimeEpochSec is not used for the due time
        fake3 = FakeSend()
        c4 = refresh_client(fake3, d, v3={**V3, "tokenIssueTimeEpochSec": 1}, saved_at=_t.time())
        c4.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake3.calls] == ["getMessageReadRange"]


def test_refresh_retries_bounded():
    """HTTP errors back off 1 s × 1.5 with ±10 % jitter and stop after REFRESH_STEP_ATTEMPTS;
    IOException: the 4th aborts; a failed round waits for the next backoff step."""
    import httpx
    import time as _t
    from src.android.client import REFRESH_STEP_ATTEMPTS
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        fake.refresh_answers = [Resp(b"", status=500), Resp(b"", status=502)]
        c = refresh_client(fake, d)
        c.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake.calls].count("refresh") == 3 and c.access_token == "TOKEN2"
        assert len(c.sleeps) == 2 and 0.9 <= c.sleeps[0] <= 1.1 and 1.35 <= c.sleeps[1] <= 1.65

        # persistent HTTP errors: bounded, then no new round before the backoff
        fake2 = FakeSend()
        fake2.refresh_answers = [Resp(b"", status=500)] * 50
        c2 = refresh_client(fake2, d)
        c2.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake2.calls].count("refresh") == REFRESH_STEP_ATTEMPTS
        assert c2.access_token == "TOKEN" and c2._refresh_retry_at > _t.time()
        n = len(fake2.calls)
        c2.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake2.calls[n:]] == ["getMessageReadRange"]  # waits for the backoff

        # IOException on the first report: counted, the 4th aborts the whole round (no refresh)
        fake3 = FakeSend()
        fake3.report_answers = [httpx.ConnectError("down")] * 4
        c3 = refresh_client(fake3, d)
        c3.get_message_read_range([FRIENDS[0]])
        names = [x[1] for x in fake3.calls]
        assert names.count("reportRefreshedAccessToken") == 4 and "refresh" not in names
        assert c3.refresh_token == "REFRESH" and c3._refresh_retry_at > _t.time()      # credential kept

        # server RetryPolicy overrides the defaults
        fake4 = FakeSend()
        fake4.refresh_answers = [Resp(b"", status=500)]
        c4 = refresh_client(fake4, d, v3={**V3, "refreshApiRetryPolicy": {
            "initialDelayInMillis": 5000, "maxDelayInMillis": 8000, "multiplier": 2.0, "jitterRate": 0.0}})
        c4.get_message_read_range([FRIENDS[0]])
        assert c4.sleeps == [5.0]


def test_refresh_invalid_request():
    """errorCode 1000: on the first report the report is given up and the refresh goes on; on
    refresh the V3 credential is dropped (and stays dropped after a restart)."""
    with tempfile.TemporaryDirectory() as d:
        err = Resp(reply("x", [[12, 1, [[8, 1, 1000], [10, 2, 0]]]]))
        fake = FakeSend()
        fake.report_answers = [err]
        c = refresh_client(fake, d)
        c.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake.calls].count("reportRefreshedAccessToken") == 2 and c.access_token == "TOKEN2"

        saved = []
        fake2 = FakeSend()
        fake2.refresh_answers = [err, err]
        c2 = refresh_client(fake2, d, saved)
        c2.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake2.calls].count("refresh") == 1 and c2.refresh_token is None
        assert saved[-1] == {"refreshInvalidFor": "REFRESH"}
        c3 = refresh_client(FakeSend(), d, v3={**V3, "refreshInvalidFor": "REFRESH"})
        assert c3.refresh_token is None and not c3._refresh_due()


def test_refresh_required_header():
    """A response with x-line-access-refresh-required for the current token starts a round."""
    import time as _t

    class F(FakeSend):
        def post(self, url, content=None, headers=None, timeout=None):
            r = super().post(url, content, headers, timeout)
            if self.calls[-1][1] == "getMessageReadRange" and len(self.calls) == 1:
                r.headers = {"x-line-access-refresh-required": "1"}
            return r

    with tempfile.TemporaryDirectory() as d:
        fake = F()
        c = refresh_client(fake, d, saved_at=_t.time())                    # not due by time
        c.get_message_read_range([FRIENDS[0]])
        assert [x[1] for x in fake.calls] == ["getMessageReadRange", "reportRefreshedAccessToken", "refresh",
                                              "reportRefreshedAccessToken"]


def test_119_on_compact_send():
    """119 on /CA5: one refresh round, then the same body once more with the new token; a round
    that fails sets the backoff, so the next 119 does not start another round right away."""
    import time as _t
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend(compact_errors=[119])
        c = refresh_client(fake, d, saved_at=_t.time())
        c.send_message(TO, "hi")
        assert [x[1] for x in fake.calls] == ["compact", "reportRefreshedAccessToken", "refresh",
                                              "reportRefreshedAccessToken", "compact"]
        first, last = fake.calls[0], fake.calls[-1]
        assert first[2] == last[2] and first[3]["x-lai"] == last[3]["x-lai"] == "1"
        assert first[3]["x-line-access"] == "TOKEN" and last[3]["x-line-access"] == "TOKEN2"

        fake2 = FakeSend(compact_errors=[119, 119])
        fake2.refresh_answers = [Resp(b"", status=500)] * 10
        c2 = refresh_client(fake2, d, saved_at=_t.time())
        for _ in range(2):
            try:
                c2.send_message(TO, "hi")
            except NativeError:
                pass
        names = [x[1] for x in fake2.calls]
        assert names.count("refresh") == 4 and names.count("compact") == 2, names


# ── after login (gg5.m), configurations, E2EE switch, media flow ──

def post_client(fake, tmp):
    use_tmp(tmp)
    return AndroidClient("TOKEN", ME, transport=NativeTransport(client=fake, device=A.ANDROID_TABLET), e2ee=False)


def test_post_login_requests():
    from src.android.client import BULK_SETTING_KEYS, bulk_setting_chunks
    with tempfile.TemporaryDirectory() as d:
        fake = FakeAndroidLegy()
        c = post_client(fake, Path(d))
        out = c.post_login_sync()
        assert out["result"] == "Success", out
        calls = [(x[0].split("legy.line-apps.com", 1)[-1], x[1], x[2]) for x in fake.calls]
        assert [x[:2] for x in calls[:4]] == [("/S4", "getProfile"), ("/US4", "bulkGetSetting"),
                                             ("/S4", "getConfigurations"), ("/S4", "getSettings")]
        assert [x[1] for x in fake.calls[4:]] == LATER_TASKS
        assert calls[0][2] == {1: 2}                                       # syncReason INITIALIZATION
        bulk = calls[1][2]
        assert list(bulk) == [2] and list(bulk[2]) == [1]                  # z85.b {2: a95.a {1: set}}
        entries = bulk[2][1]
        assert all(list(e) == [1] for e in entries)                        # a95.e: keyName only, no ns
        assert [e[1].decode() for e in entries] == JAVA_BULK_ORDER == bulk_setting_chunks()[0]
        assert sorted(JAVA_BULK_ORDER) == sorted(BULK_SETTING_KEYS) and len(entries) == 19
        assert calls[2][2] == {2: 0, 3: b"", 4: b"", 5: b"TW", 6: b"", 7: 2}
        assert calls[3][2] == {1: 2}
        assert c.profile_region_code == "TW" and c.state.revision == 7 and c.state.e2ee_enable is True
        assert A.locale_country("zh_TW") == "TW" and A.locale_country("ja") == "" and A.locale_country("en-us") == "US"
        # 33 keys would be two calls of 32 + 1
        assert [len(x) for x in bulk_setting_chunks([f"k{i}" for i in range(33)])] == [32, 1]


def test_post_login_failures_stop():
    cases = [
        ({"getProfile": 5}, ["getProfile", "bulkGetSetting", "getConfigurations", "getSettings"] + LATER_TASKS,
         "Success", None),
        ({"bulkGetSetting": 1}, ["getProfile", "bulkGetSetting"], "Failure", "bulkGetSetting"),
        ({"bulkGetSetting": "error-key"}, ["getProfile", "bulkGetSetting"], "Failure", "bulkGetSetting"),
        ({"getConfigurations": 1}, ["getProfile", "bulkGetSetting", "getConfigurations"], "Failure",
         "getConfigurations"),
        ({"getSettings": 1}, ["getProfile", "bulkGetSetting", "getConfigurations", "getSettings"], "Failure",
         "getSettings"),
    ]
    for fail, names, result, at in cases:
        with tempfile.TemporaryDirectory() as d:
            fake = FakeAndroidLegy(post_login=PostLoginAnswers(fail=fail))
            out = post_client(fake, Path(d)).post_login_sync()
            assert [x[1] for x in fake.calls] == names, (fail, fake.calls)
            assert out["result"] == result and out.get("failed_at") == at, out
    # a failed bulkGetSetting in a real login: the login itself is kept, the summary says Failure
    with tempfile.TemporaryDirectory() as d:
        fake = FakeAndroidLegy(post_login=PostLoginAnswers(fail={"bulkGetSetting": "error-key"}))
        res, _, log = login(fake, Path(d))
        assert res.access_token == "ACCESS-A" and res.post_login["result"] == "Failure"
        assert "getConfigurations" not in [x[1] for x in fake.calls] and A.TOKENS_FILE.exists()


def test_configurations_persistence():
    import json
    from src.android.settings import AndroidAccountState
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "android_configurations.json"
        st = AndroidAccountState(f, ME)
        assert not st.loaded and st.current == {} and st.revision == 0 and not st.e2ee_send_enabled()
        assert st.apply_configurations(5, {}) is False and not f.exists()            # empty map: nothing
        st.save_media_flow("u1", {"image": 2}, 10 ** 15)
        assert st.apply_configurations(5, {"a": "1", "function.media.message.flow.v2.image": "Y"})
        assert st.revision == 5 and st.flag("function.media.message.flow.v2.image")
        assert st.media_flow("u1") is None                                           # flag changed: cleared
        st.apply_configurations(6, {"b": "2"})
        assert st.current == {"b": "2"} and not st.flag("function.media.message.flow.v2.image")  # replaced
        rec = json.loads(f.read_text())[ME]
        assert rec["configMap"] == {"a": "1", "function.media.message.flow.v2.image": "Y", "b": "2"}  # merged
        assert rec["REVISION_KEY"] == 6
        # new process: stored map loaded, revision back to 0 (containsValue(REVISION_KEY) never true)
        st2 = AndroidAccountState(f, ME)
        assert st2.loaded and st2.revision == 0 and st2.current == rec["configMap"]
        st2.set_enable_e2ee(True)
        assert st2.current["function.e2ee"] == "Y" and st2.current["a"] == "1"
        st2.set_enable_e2ee(False)
        assert json.loads(f.read_text())[ME]["configMap"]["function.e2ee"] == "N"
        assert AndroidAccountState(f, "u" + "9" * 32).current == {}                 # per mid
        # revision sent: 0, then the value of the last call in the same process, 0 after a restart
        fake = FakeAndroidLegy()
        c = post_client(fake, Path(d))
        c.get_configurations(2)
        c.get_configurations(3)
        c2 = post_client(fake, Path(d))
        c2.get_configurations(2)
        sent = [x[2] for x in fake.calls if x[1] == "getConfigurations"]
        assert [x[2] for x in sent] == [0, 7, 0] and [x[7] for x in sent] == [2, 3, 2]


class FakeSendFlow(FakeSend):
    """FakeSend that also answers determineMediaMessageFlow / negotiateE2EEPublicKey."""

    def __init__(self, flow_answers=(), **kw):
        super().__init__(**kw)
        self.flow_answers = list(flow_answers)

    def post(self, url, content=None, headers=None, timeout=None):
        name, args = read_call(content)
        if name == "determineMediaMessageFlow":
            self.calls.append(("/S4", name, args, dict(headers or {})))
            a = self.flow_answers.pop(0)
            if isinstance(a, int):
                return Resp(reply(name, [[12, 1, [[8, 1, a], [11, 2, "x"]]]]))
            return Resp(reply(name, [[12, 0, [[13, 1, [8, 8, a[0]]], [10, 2, a[1]]]]]))
        return super().post(url, content, headers, timeout)


def test_e2ee_switch():
    with tempfile.TemporaryDirectory() as d:
        # no configurations / settings: plain text, as the app (lh8.c.b() false), no negotiation
        fake = FakeSend()
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        c.send_message(TO, "hi")
        assert [x[0] for x in fake.calls] == ["/CA5"] and c.e2ee.actions == []
        assert AndroidBackend(c).is_e2ee_chat(TO) is False and c.e2ee.actions == []
        # only one of the two switches: still plain
        c.state.set_e2ee_enable(True)
        c.send_message(TO, "hi")
        c.state.set_e2ee_enable(False)
        c.state.apply_configurations(1, {"function.e2ee": "Y"})
        c.send_message(TO, "hi")
        assert [x[0] for x in fake.calls] == ["/CA5"] * 3
        c.state.set_e2ee_enable(True)
        sent = c.send_message(TO, "hi")
        assert fake.calls[-1][0] == "/ECA5"
        # the compact reply has no metadata: the result still says it was encrypted, text readable
        assert sent["contentMetadata"]["e2eeVersion"] == "2" and sent["text"] == "hi"
        # e2ee keys missing: plain whatever the switches say
        c.e2ee = None
        c.send_message(TO, "hi")
        assert fake.calls[-1][0] == "/CA5"
    with tempfile.TemporaryDirectory() as d:
        # plain send answered 82 E2EE_RETRY_ENCRYPT: both switches on (lh8.k), resend encrypted
        fake = FakeSend(compact_errors=[82])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        c.send_message(TO, "hi")
        assert [x[0] for x in fake.calls] == ["/CA5", "/ECA5"] and {x[3]["x-lai"] for x in fake.calls} == {"1"}
        assert c.state.e2ee_enable and c.state.flag("function.e2ee") and c.e2ee.actions == [("negotiate", TO)]
        # 89 E2EE_SENDER_NOT_ALLOWED: setEnableE2EE(false) → function.e2ee "N", resend plain
        fake.compact_errors = [89]
        c.send_message(TO, "x")
        assert [x[0] for x in fake.calls][-2:] == ["/ECA5", "/CA5"] and c.state.current["function.e2ee"] == "N"
        # 98 on an encrypted send: the chat is marked plain, its media flow row deleted (kk8.e4.l)
        e2ee_on(c)
        c.state.save_media_flow(TO, {"image": 2}, 10 ** 15)
        fake.compact_errors = [98]
        c.send_message(TO, "x")
        assert ("plain", TO) in c.e2ee.actions and c.state.media_flow(TO) is None


def test_media_flow_cache():
    from src.android.client import MediaFlowError
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSendFlow(flow_answers=[({1: 2, 2: 1, 14: 9}, 60000), ({1: 1}, 0), 5])
        c = android(fake, Path(d))
        assert c.media_message_flow(TO, 1) == 1 and fake.calls == []          # flag off: V1, no call
        c.state.apply_configurations(1, {"function.media.message.flow.v2.image": "Y"})
        assert c.media_message_flow("m" + TO[1:], 1) == 1 and fake.calls == []  # Square: V1
        assert c.media_message_flow(TO, 1) == 2
        call = fake.calls[-1]
        assert call[1] == "determineMediaMessageFlow" and call[2] == {1: {1: TO.encode()}}
        row = c.state.media_flow(TO)
        assert row["image"] == 2 and row["video"] == 1 and row["file"] == 1 and row["audio"] == 1   # 9 → V1
        assert c.media_message_flow(TO, 1) == 2 and len(fake.calls) == 1      # cached (ttl 60 s)
        c.state.save_media_flow(TO, row, 1)                                   # expired
        assert c.media_message_flow(TO, 1) == 1 and len(fake.calls) == 2      # asked again, ttl 0
        try:
            c.media_message_flow(TO, 1)                                       # ttl 0 → asks; error 5
        except MediaFlowError:
            pass
        else:
            raise AssertionError("no MediaFlowError")
        assert len(fake.calls) == 3 and c.state.media_flow(TO) is None


def test_require_encrypted_media_send():
    from src.android.client import EncryptionRequired
    meta = {"ENC_KM": "a" * 44, "OID": "O", "SID": "emi", "FILE_SIZE": "10"}
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        for setup in (lambda: None, lambda: e2ee_on(c) or c.e2ee.plain.add(TO)):
            setup()
            try:
                c.send_message(TO, None, content_type=1, metadata=meta, require_encrypted=True)
            except EncryptionRequired:
                pass
            else:
                raise AssertionError("sent unencrypted")
        assert fake.calls == []
        c.e2ee.plain.clear()
        sent = c.send_message(TO, None, content_type=1, metadata=meta, require_encrypted=True)
        m = fake.calls[-1][2][2]
        assert fake.calls[-1][1] == "sendMessage" and m[15] == 1 and m[14] is True and 20 in m
        assert m[18][b"e2eeVersion"] == b"2" and sent["id"] == "5000"
        # 98 on the media send: row deleted, no plaintext resend; 122: row deleted, no resend
        for code in (98, 122):
            fake2 = FakeSend(send_errors=[code])
            c2 = android(fake2, Path(d))
            c2.e2ee = StubE2EE()
            e2ee_on(c2)
            c2.state.save_media_flow(TO, {"image": 2}, 10 ** 15)
            try:
                c2.send_message(TO, None, content_type=1, metadata=meta, require_encrypted=True)
            except NativeError as e:
                assert e.code == code
            else:
                raise AssertionError("no error")
            assert len(fake2.calls) == 1 and c2.state.media_flow(TO) is None
    # images (V1 / V2) and files (V2) are sent; the rest is refused inside NativeMedia.send
    assert AndroidBackend.media_send_supported is True


def test_media_seq_mute_and_whitelist():
    """kk8.e4 seq = the message's local id (passed for V2 media); jk8.m1.a() metadata per xv1.e.a();
    the file extension whitelist as nh5.p2 reads it (default "")."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        local = c.next_local_message_id()
        assert local == 1
        c.send_message(TO, None, content_type=1, metadata={"OID": "x"}, seq=local)
        c.send_message(TO, None, content_type=1, metadata={"OID": "y"})
        s4 = [x for x in fake.calls if x[1] == "sendMessage"]
        assert [x[2][1] for x in s4] == [1, 2]
        # NONE (no configuration) / LAB: NOTIFICATION_DISABLED "null"; PREMIUM: PREMIUM_MUTE_MESSAGE "false" first
        assert c.send_mute_metadata() == {"NOTIFICATION_DISABLED": "null"}
        c.state.apply_configurations(1, {"function.lab.silent_message": "Y"})
        assert c.send_mute_metadata() == {"NOTIFICATION_DISABLED": "null"}
        c.state.apply_configurations(2, {"function.premium.common.service": "Y"})
        assert c.send_mute_metadata() == {"NOTIFICATION_DISABLED": "null"}
        c.state.apply_configurations(3, {"function.premium.common.service": "Y",
                                         "function.premium.common.mute_message": "Y"})
        assert list(c.send_mute_metadata().items()) == [("PREMIUM_MUTE_MESSAGE", "false"),
                                                         ("NOTIFICATION_DISABLED", "null")]
        # "null" is kept by kk8.e4.k() (only null / "" are dropped) and goes out on /S4
        c.send_message(TO, None, content_type=1, metadata={"NOTIFICATION_DISABLED": "null", "OID": "z", "E": ""})
        assert fake.calls[-1][2][2][18] == {b"NOTIFICATION_DISABLED": b"null", b"OID": b"z"}
        # text on /S4 (premium configuration): MENTION / REPLACE / STICON_OWNERSHIP, then the m1.a() keys
        c.send_message(TO, "@A hi", metadata={"STICON_OWNERSHIP": "[]", "X": "1", "MENTION": '{"MENTIONEES": [{"M": "u1", "S": "0", "E": "2"}]}', "REPLACE": "{}"})
        assert list(fake.calls[-1][2][2][18]) == [b"MENTION", b"REPLACE", b"STICON_OWNERSHIP",
                                                   b"PREMIUM_MUTE_MESSAGE", b"NOTIFICATION_DISABLED", b"X"]
        assert c.file_extension_whitelist() == ""
        c.state.apply_configurations(4, {"function.file.extension.whitelist": "pdf,docx"})
        assert c.file_extension_whitelist() == "pdf,docx"


def test_text_emtver_and_compact_header_order():
    """kk8.e4.k(): EMTVER = le7.a.C0391a.e(text) (null → absent); /CA5 L2() carries it as F(version).
    vk8.c.flush(): the request's own headers are {x-lai} only, so x-lai comes before the interceptor
    / bridge headers (h2pool.ordered_headers)."""
    from src.android import compact as C
    from src.android.h2pool import ordered_headers
    assert C.text_emoticon_version("plain") is None
    assert [C.text_emoticon_version(t) for t in ("\U00100001", "\U00100080", "\U001000A0",
                                                 "\U00100100\U00100101abc\U0010FFFF")] == [1, 2, 3, 4]
    assert C.text_emoticon_version("\U00100100") is None                                   # V4 needs the sequence
    assert C.text_emoticon_version("\U00100100\U00100101a\nb\U0010FFFF") is None         # "." stops at \n
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        c.send_message(TO, "hi \U00100080")
        assert fake.calls[-1][0] == "/CA5" and fake.calls[-1][2].endswith(b"\x04")        # F(2): zigzag 4
        c.send_message(TO, "re \U00100080", reply_to="77")
        assert list(fake.calls[-1][2][2][18].items()) == [(b"NOTIFICATION_DISABLED", b"null"), (b"EMTVER", b"2")]
        c.send_message(TO, "re", reply_to="77")
        assert b"EMTVER" not in fake.calls[-1][2][2][18]
    order = [k for k, _ in ordered_headers({"user-agent": "UA", "x-line-access": "T", "x-line-application": "A",
                                            "x-lal": "zh_TW", "x-lpv": "1", "content-type": "application/x-thrift",
                                            "accept-encoding": "gzip", "x-lai": "5"})]
    assert order[0] == "x-lai" and order[1:] == ["user-agent", "x-line-access", "x-line-application", "x-lal",
                                                 "x-lpv", "content-type", "accept-encoding"]


def test_obs_id_cache_state_and_image_group_backend():
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSend()
        c = android(fake, Path(d))
        v1, v2 = "message_content_obs_id_cache", "message_content_encryption_cache"
        assert c.state.obs_cache_find(v2, "s", "f") is None
        c.state.obs_cache_put(v2, {"file_hash": "f", "sampled_data_hash": "s", "object_id": "O"})
        c2 = android(fake, Path(d))                     # persisted per account, per table
        assert c2.state.obs_cache_find(v2, "s", "f")["object_id"] == "O"
        assert c2.state.obs_cache_find(v1, "s", "f") is None
        assert c2.state.obs_cache_find(v2, "other", "f") is None      # EXISTS(sampled) fails first
        assert c2.state.obs_cache_find(v2, "s", "g") is None
        b = AndroidBackend(c2)
        seen = []
        c2.media.send_images = lambda to, items, original: seen.append((to, len(items), original)) or []
        assert b.send_image_group(TO, [b"a", b"b"], "standard") == [] and seen == [(TO, 2, False)]


def test_android_file_send_end_to_end():
    """File as the app sends it in flow V2: the VIDEO flag / flowMap[VIDEO] decide (kk8.h0.b()),
    upload to /r/talk/emf/reqid-…, sendMessage FILE with seq = the local id, E2EE."""
    import json as _json
    from src.native import media as NM
    from test_native_media_offline import FakeResp, RawHTTP
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSendFlow(flow_answers=[({1: 1, 2: 2, 14: 1}, 60000)])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        c.state.set_e2ee_enable(True)
        c.state.apply_configurations(1, {"function.e2ee": "Y", "function.media.message.flow.v2.video": "Y",
                                         "function.file.extension.whitelist": "pdf"})
        c.acquire_encrypted_access_token = lambda ft: "3600\x1eENC"
        http = RawHTTP([FakeResp(201, {"x-obs-oid": "FOID"})])
        m = NM.NativeMedia(c, http=http)
        data = b"%PDF-1.7 " + bytes(range(256)) * 10
        res = m.send(TO, data, "/tmp/報告.PDF", "original", True)
        flow_call = [x for x in fake.calls if x[1] == "determineMediaMessageFlow"]
        assert len(flow_call) == 1 and res["flow"] == 2 and res["content_type"] == 14 and res["id"] == "5000"
        (method, url, headers, body), = http.reqs
        assert method == "POST" and url.startswith("https://obs.line-apps.com/r/talk/emf/reqid-")
        h = dict(headers)
        assert h["content-type"] == "" and _json.loads(base64.b64decode(h["x-obs-params"])) == {
            "ver": "2.0", "name": str(res["local_id"]), "type": "FILE", "range": f"bytes 0-{len(body) - 1}/{len(body)}"}
        s4 = [x for x in fake.calls if x[1] == "sendMessage"]
        assert len(s4) == 1 and s4[0][2][1] == res["local_id"]
        msg = s4[0][2][2]
        assert msg[15] == 14 and msg[14] is False
        assert list(msg[18]) == [b"FILE_NAME", b"FILE_SIZE", b"ENC_KM", b"OID", b"SID", b"e2eeVersion"]  # stub keeps all
        assert msg[18][b"FILE_NAME"] == "報告.PDF".encode() and msg[18][b"FILE_SIZE"] == str(len(data)).encode()
        assert msg[18][b"SID"] == b"emf" and msg[18][b"OID"] == b"FOID"
        assert NM.decrypt_media(body, msg[18][b"ENC_KM"].decode()) == data
        # the FILE flag alone does not matter: the app asks the VIDEO flow for files → V1 upload
        fake2 = FakeSendFlow(flow_answers=[])
        c2 = android(fake2, Path(d))
        c2.e2ee = StubE2EE()
        c2.state.set_e2ee_enable(True)
        c2.state.apply_configurations(2, {"function.e2ee": "Y", "function.media.message.flow.v2.file": "Y"})
        c2.acquire_encrypted_access_token = lambda ft: "3600\x1eENC"
        http2 = RawHTTP([FakeResp(201, {"x-obs-oid": "V1ID"})])
        r1 = NM.NativeMedia(c2, http=http2).send(TO, b"abc", "notes", "original", True)
        assert r1["flow"] == 1 and http2.reqs[0][1].endswith("/r/talk/m/reqseq") and fake2.calls == []
        http2 = RawHTTP([])
        # extension outside the whitelist: refused before anything (no local id, no flow query)
        try:
            NM.NativeMedia(c2, http=http2).send(TO, b"abc", "a.exe", "original", True)
        except NM.MediaUnsupported as e:
            assert "whitelist" in str(e)
        else:
            raise AssertionError("exe sent")
        assert not http2.reqs and fake2.calls == []


def test_platform():
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        p = get_platform("android")
        assert isinstance(p, AndroidPlatform) and p.name == "android"
        assert p.label == "LINE for Android 26.19.0 (tablet)" and not p.has_saved_login()
        assert p.transport().device is A.ANDROID_TABLET
        r = p.logout(None)
        assert r["logged_out_on_server"] is False and r["removed"] == []
        # this account's rows of android_local.db go with the login (the server part is stubbed)
        from src.native.backend import NativePlatform
        c = client(FakeTalk())
        c.local_db.add_message(FRIENDS[0], {"id": "1", "from": FRIENDS[0], "to": ME, "createdTime": 1},
                               count_unread=True)
        orig = NativePlatform.logout
        NativePlatform.logout = lambda self, backend, forget_certificate=False: {"removed": []}
        try:
            r = p.logout(AndroidBackend(c))
        finally:
            NativePlatform.logout = orig
        assert "local_db" in r["removed"] and not c.local_db.path.exists()


# ── AUDIT_API_COVERAGE M1–M7 ──

def test_pin_poll_once_120s():
    """checkPinCodeVerified: gg5.f.a → fg5.o.J, fixed 120 s, one request; a timeout ends the login."""
    import httpx
    with tempfile.TemporaryDirectory() as d:
        fake = FakeAndroidLegy(poll_timeouts=0)
        orig = fake.post

        def post(url, content=None, headers=None, timeout=None):
            name, _ = read_call(content)
            if name == "checkPinCodeVerified":
                fake.calls.append((url, name, {}, dict(headers or {})))
                assert timeout == 120, timeout              # withTimeout(120 s), no margin
                raise httpx.ReadTimeout("timeout")
            return orig(url, content, headers, timeout)
        fake.post = post
        try:
            login(fake, Path(d))
        except TimeoutError:
            pass
        else:
            raise AssertionError("login went on")
        assert [c[1] for c in fake.calls].count("checkPinCodeVerified") == 1
    assert A.ANDROID_TABLET.pin_poll_timeout == 120


def test_transport_timeouts():
    """The app's shared OkHttp client: read 20 s, connect / write 10 s on every legy call; the long
    poll path keeps the caller's timeout as its read timeout (fg5.o F() = 0)."""
    import httpx
    from src.android.transport import AndroidTransport
    seen = []

    class Fake:
        def post(self, url, content=None, headers=None, timeout=None):
            seen.append(timeout)
            return Resp(reply("getProfile", [[12, 0, []]]))
    t = AndroidTransport(client=Fake(), device=A.ANDROID_TABLET)
    t.call("/S4", "getProfile", [], timeout=30)
    t.call(A.SQR_LP_PATH, "checkQrCodeVerified", [], timeout=160)
    assert isinstance(seen[0], httpx.Timeout) and seen[0].read == 20 and seen[0].connect == 10 and seen[0].write == 10
    assert seen[1].read == 160 and seen[1].connect == 10
    assert isinstance(AndroidPlatform().transport(), AndroidTransport)


class RaisingRegroup(StubE2EE):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def register_group_key(self, to, attempts=1):
        self.actions.append(("regroup", to))
        if self.exc:
            e, self.exc = self.exc, None
            raise e


GROUP_TO = "c" + TO[1:]


def test_lh8k_error_handling():
    """kk8.e4.l → lh8.k.c for plain and encrypted sends alike."""
    from src.android.e2ee import OwnKeyMissing
    with tempfile.TemporaryDirectory() as d:
        # plain send answered 98: chat marked plain (h0.z), resent (plain) — M5
        fake = FakeSend(compact_errors=[98])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        sent = c.send_message(TO, "hi")
        assert [x[0] for x in fake.calls] == ["/CA5", "/CA5"] and ("plain", TO) in c.e2ee.actions
        assert sent["id"]
        # plain send answered 87: E2EE_ENABLE false, resent
        fake = FakeSend(compact_errors=[87])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        e2ee_on(c)
        c.e2ee.plain.add(TO)
        c.send_message(TO, "hi")
        assert [x[0] for x in fake.calls] == ["/CA5", "/CA5"] and c.state.e2ee_enable is False
        # 99: h0.b() once, then the resend (encrypted with the new key)
        fake = FakeSend(compact_errors=[99])
        c = android(fake, Path(d))
        c.e2ee = StubE2EE()
        e2ee_on(c)
        c.send_message(GROUP_TO, "hi")
        assert c.e2ee.actions == [("regroup", GROUP_TO)] and [x[0] for x in fake.calls] == ["/ECA5", "/ECA5"]
        # 99, b() answered 100 by the server → handled again (i + 1): chat plain, resent — M6
        fake = FakeSend(compact_errors=[99])
        c = android(fake, Path(d))
        c.e2ee = RaisingRegroup(NativeError("registerE2EEGroupKey", 100, declared=True))
        e2ee_on(c)
        c.send_message(GROUP_TO, "hi")
        assert ("plain", GROUP_TO) in c.e2ee.actions and [x[0] for x in fake.calls] == ["/ECA5", "/CA5"]
        # 99, b() → nh8.a (own key): the app re-registers its own key (not implemented) → fails
        for exc in (OwnKeyMissing("own key"), NativeError("registerE2EEGroupKey", message="HTTP", status=500)):
            fake = FakeSend(compact_errors=[99])
            c = android(fake, Path(d))
            c.e2ee = RaisingRegroup(exc)
            e2ee_on(c)
            try:
                c.send_message(GROUP_TO, "hi")
            except NativeError as e:
                assert e.code == 99
            else:
                raise AssertionError("sent")
            assert len(fake.calls) == 1
        # not handled by lh8.k.c (83 own key re-registration, 85, 91, 97): fails at once
        for code in (83, 85, 91, 97):
            fake = FakeSend(compact_errors=[code])
            c = android(fake, Path(d))
            c.e2ee = StubE2EE()
            try:
                c.send_message(TO, "hi")
            except NativeError as e:
                assert e.code == code
            else:
                raise AssertionError("sent")
            assert len(fake.calls) == 1
        # 82 without our E2EE key (h0.h == null → x(), not implemented): fails
        fake = FakeSend(compact_errors=[82])
        c = android(fake, Path(d))
        try:
            c.send_message(TO, "hi")
        except NativeError as e:
            assert e.code == 82
        else:
            raise AssertionError("sent")
        assert len(fake.calls) == 1


def test_backend_reads_without_app_action_off():
    """#12 / #13 / #15: own profile, contacts and groups from the local store only; mentions need
    a stored contact; group read status / members refused before any request."""
    from src.account.account import Account
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        fake = FakeSend()
        c = android(fake, Path(d))
        b = AndroidBackend(c)
        a = Account(b)
        a.pacer.enabled = False
        assert a.whoami()["display_name"] is None and fake.calls == []        # no getProfile(1)
        assert b.contacts([TO]) == {} and fake.calls == []                    # no getContactsV3(8)
        for call in (lambda: a.get_group_members(GROUP_TO), lambda: b.groups([GROUP_TO]),
                     lambda: b.read_ranges(GROUP_TO)):
            try:
                call()
            except LineError as e:
                assert "group" in str(e)
            else:
                raise AssertionError("group read")
        assert fake.calls == []
        # a mention of a mid with no local contact: gi8.e.b → null → string 0x7f154978 ("不明" in
        # zh_TW), no getContactsV3
        text, meta = b.compose_mentions(["hi ", {"mid": TO, "name": "Ignored"}])
        assert text.startswith("hi @不明") and fake.calls == []
        import json as _json
        assert _json.loads(meta["MENTION"])["MENTIONEES"] == [{"S": "3", "E": "6", "M": TO}]
        from src.android.backend import unknown_label
        assert unknown_label("en_US") == "Unknown" and unknown_label("ja_JP") == "Unknown"
        assert unknown_label("de_DE") == "Unbekannt" and unknown_label("pt_BR") == "Desconhecido"
        assert unknown_label("zh_HK") == "Unknown" and unknown_label("id_ID") == "Tidak Diketahui"
        # a stored profile / contact is used
        c.local.save_profile({"mid": ME, "displayName": "Me"})
        c.local.put_many("contacts", {TO: {"mid": TO, "displayName": "Peer"}})
        b2 = AndroidBackend(c)
        assert b2.profile["displayName"] == "Me" and b2.contacts([TO])[TO]["displayName"] == "Peer"
        text, meta = b2.compose_mentions(["hey ", {"mid": TO, "name": "X"}, {"mid": ME}, {"all": True}])
        assert text == "hey @Peer @Me @All " and "MENTION" in meta and fake.calls == []
        # the server name (ContactData.serverName, jm3.u1.r0()) wins over the nickname
        c.local.put_many("contacts", {TO: {"mid": TO, "displayName": "Peer", "displayNameOverridden": "Nick"}})
        assert AndroidBackend(c).compose_mentions([{"mid": TO}])[0] == "@Peer "
        # 1:1 read status: getMessageReadRange once (the chat's message list, z68.t)
        assert b2.read_ranges(TO) == {} and [x[1] for x in fake.calls] == ["getMessageReadRange"]


class FakeSquare(FakeSend):
    """FakeSend plus SquareService on /SQ1 (getSquareChat, sendMessage)."""

    def __init__(self, member=None, chat_flags=True, thread=None):
        super().__init__()
        self.member = member                 # SquareChatMember fields or None
        self.chat_flags = chat_flags         # SquareChat 10 messageVisibility / 11 ableToSearchMessage
        self.thread = thread                 # getSquareThread answer fields, or an int error code

    def post(self, url, content=None, headers=None, timeout=None):
        path = url.split("legy.line-apps.com", 1)[1]
        if path != "/SQ1":
            return super().post(url, content, headers, timeout)
        name, args = read_call(content)
        self.calls.append((path, name, args, dict(headers or {})))
        if name == "getSquareChat":
            chat = [[11, 1, "mCHAT"]] + ([[12, 10, [[2, 1, True]]], [8, 11, 1]] if self.chat_flags else [])
            fields = [[12, 1, chat]]
            if self.member is not None:
                fields.append([12, 2, self.member])
            return Resp(reply(name, [[12, 0, fields + [[12, 3, []]]]]))
        if name in ("sendMessage", "sendSquareThreadMessage"):
            return Resp(reply(name, [[12, 0, [[12, 1, [[12, 1, [[11, 4, "SQMSG1"], [10, 5, 1700000000009]]]]]]]]))
        if name == "getSquareThread":
            if isinstance(self.thread, int):     # SquareException {1 errorCode}
                return Resp(reply(name, [[12, 1, [[8, 1, self.thread]]]]))
            return Resp(reply(name, [[12, 0, self.thread or []]]))
        raise AssertionError((path, name))


def _raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{exc.__name__} not raised")


SQ_CHAT = "m" + "a" * 32
SQ_MEMBER = "p" + "b" * 32


def test_square_send_text():
    """kk8.e4.u → SendSquareMessageTask → SquareService sendMessage on /SQ1: {1 request {1 reqSeq i32 =
    local id, 2 squareChatMid, 3 SquareMessage {1 nd (from = my_member_mid), 3 fromType SQUARE 3,
    4 revision 0}}}; my_member_mid fetched once with getSquareChat and kept per chat; no E2EE."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSquare(member=[[11, 1, SQ_MEMBER], [11, 2, "mCHAT"], [8, 4, 1]])
        c = android(fake, Path(d))
        sent = c.send_message(SQ_CHAT, "hi")
        assert [(x[0], x[1]) for x in fake.calls] == [("/SQ1", "getSquareChat"), ("/SQ1", "sendMessage")]
        assert fake.calls[0][2] == {1: {1: SQ_CHAT.encode()}}
        req = fake.calls[1][2][1]
        assert req[1] == sent["seq"] and req[2] == SQ_CHAT.encode() and req[3][3] == 3 and req[3][4] == 0
        assert req[3][5] == 1                                    # SquareMessage() state = SENT
        nd = req[3][1]
        assert nd[1] == SQ_MEMBER.encode() and nd[2] == SQ_CHAT.encode() and nd[10] == b"hi" and nd[15] == 0
        assert 3 not in nd and 4 not in nd                      # toType / id null, as e4.k()
        assert sent["id"] == "SQMSG1" and sent["createdTime"] == 1700000000009 and sent["from"] == SQ_MEMBER
        # second message: the stored my_member_mid, no getSquareChat; a new local id
        sent2 = c.send_message(SQ_CHAT, "again")
        assert [x[1] for x in fake.calls[2:]] == ["sendMessage"] and sent2["seq"] == sent["seq"] + 1
        assert android(fake, Path(d)).square_my_member_mid(SQ_CHAT) == SQ_MEMBER      # persisted
        assert AndroidBackend(c).is_e2ee_chat(SQ_CHAT) is False
    # t76.m.h: a row without messageVisibility / messageSearchableState is fetched again every time
    with tempfile.TemporaryDirectory() as d:
        fake = FakeSquare(member=[[11, 1, SQ_MEMBER], [8, 4, 1]], chat_flags=False)
        c = android(fake, Path(d))
        c.send_message(SQ_CHAT, "a")
        c.send_message(SQ_CHAT, "b")
        assert [x[1] for x in fake.calls] == ["getSquareChat", "sendMessage"] * 2


def test_square_send_refusals():
    with tempfile.TemporaryDirectory() as d:
        # not a member (no SquareChatMember) / membershipState LEFT (2): no my_member_mid → not sent
        for i, member in enumerate((None, [[11, 1, SQ_MEMBER], [8, 4, 2]])):
            fake = FakeSquare(member=member)
            c = android(fake, Path(d) / str(i))
            _raises(NativeError, c.send_message, SQ_CHAT, "hi")
            assert [x[1] for x in fake.calls] == ["getSquareChat"]
        # thread: getSquareThread NOT_FOUND (404) → no local thread row → m76.b(14), nothing sent
        fake = FakeSquare(member=[[11, 1, SQ_MEMBER], [8, 4, 1]], thread=404)
        c = android(fake, Path(d) / "t404")
        e = _raises(NativeError, c.send_message, SQ_THREAD, "hi")
        assert e.code == 14 and [x[1] for x in fake.calls] == ["getSquareThread"]
        # a DELETED thread (state 2) is not saved either
        fake = FakeSquare(member=[[11, 1, SQ_MEMBER], [8, 4, 1]],
                          thread=[[12, 1, [[11, 1, SQ_THREAD], [11, 2, SQ_CHAT], [8, 5, 2], [10, 8, 3]]]])
        c = android(fake, Path(d) / "tdel")
        assert _raises(NativeError, c.send_message, SQ_THREAD, "hi").code == 14


SQ_THREAD = "t" + "c" * 32


def test_square_reply_and_thread_send():
    """Reply: relatedMessageServiceCode SQUARE (2), messageRelationType REPLY (3), relatedMessageId.
    Thread: getSquareThread {1 {1 threadMid, 2 true}} when the local row lacks revisions, then
    sendSquareThreadMessage {1 {1 reqSeq, 2 baseChatId, 3 threadMid, 4 SquareMessage}}, from = the
    base chat's myMemberId; a complete local row is used without a request."""
    with tempfile.TemporaryDirectory() as d:
        thread = [[12, 1, [[11, 1, SQ_THREAD], [11, 2, SQ_CHAT], [11, 3, "sSQ"], [11, 4, "555"], [8, 5, 1],
                           [10, 6, 0], [10, 7, 0], [10, 8, 7]]],
                  [12, 2, [[11, 1, SQ_MEMBER], [11, 2, SQ_THREAD], [11, 3, SQ_CHAT], [10, 4, 4], [8, 5, 1]]]]
        fake = FakeSquare(member=[[11, 1, SQ_MEMBER], [8, 4, 1]], thread=thread)
        c = android(fake, Path(d))
        c.send_message(SQ_CHAT, "re", reply_to="77")
        nd = fake.calls[-1][2][1][3][1]
        assert nd[21] == b"77" and nd[22] == 3 and nd[24] == 2
        sent = c.send_message(SQ_THREAD, "in thread")
        assert [x[1] for x in fake.calls] == ["getSquareChat", "sendMessage", "getSquareThread",
                                              "sendSquareThreadMessage"]
        assert fake.calls[2][2] == {1: {1: SQ_THREAD.encode(), 2: True}}
        req = fake.calls[3][2][1]
        assert req[1] == sent["seq"] and req[2] == SQ_CHAT.encode() and req[3] == SQ_THREAD.encode()
        sm = req[4]
        assert sm[3] == 3 and sm[4] == 0 and sm[5] == 1
        assert sm[1][1] == SQ_MEMBER.encode() and sm[1][2] == SQ_THREAD.encode() and sm[1][10] == b"in thread"
        row = c.square_thread(SQ_THREAD)
        assert row["baseChatId"] == SQ_CHAT and row["threadChatRevision"] == 7 and row["membershipRevision"] == 4
        c.send_message(SQ_THREAD, "again", reply_to="88")       # complete row: no getSquareThread
        assert [x[1] for x in fake.calls[4:]] == ["sendSquareThreadMessage"]
        assert fake.calls[-1][2][1][4][1][24] == 2


if __name__ == "__main__":
    use_tmp(Path(tempfile.mkdtemp()))                # never the real ~/.line-client
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all android offline tests passed")
