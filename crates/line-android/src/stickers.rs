use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::sync::Mutex;

pub fn sticker_cdn_url(sticker_id: &str, animated: bool) -> String {
    if animated {
        format!("https://stickershop.line-scdn.net/stickershop/v1/sticker/{sticker_id}/ANDROID/sticker_animation@2x.png")
    } else {
        format!("https://stickershop.line-scdn.net/stickershop/v1/sticker/{sticker_id}/ANDROID/sticker@2x.png")
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct StickerInfo {
    pub package_id: String,
    pub sticker_id: String,
    pub version: String,
    pub description: Option<String>,
    pub use_count: u64,
    pub last_used_ms: i64,
}

#[derive(Default)]
struct StickerState {
    owned_packages: BTreeMap<String, Vec<String>>,
    stickers: BTreeMap<(String, String), StickerInfo>,
}

#[derive(Default)]
pub struct StickerStore {
    inner: Mutex<StickerState>,
}

impl StickerStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn set_owned_package(&self, package_id: &str, sticker_ids: Vec<String>) {
        let mut s = self.inner.lock().unwrap();
        for sid in &sticker_ids {
            s.stickers
                .entry((package_id.to_string(), sid.clone()))
                .or_insert_with(|| StickerInfo {
                    package_id: package_id.to_string(),
                    sticker_id: sid.clone(),
                    version: "1".to_string(),
                    description: None,
                    use_count: 0,
                    last_used_ms: 0,
                });
        }
        s.owned_packages.insert(package_id.to_string(), sticker_ids);
    }

    pub fn record_use(&self, package_id: &str, sticker_id: &str, now_ms: i64) {
        let mut s = self.inner.lock().unwrap();
        let entry = s
            .stickers
            .entry((package_id.to_string(), sticker_id.to_string()))
            .or_insert_with(|| StickerInfo {
                package_id: package_id.to_string(),
                sticker_id: sticker_id.to_string(),
                version: "1".to_string(),
                description: None,
                use_count: 0,
                last_used_ms: 0,
            });
        entry.use_count += 1;
        entry.last_used_ms = now_ms;
    }

    pub fn describe(&self, package_id: &str, sticker_id: &str, description: &str) -> Value {
        let mut s = self.inner.lock().unwrap();
        let entry = s
            .stickers
            .entry((package_id.to_string(), sticker_id.to_string()))
            .or_insert_with(|| StickerInfo {
                package_id: package_id.to_string(),
                sticker_id: sticker_id.to_string(),
                version: "1".to_string(),
                description: None,
                use_count: 0,
                last_used_ms: 0,
            });
        entry.description = Some(description.to_string());
        json!({
            "package_id": package_id,
            "sticker_id": sticker_id,
            "description": description,
        })
    }

    pub fn list_owned_packages(&self) -> Vec<String> {
        self.inner.lock().unwrap().owned_packages.keys().cloned().collect()
    }

    pub fn list_package_stickers(&self, package_id: &str) -> Vec<StickerInfo> {
        let s = self.inner.lock().unwrap();
        let Some(ids) = s.owned_packages.get(package_id) else {
            return Vec::new();
        };
        ids.iter()
            .filter_map(|sid| s.stickers.get(&(package_id.to_string(), sid.clone())).cloned())
            .collect()
    }

    pub fn list_frequent(&self, limit: usize, min_time_ms: Option<i64>) -> Vec<StickerInfo> {
        let s = self.inner.lock().unwrap();
        let mut items: Vec<StickerInfo> = s
            .stickers
            .values()
            .filter(|st| {
                st.use_count > 0
                    && match min_time_ms {
                        Some(min) => st.last_used_ms >= min,
                        None => true,
                    }
            })
            .cloned()
            .collect();
        items.sort_by(|a, b| b.use_count.cmp(&a.use_count).then_with(|| b.last_used_ms.cmp(&a.last_used_ms)));
        items.truncate(limit);
        items
    }
}
