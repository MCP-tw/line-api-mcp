use line_android::{
    build_push_request, AndroidConfig, AndroidTabletDevice, PushStreamConfig, SqliteStore,
};
use line_core::{Message, MessageStore};

#[test]
fn embedded_sqlite_store_full_crud_and_persistence() {
    let dir = std::env::temp_dir().join("line_android_rusqlite_test");
    let _ = std::fs::remove_dir_all(&dir);
    let db_path = dir.join("android_local.db");

    {
        let db = SqliteStore::open(&db_path).unwrap();
        let m1 = Message {
            id: "100".to_string(),
            from_mid: "uPEER".to_string(),
            to_mid: "uME".to_string(),
            text: Some("hello sqlite".to_string()),
            created_time: 1000,
            ..Default::default()
        };
        db.add_message("uPEER", m1, true).unwrap();
        let m2 = Message {
            id: "101".to_string(),
            from_mid: "uPEER".to_string(),
            to_mid: "uME".to_string(),
            text: Some("second".to_string()),
            created_time: 2000,
            ..Default::default()
        };
        db.add_message("uPEER", m2, true).unwrap();

        let chat = db.chat("uPEER").unwrap().unwrap();
        assert_eq!(chat.message_count, 2);
        assert_eq!(chat.read_message_count, 0);

        let msgs = db.messages("uPEER", 10, None).unwrap();
        assert_eq!(msgs.len(), 2);
        assert_eq!(msgs[0].id, "101");

        let older = db.messages("uPEER", 10, Some((2000, "101"))).unwrap();
        assert_eq!(older.len(), 1);
        assert_eq!(older[0].id, "100");

        db.edit_message("uPEER", "100", "edited").unwrap();
        assert_eq!(
            db.messages("uPEER", 10, Some((2000, "101"))).unwrap()[0]
                .text
                .as_deref(),
            Some("edited")
        );

        db.mark_read("uPEER", "101").unwrap();
        let chat_after = db.chat("uPEER").unwrap().unwrap();
        assert_eq!(chat_after.read_message_count, 2);
        assert_eq!(chat_after.read_up.as_deref(), Some("101"));

        db.put_reaction(101, "uME", "uPEER", "nice", 3000).unwrap();
        assert_eq!(db.reactions(101).unwrap().len(), 1);
        db.delete_reaction(101, "uME").unwrap();
        assert!(db.reactions(101).unwrap().is_empty());

        db.set_local_revision(42).unwrap();
        db.mark_unsent("uPEER", "101").unwrap();
        db.hide_chat("uPEER").unwrap();
    }

    let reopened = SqliteStore::open(&db_path).unwrap();
    assert_eq!(reopened.local_revision().unwrap(), 42);
    assert!(reopened.chat("uPEER").unwrap().unwrap().is_archived);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn h2_push_request_builder_matches_android_spec() {
    let dev = AndroidTabletDevice::new(AndroidConfig::default());
    let cfg = PushStreamConfig::new("legy.line-apps.com", "tok-123", dev);
    let req = build_push_request(&cfg).unwrap();
    assert_eq!(req.method(), "POST");
    assert_eq!(req.uri().to_string(), "https://legy.line-apps.com/PUSH/1/subs?m=932");
    assert_eq!(req.headers()["content-type"], "application/octet-stream");
    assert_eq!(req.headers()["x-line-access"], "tok-123");
    assert_eq!(req.headers()["x-lpv"], "1");
}
