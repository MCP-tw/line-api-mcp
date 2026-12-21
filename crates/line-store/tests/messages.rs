mod common;

use common::{temp_store, GROUP, ME, OTHER, PEER};
use line_store::{chat_id_of, message_reactions, preview, Reaction, StickerUsage, SyncProgress};
use serde_json::{json, Value};

fn msg(id: &str, from: &str, to: &str, t: i64) -> Value {
    json!({"id": id, "from": from, "to": to, "createdTime": t, "contentType": 0, "text": format!("m{id}"),
           "contentMetadata": {}})
}

#[test]
fn helpers() {
    assert_eq!(
        chat_id_of(&json!({"from": PEER, "to": ME}), ME).as_deref(),
        Some(PEER)
    );
    assert_eq!(
        chat_id_of(&json!({"from": ME, "to": PEER}), ME).as_deref(),
        Some(PEER)
    );
    assert_eq!(
        chat_id_of(&json!({"from": PEER, "to": GROUP}), ME).as_deref(),
        Some(GROUP)
    );
    assert_eq!(chat_id_of(&json!({"from": PEER}), ME), None);
    assert_eq!(preview(&json!({"text": "hi"})), "hi");
    assert_eq!(
        preview(&json!({"text": "", "contentType": "7"})),
        "[type 7]"
    );
}

#[test]
fn reactions_from_message() {
    let m = json!({"reactions": [
        {"1": PEER, "2": 10, "3": {"1": 3}},
        {"fromUserMid": OTHER, "atMillis": 20, "reactionType": {"paidReactionType": {"1": "p", "2": "e", "3": 9, "4": 2}}},
        {"1": ME, "2": 30, "3": {}},
        {"_1": OTHER, "_2": 40, "_3": {"_1": 2}}
    ]});
    let r = message_reactions(&m).unwrap();
    assert_eq!(r.len(), 3);
    assert_eq!(
        (
            r[2].member_id.as_str(),
            r[2].reaction_time_millis,
            r[2].reaction_type.as_str()
        ),
        (OTHER, 40, "nice")
    );
    assert_eq!(
        (r[0].member_id.as_str(), r[0].reaction_type.as_str()),
        (PEER, "love")
    );
    assert_eq!(
        r[1].custom_reaction.as_deref(),
        Some(
            r#"{"paidReactionType":{"productId":"p","emojiId":"e","resourceType":1,"version":2}}"#
        )
    );
    assert!(
        message_reactions(&json!({"reactions": [{"1": PEER, "2": 1, "3": {"1": 99}}]})).is_err()
    );
}

#[test]
fn add_message_counts_and_last() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    assert!(db
        .add_message(PEER, &msg("77", ME, PEER, 1_700_000_000_000), false, true)
        .unwrap());
    assert!(!db
        .add_message(PEER, &msg("77", ME, PEER, 1_700_000_000_000), false, true)
        .unwrap());
    assert!(!db
        .add_message(PEER, &json!({"from": PEER}), true, true)
        .unwrap());
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!((chat.message_count, chat.chat_type), (0, Some(1)));
    assert_eq!(chat.last_message.as_deref(), Some("m77"));
    assert!(db
        .add_message(PEER, &msg("78", PEER, ME, 1_600_000_000_000), true, true)
        .unwrap());
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!(
        (chat.message_count, chat.last_message_id.as_deref()),
        (1, Some("77"))
    );
    assert_eq!(db.message("77").unwrap().unwrap()["text"], "m77");
    assert!(store.messages(OTHER).message("77").unwrap().is_none());
    db.clear_unread(PEER, Some("78")).unwrap();
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!(
        (chat.read_message_count, chat.read_up.as_deref()),
        (1, Some("78"))
    );
}

#[test]
fn messages_paging_and_reactions() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    for (i, t) in [(1, 100), (2, 200), (3, 200), (4, 300)] {
        db.add_message(GROUP, &msg(&i.to_string(), PEER, GROUP, t), true, true)
            .unwrap();
    }
    let ids = |v: Vec<Value>| {
        v.iter()
            .map(|m| m["id"].as_str().unwrap().to_string())
            .collect::<Vec<_>>()
    };
    assert_eq!(
        ids(db.messages(GROUP, 50, None).unwrap()),
        ["4", "3", "2", "1"]
    );
    assert_eq!(
        ids(db.messages(GROUP, 2, Some((200, "3"))).unwrap()),
        ["2", "1"]
    );
    let r = Reaction {
        member_id: OTHER.into(),
        reaction_time_millis: 5,
        reaction_type: "nice".into(),
        custom_reaction: None,
    };
    db.put_reaction(2, GROUP, &r).unwrap();
    let shown = db.messages(GROUP, 50, None).unwrap();
    assert_eq!(shown[2]["_reactions"][0]["reaction_type"], "nice");
    assert!(shown[0].get("_reactions").is_none());
    assert_eq!(db.reactions("2").unwrap(), [r]);
    assert_eq!(db.delete_reaction(2, OTHER).unwrap(), 1);
    assert!(db.reactions("x").unwrap().is_empty());
    let mut with_reaction = msg("2", PEER, GROUP, 200);
    with_reaction["reactions"] = json!([{"1": PEER, "2": 9, "3": {"1": 2}}]);
    assert!(!db.add_message(GROUP, &with_reaction, true, true).unwrap());
    assert_eq!(db.reactions("2").unwrap()[0].reaction_type, "nice");
    assert_eq!(db.latest_server_id(GROUP).unwrap(), 4);
}

