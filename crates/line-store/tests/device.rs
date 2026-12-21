mod common;

use common::temp_store;

#[test]
fn android_id_is_generated_once() {
    let (_dir, store) = temp_store();
    let id = store.device().android_id().unwrap();
    assert_eq!(id.len(), 16);
    assert!(id
        .chars()
        .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
    assert_eq!(store.device().android_id().unwrap(), id);
}

#[test]
fn retry_notify_flag() {
    let (_dir, store) = temp_store();
    let d = store.device();
    assert!(!d.retry_notify_registration_complete().unwrap());
    d.set_retry_notify_registration_complete(true).unwrap();
    assert!(d.retry_notify_registration_complete().unwrap());
    d.set_retry_notify_registration_complete(false).unwrap();
    assert!(!d.retry_notify_registration_complete().unwrap());
}

#[test]
fn certificate() {
    let (_dir, store) = temp_store();
    let d = store.device();
    assert_eq!(d.certificate().unwrap(), None);
    assert!(d.set_certificate(Some("CERT")).unwrap());
    assert_eq!(d.certificate().unwrap().as_deref(), Some("CERT"));
    assert!(d.set_certificate(None).unwrap());
    assert!(!d.set_certificate(None).unwrap());
}
