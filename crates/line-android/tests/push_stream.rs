mod push_replay;

#[test]
fn stream_matches_python() {
    push_replay::replay(include_str!("../../../fixtures/android_push_stream.json"));
}

#[test]
fn check_ends_stream() {
    push_replay::check_ends_stream();
}

#[test]
fn background_disconnects_after_30_seconds() {
    push_replay::background_disconnects_after_30_seconds();
}

#[test]
fn http_and_sync_errors_reconnect() {
    push_replay::http_and_sync_errors_reconnect();
}

#[test]
fn a_push_extends_the_background_connection() {
    push_replay::a_push_extends_the_background_connection();
}
