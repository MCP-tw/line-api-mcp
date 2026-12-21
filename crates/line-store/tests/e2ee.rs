mod common;

use common::{temp_store, ME, PEER};
use line_store::KeyPair;

fn key(key_id: i64, byte: u8) -> KeyPair {
    KeyPair {
        key_id,
        version: 1,
        public_key: vec![byte; 32],
        private_key: vec![byte ^ 0xff; 32],
        created_time: 5,
    }
}

#[test]
fn keys_per_mid() {
    let (_dir, store) = temp_store();
    let keys = store.e2ee_keys(ME);
    keys.save(&[key(11, 1), key(3, 2)]).unwrap();
    keys.save(&[key(11, 9)]).unwrap();
    assert_eq!(keys.all().unwrap(), [key(3, 2), key(11, 9)]);
    assert_eq!(keys.get(11).unwrap(), Some(key(11, 9)));
    assert_eq!(keys.get(4).unwrap(), None);
    assert!(store.e2ee_keys(PEER).all().unwrap().is_empty());
    assert!(keys.forget().unwrap());
    assert!(!keys.forget().unwrap());
}