#[test]
fn write_synced_chat_counts_unread_after_last_seen() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    for (i, from) in [(1, PEER), (2, ME), (3, PEER), (4, PEER)] {
        db.add_message(
            GROUP,
            &msg(&i.to_string(), from, GROUP, i * 10),
            false,
            true,
        )
        .unwrap();
    }
    db.write_synced_chat(GROUP, 3, 2, Some(25), true).unwrap();
    let chat = db.chat(GROUP).unwrap().unwrap();
    assert_eq!((chat.message_count, chat.read_message_count), (4, 2));
    assert_eq!(
        (
            chat.read_up.as_deref(),
            chat.is_archived,
            chat.last_created_time
        ),
        (Some("2"), true, Some(40))
    );
    assert_eq!(chat.last_message_id.as_deref(), Some("4"));
    assert!(db.set_archived(GROUP, false).unwrap());
    assert!(!db.set_archived(GROUP, false).unwrap());
}

#[test]
fn unsend_updates_chat() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    db.add_message(PEER, &msg("1", PEER, ME, 10), true, true)
        .unwrap();
    db.add_message(PEER, &msg("2", PEER, ME, 20), true, true)
        .unwrap();
    let old = db.unsend_message("2", "UNSENT").unwrap().unwrap();
    assert_eq!(old["text"], "m2");
    let stored = db.message("2").unwrap().unwrap();
    assert_eq!(
        (
            stored.get("text"),
            &stored["_unsent"],
            &stored["contentMetadata"]
        ),
        (None, &json!("UNSENT"), &json!({}))
    );
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!(
        (chat.message_count, chat.last_message_id.as_deref()),
        (1, Some("1"))
    );
    assert!(db.unsend_message("2", "UNSENT").unwrap().is_none());
    assert!(db.message_by_id(PEER, "2").unwrap().is_none());
    db.unsend_message("1", "UNSENT_SILENT").unwrap();
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!(
        (chat.message_count, chat.last_message.as_deref()),
        (0, None)
    );
}

#[test]
fn replace_with_failed_moves_read_up() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    db.add_message(PEER, &msg("1", PEER, ME, 10), false, true)
        .unwrap();
    db.add_message(PEER, &msg("2", PEER, ME, 20), false, true)
        .unwrap();
    db.clear_unread(PEER, Some("2")).unwrap();
    let copy = json!({"id": "copy", "text": "m2"});
    assert!(db
        .replace_with_failed("2", "local-1", &copy, &json!({"a": "b"}), 30)
        .unwrap());
    assert!(!db
        .replace_with_failed("2", "local-2", &copy, &json!({}), 30)
        .unwrap());
    let chat = db.chat(PEER).unwrap().unwrap();
    assert_eq!(
        (chat.read_up.as_deref(), chat.last_message_id.as_deref()),
        (Some("1"), Some("1"))
    );
    let row = db.row("local-1").unwrap().unwrap();
    assert_eq!(
        (
            row.status.as_deref(),
            row.from_mid.as_deref(),
            row.created_time
        ),
        (Some("FAILED"), Some(ME), Some(30))
    );
    assert_eq!(row.message, copy);
}

#[test]
fn replace_and_parameters() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    db.add_message(PEER, &msg("1", PEER, ME, 10), false, true)
        .unwrap();
    let mut m = msg("1", PEER, ME, 10);
    m["text"] = json!("edited");
    assert!(db.replace_message("1", &m, true).unwrap());
    assert!(!db.replace_message("9", &m, false).unwrap());
    assert_eq!(
        db.chat(PEER).unwrap().unwrap().last_message.as_deref(),
        Some("edited")
    );
    assert!(db
        .set_parameter("1", "video_thumbnail_server_operation_revision", "5")
        .unwrap());
    assert!(!db.set_parameter("9", "k", "v").unwrap());
    assert_eq!(
        db.row("1").unwrap().unwrap().parameter.as_deref(),
        Some(r#"{"video_thumbnail_server_operation_revision":"5"}"#)
    );
}

