mod common;

use common::{temp_store, GROUP, ME, PEER};
use serde_json::json;

#[test]
fn sections_per_mid() {
    let (_dir, store) = temp_store();
    let local = store.local(ME);
    local
        .put(
            "contacts",
            PEER,
            Some(&json!({"mid": PEER, "displayName": "ubbb"})),
        )
        .unwrap();
    local
        .put_many(
            "groups",
            [(GROUP, &json!({"chatMid": GROUP, "chatName": "G"}))],
        )
        .unwrap();
    assert_eq!(
        local.section("contacts").unwrap()[PEER]["displayName"],
        "ubbb"
    );
    assert_eq!(
        local.get("groups", GROUP).unwrap().unwrap()["chatName"],
        "G"
    );
    assert!(store.local(PEER).section("contacts").unwrap().is_empty());
    local.put("contacts", PEER, None).unwrap();
    local.put("contacts", "missing", None).unwrap();
    assert!(local.section("contacts").unwrap().is_empty());
    local.put("e2ee", "groupKeys", Some(&json!({}))).unwrap();
    assert_eq!(local.get("e2ee", "groupKeys").unwrap(), Some(json!({})));
}

#[test]
fn section_keeps_insertion_order_on_update() {
    let (_dir, store) = temp_store();
    let local = store.local(ME);
    for k in ["b", "a", "c"] {
        local.put("s", k, Some(&json!(k))).unwrap();
    }
    local.put("s", "b", Some(&json!("B"))).unwrap();
    let keys: Vec<_> = local.section("s").unwrap().keys().cloned().collect();
    assert_eq!(keys, ["b", "a", "c"]);
}

#[test]
fn read_ranges_once_synced() {
    let (_dir, store) = temp_store();
    let local = store.local(ME);
    assert!(local.read_ranges(PEER).unwrap().is_none());
    let ranges = json!({PEER: [{"startMessageId": "1", "endMessageId": "100"}]});
    local.save_read_ranges(PEER, &ranges).unwrap();
    let r = local.read_ranges(PEER).unwrap().unwrap();
    assert!(r.synced_at > 0);
    assert_eq!(r.ranges, ranges);
    local
        .put(
            "readRanges",
            GROUP,
            Some(&json!({"syncedAt": 0, "ranges": {}})),
        )
        .unwrap();
    assert!(local.read_ranges(GROUP).unwrap().is_none());
}

#[test]
fn profile() {
    let (_dir, store) = temp_store();
    let local = store.local(ME);
    assert!(local.profile().unwrap().is_none());
    local.save_profile(json!({}).as_object().unwrap()).unwrap();
    assert!(local.profile().unwrap().is_none());
    local
        .save_profile(json!({"mid": ME, "displayName": "Me"}).as_object().unwrap())
        .unwrap();
    assert_eq!(local.profile().unwrap().unwrap()["displayName"], "Me");
    assert!(local.section("contacts").unwrap().is_empty());
    assert!(local.forget().unwrap());
    assert!(local.profile().unwrap().is_none());
}
