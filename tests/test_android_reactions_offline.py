"""LINE for Android reactions (src/android/push.py, local_db.py): SEND_REACTION 139 (kk8.n4),
NOTIFIED_SEND_REACTION 140 (kk8.l2), the reactions table (me8.b1 / me8.a1 / ke8.y2), the message
reactions written with every stored message (ke8.i2.c → ke8.z2.a) and the deletes that go with
unsend / chat removal / remove-all (kk8.c1, ke8.r2.b, ke8.z.f). Offline, no request."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.android import push as PU  # noqa: E402
from src.android.local_db import message_reactions, paid_reaction_json  # noqa: E402
from test_android_ops_offline import ME, PEER, m, op, setup  # noqa: E402

PEER2 = "u" + "b" * 32


def _raises(exc, fn, *a):
    try:
        fn(*a)
    except exc as e:
        return e
    raise AssertionError(f"{exc.__name__} not raised")


def test_reaction_ops_store_and_remove():
    """139: reactor = me; 140: reactor = param3; predefinedReactionType 2..7 → nice … omg; any
    other "curr" → custom_reaction = curr's org.json toString(), reaction_type ""; no "curr" →
    the reactor's row is deleted. Time = the op's createdTime; chat = JSON chatMid."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        db.add_message(PEER, m("100", PEER, ME, "hi", 10), count_unread=True)
        j = json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": 3}})
        ev = proc.apply([op(1, 139, "100", j, created=111)])
        assert ev[0]["reaction"] == "love" and ev[0]["member"] == ME
        paid = {"paidReactionType": {"productId": "p/1", "emojiId": "e1", "resourceType": 2, "version": 1.0}}
        proc.apply([op(2, 140, "100", json.dumps({"chatMid": PEER, "curr": paid}), PEER, created=222)])
        rows = db.reactions("100")
        assert [r["member_id"] for r in rows] == [PEER, ME]             # reaction_time_millis DESC
        assert rows[1] == {"member_id": ME, "chat_id": PEER, "reaction_time_millis": 111,
                           "reaction_type": "love", "custom_reaction": None}
        assert rows[0]["reaction_type"] == "" and rows[0]["custom_reaction"] == (
            '{"paidReactionType":{"productId":"p\\/1","emojiId":"e1","resourceType":2,"version":1}}')
        # the same reactor again: REPLACE, custom_reaction back to NULL
        proc.apply([op(3, 140, "100", json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": 7}}),
                       PEER, created=333)])
        assert db.reactions("100")[0]["reaction_type"] == "omg" and db.reactions("100")[0]["custom_reaction"] is None
        # no "curr": removal of that reactor only
        proc.apply([op(4, 139, "100", json.dumps({"chatMid": PEER}))])
        assert [r["member_id"] for r in db.reactions("100")] == [PEER]
        assert db.messages(PEER)[0]["_reactions"][0]["reaction_type"] == "omg"
        assert c.calls == [] and db.sync_state()["local_revision"] == 4


def test_reaction_op_errors():
    """ok8.b null (no chatMid / not JSON / empty) or param1 not a long or 140 without param3 → the
    handler throws (hs8.i.a); message id 0 / -1 → nothing (ne8.b$a.a)."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        ok = json.dumps({"chatMid": PEER, "curr": {"predefinedReactionType": 2}})
        for bad in (op(1, 139, "100", "{}"), op(1, 139, "100", "x"), op(1, 139, "100", ""),
                    op(1, 139, "abc", ok), op(1, 140, "100", ok)):
            _raises(ValueError, proc.handle, bad)
        assert proc.handle(op(1, 139, "0", ok)) is None and proc.handle(op(1, 139, "-1", ok)) is None
        assert db.reactions("0") == [] and db.reactions("100") == []


def test_message_reactions_and_deletes():
    """Message 27 reactions replace the stored ones whenever the message is stored (also when it was
    already stored); unsend (kk8.c1), chat history removal (r2.b) and remove-all (z.f) delete them."""
    with tempfile.TemporaryDirectory() as d:
        c, db, proc, _ = setup(Path(d))
        msg = {**m("200", PEER, ME, "x", 10), "reactions": [
            {1: PEER2, 2: 50, 3: {1: 4}},
            {1: PEER, 2: 60, 3: {2: {1: "prod", 2: "emo", 3: 9, 4: 3}}},
            {1: ME, 2: 70, 3: {}}]}
        assert message_reactions(msg) == [(PEER2, 50, "fun", None),
                                          (PEER, 60, "", paid_reaction_json("prod", "emo", 1, 3))]
        db.add_message(PEER, msg, count_unread=True)
        assert [r["reaction_type"] for r in db.reactions("200")] == ["", "fun"]
        db.add_message(PEER, {**msg, "reactions": []}, count_unread=True)      # stored again: replaced
        assert db.reactions("200") == []
        db.add_message(PEER, msg, count_unread=False)
        db.unsend_message("200", "UNSENT")
        assert db.reactions("200") == []
        db.add_message(PEER, {**m("201", PEER, ME, "y", 11), "reactions": [{1: PEER, 2: 1, 3: {1: 2}}]},
                       count_unread=True)
        db.clear_chat_history(PEER)
        assert db.reactions("201") == []
        db.add_message(PEER, {**m("202", PEER, ME, "z", 12), "reactions": [{1: PEER, 2: 1, 3: {1: 2}}]},
                       count_unread=True)
        db.remove_all_messages()
        assert db.reactions("202") == []


def test_org_json():
    assert PU.org_json({"a": "x/y \n\"", "b": [1, 2.5, 3.0, True, None]}) == \
        '{"a":"x\\/y\\u2028\\n\\"","b":[1,2.5,3,true,null]}'
    assert PU.org_json_opt_int({"k": "5"}, "k") == 5 and PU.org_json_opt_int({"k": True}, "k") == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all android reaction offline tests passed")
