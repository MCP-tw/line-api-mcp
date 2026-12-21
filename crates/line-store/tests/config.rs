mod common;

use std::collections::BTreeMap;

use common::{temp_store, ME, PEER};
use line_store::{MediaFlow, ObsTable, E2EE_KEY};
use serde_json::{json, Map, Value};

const IMAGE_FLOW: &str = "function.media.message.flow.v2.image";

fn map(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect()
}

fn flow(expires_at: i64) -> MediaFlow {
    MediaFlow {
        image: 2,
        video: 1,
        audio: 1,
        file: 2,
        expires_at,
    }
}

#[test]
fn configurations_merge_on_disk_and_replace_in_memory() {
    let (_dir, store) = temp_store();
    let mut cfg = store.config(ME).unwrap();
    assert!(!cfg.loaded && cfg.current().is_empty());
    assert!(!cfg.apply_configurations(5, &BTreeMap::new()).unwrap());
    assert!(!cfg.loaded);
    assert!(cfg
        .apply_configurations(5, &map(&[("a", "1"), (E2EE_KEY, "Y")]))
        .unwrap());
    assert!(cfg.apply_configurations(6, &map(&[("b", "2")])).unwrap());
    assert_eq!(cfg.current(), &map(&[("b", "2")]));
    assert_eq!((cfg.revision, cfg.loaded), (6, true));
    assert!(!cfg.flag(E2EE_KEY));
    let again = store.config(ME).unwrap();
    assert_eq!(
        again.current(),
        &map(&[("a", "1"), ("b", "2"), (E2EE_KEY, "Y")])
    );
    assert_eq!((again.revision, again.loaded), (0, true));
    assert!(again.flag(E2EE_KEY));
    assert!(store.config(PEER).unwrap().current().is_empty());
}

#[test]
fn set_value_makes_memory_the_stored_map() {
    let (_dir, store) = temp_store();
    let mut cfg = store.config(ME).unwrap();
    cfg.apply_configurations(1, &map(&[("a", "1")])).unwrap();
    cfg.apply_configurations(2, &map(&[("b", "2")])).unwrap();
    cfg.set_enable_e2ee(true).unwrap();
    assert_eq!(
        cfg.current(),
        &map(&[("a", "1"), ("b", "2"), (E2EE_KEY, "Y")])
    );
    cfg.set_enable_e2ee(false).unwrap();
    assert_eq!(cfg.current().get(E2EE_KEY).map(String::as_str), Some("N"));
}

#[test]
fn e2ee_send_needs_both_switches() {
    let (_dir, store) = temp_store();
    let mut cfg = store.config(ME).unwrap();
    assert!(!cfg.e2ee_enable().unwrap());
    cfg.set_e2ee_enable(true).unwrap();
    assert!(!cfg.e2ee_send_enabled().unwrap());
    cfg.set_enable_e2ee(true).unwrap();
    assert!(cfg.e2ee_send_enabled().unwrap());
    cfg.set_e2ee_enable(false).unwrap();
    assert!(!cfg.e2ee_send_enabled().unwrap());
}

#[test]
fn media_flow_expiry_and_flag_change_clears() {
    let (_dir, store) = temp_store();
    let mut cfg = store.config(ME).unwrap();
    cfg.save_media_flow(PEER, &flow(2000)).unwrap();
    assert_eq!(cfg.media_flow(PEER, Some(1999)).unwrap(), Some(flow(2000)));
    assert_eq!(cfg.media_flow(PEER, Some(2000)).unwrap(), None);
    assert_eq!(flow(0).for_content_type(14), Some(2));
    cfg.apply_configurations(1, &map(&[("x", "1")])).unwrap();
    assert!(cfg.media_flow(PEER, Some(0)).unwrap().is_some());
    cfg.apply_configurations(2, &map(&[(IMAGE_FLOW, "Y")]))
        .unwrap();
    assert!(cfg.media_flow(PEER, Some(0)).unwrap().is_none());
    cfg.save_media_flow(PEER, &flow(2000)).unwrap();
    cfg.delete_media_flow(PEER).unwrap();
    assert!(cfg.media_flow(PEER, Some(0)).unwrap().is_none());
}

#[test]
fn obs_cache_needs_a_matching_sample() {
    let (_dir, store) = temp_store();
    let cfg = store.config(ME).unwrap();
    let row = |fh: &str, s: &str| -> Map<String, Value> {
        json!({"file_hash": fh, "sampled_data_hash": s, "obs_id": "o", "chat_type": 0})
            .as_object()
            .unwrap()
            .clone()
    };
    cfg.obs_cache_put(ObsTable::ObsId, &row("f1", "s1"))
        .unwrap();
    assert_eq!(
        cfg.obs_cache_find(ObsTable::ObsId, "s1", "f1").unwrap(),
        Some(row("f1", "s1"))
    );
    assert_eq!(
        cfg.obs_cache_find(ObsTable::ObsId, "s1", "f2").unwrap(),
        None
    );
    assert_eq!(
        cfg.obs_cache_find(ObsTable::ObsId, "s2", "f1").unwrap(),
        None
    );
    assert_eq!(
        cfg.obs_cache_find(ObsTable::Encryption, "s1", "f1")
            .unwrap(),
        None
    );
    cfg.obs_cache_put(ObsTable::ObsId, &row("f2", "s2"))
        .unwrap();
    assert_eq!(
        cfg.obs_cache_find(ObsTable::ObsId, "s1", "f2").unwrap(),
        Some(row("f2", "s2"))
    );
}
