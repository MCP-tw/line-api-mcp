"""LINE for Android feature-module operations, offline against a fake client: 45 (video thumbnail
revision) and 59 (noti center sender contact) are kept; the operations that only feed features no
MCP tool reads (channel 53, chat apps 94–98, scheduled messages 163–168, recommendation 8,
announcements 30, extended profile 82, GSS 118, birthday calendar 134 / 135, notification settings
49 bit 1) send nothing and store nothing (AUDIT_FULLSYNC_PUSH §29 has the app's behaviour)."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.android import push as PU  # noqa: E402
from test_android_ops_offline import GROUP, ME, PEER, m, op, setup  # noqa: E402


def fsetup(tmp):
    c, db, proc, spawned = setup(tmp)
    return c, db, proc, spawned


# ── operations ──

def test_video_thumbnail_revision_and_noti_center():
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = fsetup(Path(d))
        db.add_message(PEER, {**m("50", PEER, ME, None, 1), "contentType": 2}, count_unread=True)
        db.add_message(PEER, m("51", PEER, ME, "t", 2), count_unread=True)
        proc.apply([op(7, 45, None, None, "50"), op(8, 45, None, None, "51")])
        assert json.loads(db.row("50")["parameter"])["video_thumbnail_server_operation_revision"] == "7"
        assert "video_thumbnail_server_operation_revision" not in json.loads(db.row("51")["parameter"] or "{}")
        assert "video_thumbnail_server_operation_revision" not in (db.message("50")["contentMetadata"] or {})
        # 59: status ALERT_DISABLED → nothing; otherwise the sender's missing contact
        proc.apply([{**op(9, 59, json.dumps({"from": PEER})), "status": 1}, op(10, 59, "nojson"),
                    op(11, 59, json.dumps({"from": PEER}))])
        assert [x[:2] for x in c.calls] == [("getContactsV3", (PEER,))]


def test_removed_ops_send_nothing():
    """Every op without a handler is skipped (u1.c still advances the revision); none sends a request,
    starts a background job or writes the feature tables."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, spawned = fsetup(Path(d))
        bg = []
        proc.background = bg.append
        c.answers = {k: (lambda *a: (_ for _ in ()).throw(AssertionError("request sent")))
                     for k in ("getChannelInfo", "issueChannelToken", "getChatapp", "getMyChatapps",
                               "getRecommendationDetails", "getChatRoomAnnouncements", "getExtendedProfile",
                               "getContactCalendarEvents", "getUserFriendIds", "getBotFriendIds",
                               "getNotificationSettings", "getSettingsAttributes2", "bulkGetSetting")}
        sched = json.dumps({"scheduledMessageId": 1, "scheduledTime": 5})
        ops = [op(1, 53, "0", None, "1655599932"), op(2, 53, "1", "6", "1655599932"), op(3, 53, "2"),
               op(4, 94, "app1", json.dumps({"chatId": GROUP})), op(5, 95, "app1", "{}"), op(6, 96, "app1"),
               op(7, 97, "app1", "{}"), op(8, 98),
               op(9, 163, sched, GROUP), op(10, 164, sched, GROUP), op(11, 165, "1"), op(12, 166, "1"),
               op(13, 167, "1"), op(14, 168, "1"),
               op(15, 8, PEER), op(16, 30, GROUP, "5", "c"), op(17, 82), op(18, 118, "chat.effect.enabled", "t"),
               op(19, 134, PEER, "[]"), op(20, 135, "BIRTHDAY"), op(21, 49, PEER, "1"),
               op(22, 36, None, None, "10")]
        for o in ops:
            assert o["type"] not in PU.OperationProcessor.HANDLERS or o["type"] in (49, 36), o["type"]
        proc.apply(ops)
        assert c.calls == [] and bg == [] and spawned == []
        assert db.sync_state()["local_revision"] == 22
        for section in ("channels", "chatApps", "announcements", "extendedProfile", "settingUpdates",
                        "contactCalendarEvents", "notificationSettings"):
            assert c.local.section(section) == {}, section


def test_universal_events_run_no_job():
    """The globalEvents / individualEvents answer only stores the jobs and the revisions: no runner,
    no thread pool, no request."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = fsetup(Path(d))
        uen = PU.UniversalEvents(c, db, clock_ms=lambda: 5_000)
        uen.store({3: {1: {11: {1: 11, 2: 0, 3: 0}}, 2: 4}, 4: {1: [131072], 2: 6}})
        assert db.sync_state()["global_revision"] == 4 and db.sync_state()["individual_revision"] == 6
        assert set(db.uen_jobs()) == {"CONFIGURATION", "HOME_NOTIFICATION_ITEM_EXIST"}
        for gone in ("run_due", "execute", "due", "executor", "in_flight"):
            assert not hasattr(uen, gone), gone
        assert c.calls == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all android feature offline tests passed")