#[test]
fn frequent_stickers() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    let chat = "U2222222222222222222222222222222";
    let mut n = 0;
    let mut add = |pkg: &str, sid: &str, who: &str, t: i64, ct: i64| {
        n += 1;
        let m = json!({"id": n.to_string(), "from": who, "contentType": ct, "createdTime": t,
                       "contentMetadata": {"STKPKGID": pkg, "STKID": sid}});
        db.add_message(chat, &m, false, true).unwrap();
        n
    };
    for t in [1, 2, 3] {
        add("1070", "10", ME, t * 1000, 7);
    }
    add("1070", "20", ME, 9000, 7);
    add("2", "30", ME, 5000, 7);
    add("2", "30", ME, 4000, 7);
    add("2", "99", "u1", 1000, 7);
    add("2", "98", ME, 1000, 1);
    let last = add("2", "97", ME, 7000, 7);
    db.unsend_message(&last.to_string(), "UNSENT").unwrap();
    let usage = |p: &str, s: &str, count, last_used_ms| StickerUsage {
        package_id: p.into(),
        sticker_id: s.into(),
        count,
        last_used_ms,
    };
    assert_eq!(
        db.own_sticker_usage(10, None).unwrap(),
        [
            usage("1070", "10", 3, 3000),
            usage("2", "30", 2, 5000),
            usage("1070", "20", 1, 9000)
        ]
    );
    assert_eq!(
        db.own_sticker_usage(1, None).unwrap(),
        [usage("1070", "10", 3, 3000)]
    );
    assert_eq!(
        db.own_sticker_usage(10, Some(4500)).unwrap(),
        [usage("1070", "20", 1, 9000), usage("2", "30", 1, 5000)]
    );
}

#[test]
fn new_messages_after_rowid() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    assert_eq!(db.last_rowid().unwrap(), 0);
    db.add_message(PEER, &msg("1", PEER, ME, 10), true, true)
        .unwrap();
    let cursor = db.last_rowid().unwrap();
    db.add_message(PEER, &msg("2", PEER, ME, 20), true, true)
        .unwrap();
    db.add_message(GROUP, &msg("3", PEER, GROUP, 30), true, true)
        .unwrap();
    store
        .messages(OTHER)
        .add_message(PEER, &msg("4", PEER, OTHER, 40), true, true)
        .unwrap();
    let (last, rows) = db.new_messages(cursor, None).unwrap();
    assert_eq!(last, 4);
    assert_eq!(
        rows.iter()
            .map(|(c, m)| (c.as_str(), m["id"].as_str().unwrap()))
            .collect::<Vec<_>>(),
        [(PEER, "2"), (GROUP, "3")]
    );
    let (_, rows) = db.new_messages(cursor, Some(&[GROUP.to_string()])).unwrap();
    assert_eq!(rows.len(), 1);
    assert!(db.new_messages(cursor, Some(&[])).unwrap().1.is_empty());
    assert!(db.new_messages(last, None).unwrap().1.is_empty());
}

#[test]
fn deleting_history() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    db.add_message(PEER, &msg("1", PEER, ME, 10), true, true)
        .unwrap();
    db.add_message(GROUP, &msg("2", PEER, GROUP, 20), true, true)
        .unwrap();
    db.add_message(GROUP, &msg("3", PEER, GROUP, 30), true, true)
        .unwrap();
    assert_eq!(db.clear_chat_history(GROUP).unwrap(), 2);
    let chat = db.chat(GROUP).unwrap().unwrap();
    assert_eq!((chat.message_count, chat.last_message), (0, None));
    assert_eq!(db.delete_chat(PEER).unwrap(), 2);
    assert!(db.chat(PEER).unwrap().is_none());
    assert!(db.create_chat_if_missing(PEER, Some(55)).unwrap());
    assert!(!db.create_chat_if_missing(PEER, Some(66)).unwrap());
    assert_eq!(db.chat(PEER).unwrap().unwrap().last_created_time, Some(55));
    db.add_message(PEER, &msg("4", PEER, ME, 70), true, true)
        .unwrap();
    assert_eq!(db.remove_all_messages().unwrap(), 1);
    assert_eq!(db.chats().unwrap().len(), 2);
    assert!(db.forget().unwrap());
    assert!(db.chat_ids().unwrap().is_empty());
    assert!(!db.forget().unwrap());
}

#[test]
fn sync_state_and_full_sync() {
    let (_dir, store) = temp_store();
    let db = store.messages(ME);
    assert_eq!(db.sync_state().unwrap(), Default::default());
    db.update_sync_state(|s| {
        s.local_revision = 9;
        s.initial_full_sync_prepared = true;
        s.last_partial_full_syncs.insert(3, 100);
    })
    .unwrap();
    db.update_sync_state(|s| s.global_revision = 4).unwrap();
    let s = db.sync_state().unwrap();
    assert_eq!(
        (
            s.local_revision,
            s.global_revision,
            s.initial_full_sync_prepared
        ),
        (9, 4, true)
    );
    assert_eq!(s.last_partial_full_syncs.get(&3), Some(&100));
    assert!(db.full_sync().unwrap().is_none());
    db.save_full_sync(12, &[1, 2], &["profile".into(), "contact".into()], None)
        .unwrap();
    let f = db.full_sync().unwrap().unwrap();
    assert_eq!(
        (f.next_local_revision, f.trigger_reasons.as_slice()),
        (12, &[1, 2][..])
    );
    assert_eq!(
        f.progress["contact"],
        SyncProgress {
            retry: 0,
            api: true
        }
    );
    assert!(f.requested_at > 0);
    db.put_uen_job("global", 5).unwrap();
    db.put_uen_job("global", 6).unwrap();
    assert_eq!(
        db.uen_jobs().unwrap().into_iter().collect::<Vec<_>>(),
        [("global".to_string(), 6)]
    );
}
