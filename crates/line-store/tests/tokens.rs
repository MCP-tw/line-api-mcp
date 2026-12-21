mod common;

use common::{temp_store, ME};
use line_store::Tokens;
use serde_json::{json, Map, Value};

fn v3(pairs: &[(&str, Value)]) -> Map<String, Value> {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), v.clone()))
        .collect()
}

#[test]
fn save_token_v3_merges() {
    let (_dir, store) = temp_store();
    assert!(store.tokens().unwrap().is_none());
    store
        .save_tokens(&Tokens {
            auth_token: Some("OLD".into()),
            refresh_token: Some("RT1".into()),
            mid: Some(ME.into()),
            login_at: Some(1.5),
            ..Default::default()
        })
        .unwrap();
    let t = store
        .save_token_v3(
            &v3(&[
                ("accessToken", json!("NEW")),
                ("durationUntilRefreshInSec", json!("604800")),
            ]),
            None,
        )
        .unwrap();
    assert_eq!(
        (t.auth_token.as_deref(), t.refresh_token.as_deref()),
        (Some("NEW"), Some("RT1"))
    );
    assert_eq!(t.mid.as_deref(), Some(ME));
    assert_eq!(t.login_at, Some(1.5));
    assert!(t.saved_at.unwrap() > 1_700_000_000);
    let t = store
        .save_token_v3(&v3(&[("refreshToken", json!("RT2"))]), Some("unew"))
        .unwrap();
    assert_eq!(t.token_v3.get("accessToken"), Some(&json!("NEW")));
    assert_eq!(
        t.token_v3.get("durationUntilRefreshInSec"),
        Some(&json!("604800"))
    );
    assert_eq!(
        (t.refresh_token.as_deref(), t.mid.as_deref()),
        (Some("RT2"), Some("unew"))
    );
    assert_eq!(store.tokens().unwrap().unwrap(), t);
}

#[test]
fn generation_tracks_every_write() {
    let (_dir, store) = temp_store();
    assert_eq!(store.token_generation().unwrap(), 0);
    let a = store
        .save_token_v3(&v3(&[("accessToken", json!("A"))]), Some(ME))
        .unwrap();
    let b = store
        .save_token_v3(&v3(&[("accessToken", json!("B"))]), None)
        .unwrap();
    assert_eq!((a.generation, b.generation), (1, 2));
    assert_eq!(store.token_generation().unwrap(), 2);
    assert!(store.clear_tokens().unwrap());
    assert!(!store.clear_tokens().unwrap());
    assert_eq!(store.token_generation().unwrap(), 0);
}
