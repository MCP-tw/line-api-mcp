"""LINE for Android tablet, offline: the end of the post-login flow (notifyRegistrationComplete
right after getSettings, nothing else) with its retry at the next start, the forced logout on
TalkException 1 / 7 / 8, and the E2EE group-key negotiation fallback (h0.l). A fake legy answers;
no network; state goes to a temp dir.
"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from test_android_offline import ME, FakeAndroidLegy, PostLoginAnswers, post_client, use_tmp  # noqa: E402

from src.android import config as A  # noqa: E402
from src.android import client as AC  # noqa: E402
from src.android.settings import AndroidDeviceState, device_file  # noqa: E402


def calls_after_settings(fake):
    names = [c[1] for c in fake.calls]
    return fake.calls[names.index("getSettings") + 1:]


def test_later_tasks_requests():
    """After getSettings only notifyRegistrationComplete {2 udidHash = MD5(ANDROID_ID), 3
    X-Line-Application}: no note group home, Square, sticker / sticon, LAN, theme or worker request."""
    with tempfile.TemporaryDirectory() as d:
        fake = FakeAndroidLegy()
        c = post_client(fake, Path(d))
        out = c.post_login_sync()
        assert out["result"] == "Success", out
        assert [x[0] for x in out["steps"]] == ["getProfile", "bulkGetSetting", "getConfigurations",
                                                "getSettings", "notifyRegistrationComplete"]
        later = calls_after_settings(fake)
        assert [x[1] for x in later] == ["notifyRegistrationComplete"]
        dev = AndroidDeviceState(device_file(A.TOKENS_FILE))
        aid = dev.android_id()
        assert len(aid) == 16 and aid == aid.lower() and int(aid, 16) >= 0
        url, _, args, _ = later[0]
        assert url.split("legy.line-apps.com", 1)[-1] == "/S4"
        assert args == {2: hashlib.md5(aid.encode()).hexdigest().encode(),
                        3: b"ANDROIDSECONDARY\t26.19.0\tAndroid OS\t14"}
        assert not dev.retry_notify_registration_complete
        # removed with the background work: none of these exist any more
        for gone in ("note_group_home_init", "square_user_event_sync", "sync_sticker_and_sticon",
                     "registration_post_process", "run_registration_workers", "dark_theme_download",
                     "smartch_prefetch", "schedule_auto_suggest", "channel_token", "gss"):
            assert not hasattr(AC.AndroidClient, gone), gone


def test_startup_sends_only_the_retry():
    """startup(): nothing at all without the retry flag (no conn-info download, no dark theme /
    SmartCh worker), even with the old due-time entries in the local state."""
    with tempfile.TemporaryDirectory() as d:
        AC._STARTED.clear()
        fake = FakeAndroidLegy()
        c = post_client(fake, Path(d))
        c.local.put("darkTheme", "nextRunMs", 1)
        c.local.put("smartCh", "workerRunMs", 1)
        assert c.startup() == {} and fake.calls == []
        AC._STARTED.clear()


def test_notify_registration_complete_retry():
    with tempfile.TemporaryDirectory() as d:
        AC._STARTED.clear()
        fake = FakeAndroidLegy(post_login=PostLoginAnswers(fail={"notifyRegistrationComplete": 5}))
        c = post_client(fake, Path(d))
        out = c.post_login_sync()
        steps = [x[0] for x in out["steps"]]
        assert out["result"] == "Success" and steps[-1] == "notifyRegistrationComplete"
        dev = AndroidDeviceState(device_file(A.TOKENS_FILE))
        assert dev.retry_notify_registration_complete
        # same process: the splash task does not run again
        assert c.startup() == {}
        # next start (new process): sent again, the flag is removed on success
        AC._STARTED.clear()
        fake2 = FakeAndroidLegy()
        c2 = post_client(fake2, Path(d))
        assert c2.startup() == {"notifyRegistrationComplete": "ok"}
        assert [x[1] for x in fake2.calls] == ["notifyRegistrationComplete"]
        assert not dev.retry_notify_registration_complete
        AC._STARTED.clear()
        fake3 = FakeAndroidLegy()
        assert post_client(fake3, Path(d)).startup() == {} and fake3.calls == []
        # the ANDROID_ID is kept across logins
        aid = dev.android_id()
        assert AndroidDeviceState(device_file(A.TOKENS_FILE)).android_id() == aid


def test_force_logout_wipes():
    from src.native.transport import NativeError
    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        A.TOKENS_FILE.write_text(json.dumps({"auth_token": "TOKEN", "mid": ME}))
        for code, wiped in ((5, False), (1, True)):
            A.TOKENS_FILE.write_text(json.dumps({"auth_token": "TOKEN", "mid": ME}))
            fake = FakeAndroidLegy(post_login=PostLoginAnswers(fail={"getSettings": code}))
            c = post_client(fake, Path(d))
            try:
                c.get_settings()
            except NativeError as e:
                assert e.code == code
            assert A.TOKENS_FILE.exists() is not wiped, code


def test_group_key_fallback_marks_plain():
    """h0.l: the latest group key is not wrapped for our key and b() returns null → z(chat)."""
    from src.android.e2ee import AndroidE2EE

    class C:
        mid = ME

        def get_last_e2ee_group_shared_key(self, v, chat):
            return {"groupKeyId": 5, "receiverKeyId": 999, "creator": "u1", "creatorKeyId": 1,
                    "encryptedSharedKey": b"x", "keyVersion": 1, "allowedTypes": [], "specVersion": 2}

        def get_last_e2ee_public_keys(self, chat):
            return {}

    with tempfile.TemporaryDirectory() as d:
        use_tmp(Path(d))
        e = AndroidE2EE.__new__(AndroidE2EE)
        e.client, e.my_mid = C(), ME
        e._negotiation, e._my_keys, e._group_keys, e._public_keys = {}, {77: b"k"}, {}, {}
        e._bad_group, e._bad_keys = {}, {}
        states = []
        e._set_state = lambda chat, info: (states.append((chat, info)), e._negotiation.__setitem__(chat, info))
        e._group_state = lambda sk: {"keyId": sk["groupKeyId"]}
        assert e._negotiate_group("c1") is None
        assert states[-1] == ("c1", None)


if __name__ == "__main__":
    use_tmp(Path(tempfile.mkdtemp()))                # never the real ~/.line-client
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all android startup offline tests passed")
