#[allow(dead_code)]
mod push_replay;

#[test]
fn full_sync_matches_python() {
    push_replay::replay(include_str!("../../../fixtures/android_push_fullsync.json"));
}
