mod common;

use common::{db_path, temp_store, KEY};
use line_store::{Package, Store, MAX_DESCRIPTION};

fn pkg(id: &str, name: &str) -> Package {
    Package {
        package_id: id.into(),
        name: Some(name.into()),
        ..Default::default()
    }
}

#[test]
fn descriptions_shared_between_processes() {
    let (dir, store) = temp_store();
    let s = store.stickers();
    assert_eq!(
        s.describe("1070", "17839", "  熊大  鞠躬\n謝謝 ").unwrap(),
        "熊大 鞠躬 謝謝"
    );
    assert!(s.describe("1070", "1", " \n ").is_err());
    let other = Store::open_with_key(db_path(dir.path()), &KEY).unwrap();
    other
        .stickers()
        .describe("1070", "17839", &"x".repeat(500))
        .unwrap();
    let all = s.descriptions().unwrap();
    assert_eq!(
        all[&("1070".to_string(), "17839".to_string())]
            .chars()
            .count(),
        MAX_DESCRIPTION
    );
    assert_eq!(all.len(), 1);
    assert!(s.description("1070", "1").unwrap().is_none());
}

#[test]
fn images() {
    let (_dir, store) = temp_store();
    let s = store.stickers();
    assert!(s.image("1070", "10").unwrap().is_none());
    s.describe("1070", "10", "bear").unwrap();
    assert!(s.image("1070", "10").unwrap().is_none());
    s.save_image("1070", "10", b"PNG", ".png").unwrap();
    let img = s.image("1070", "10").unwrap().unwrap();
    assert_eq!(
        (img.data.as_slice(), img.ext.as_str()),
        (&b"PNG"[..], ".png")
    );
    assert_eq!(
        s.description("1070", "10").unwrap().as_deref(),
        Some("bear")
    );
}

#[test]
fn owned_split_by_owner() {
    let (_dir, store) = temp_store();
    let st = store.stickers();
    st.save_owned("Ua", &[pkg("1", "A"), pkg("2", "B")])
        .unwrap();
    st.save_owned("Ub", &[pkg("2", "B"), pkg("3", "C")])
        .unwrap();
    st.save_package_stickers("1", &["9".into()], None).unwrap();
    st.save_package_stickers("2", &["7".into(), "8".into()], None)
        .unwrap();
    let ids = |o: &str| {
        st.owned(o)
            .unwrap()
            .into_iter()
            .map(|p| p.package_id)
            .collect::<Vec<_>>()
    };
    assert_eq!(ids("Ua"), ["1", "2"]);
    assert_eq!(ids("Ub"), ["2", "3"]);
    st.save_owned("Ub", &[pkg("3", "C")]).unwrap();
    assert_eq!(ids("Ua"), ["1", "2"]);
    assert_eq!(st.package_stickers("2").unwrap(), ["7", "8"]);
    assert_eq!(st.package_stickers("1").unwrap(), ["9"]);
    st.save_owned("Ua", &[]).unwrap();
    assert!(
        st.package_stickers("2").unwrap().is_empty()
            && st.package_stickers("1").unwrap().is_empty()
    );
}

#[test]
fn package_name_filled_from_meta() {
    let (_dir, store) = temp_store();
    let st = store.stickers();
    st.save_owned(
        "Ua",
        &[Package {
            package_id: "5".into(),
            version: Some(3),
            ..Default::default()
        }],
    )
    .unwrap();
    st.save_package_stickers("5", &["1".into()], Some("Cats"))
        .unwrap();
    let p = st.package("Ua", "5").unwrap().unwrap();
    assert_eq!(
        (p.name.as_deref(), p.version, p.hash.as_str()),
        (Some("Cats"), Some(3), "")
    );
    assert!(p.fetched_at.is_some());
    st.save_package_stickers("5", &["1".into()], Some("Dogs"))
        .unwrap();
    assert_eq!(
        st.package("Ua", "5").unwrap().unwrap().name.as_deref(),
        Some("Cats")
    );
    assert!(st.package("Ub", "5").unwrap().is_none());
}
