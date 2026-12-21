//! Per-account local JSON state store (`src/android/local_store.py`).

use line_core::{Contact, Group, ReadRanges};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::sync::Mutex;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct LocalData {
    profile: BTreeMap<String, Value>,
    contacts: BTreeMap<String, Contact>,
    groups: BTreeMap<String, Group>,
    read_ranges: BTreeMap<String, ReadRanges>,
    sections: BTreeMap<String, BTreeMap<String, Value>>,
}

#[derive(Default)]
pub struct AndroidLocalStore {
    inner: Mutex<LocalData>,
}

impl AndroidLocalStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn set_profile(&self, profile: BTreeMap<String, Value>) {
        self.inner.lock().unwrap().profile = profile;
    }

    pub fn profile(&self) -> BTreeMap<String, Value> {
        self.inner.lock().unwrap().profile.clone()
    }

    pub fn upsert_contact(&self, contact: Contact) {
        self.inner
            .lock()
            .unwrap()
            .contacts
            .insert(contact.mid.clone(), contact);
    }

    pub fn contact(&self, mid: &str) -> Option<Contact> {
        self.inner.lock().unwrap().contacts.get(mid).cloned()
    }

    pub fn upsert_group(&self, group: Group) {
        self.inner
            .lock()
            .unwrap()
            .groups
            .insert(group.chat_mid.clone(), group);
    }

    pub fn group(&self, chat_mid: &str) -> Option<Group> {
        self.inner.lock().unwrap().groups.get(chat_mid).cloned()
    }

    pub fn set_read_ranges(&self, chat_id: &str, ranges: ReadRanges) {
        self.inner
            .lock()
            .unwrap()
            .read_ranges
            .insert(chat_id.to_string(), ranges);
    }

    pub fn read_ranges(&self, chat_id: &str) -> Option<ReadRanges> {
        self.inner.lock().unwrap().read_ranges.get(chat_id).cloned()
    }

    pub fn clear(&self) {
        *self.inner.lock().unwrap() = LocalData::default();
    }
}

impl AndroidLocalStore {
    pub fn all_contact_ids(&self) -> Vec<String> {
        self.inner.lock().unwrap().contacts.keys().cloned().collect()
    }

    pub fn all_contacts(&self) -> Vec<Contact> {
        self.inner.lock().unwrap().contacts.values().cloned().collect()
    }

    pub fn all_groups(&self) -> Vec<Group> {
        self.inner.lock().unwrap().groups.values().cloned().collect()
    }
}

impl AndroidLocalStore {
    pub fn save_to_file(&self, path: &std::path::Path) -> line_core::LineResult<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| line_core::LineError::new(e.to_string()))?;
        }
        let guard = self.inner.lock().unwrap();
        let json = serde_json::to_string_pretty(&*guard)
            .map_err(|e| line_core::LineError::new(e.to_string()))?;
        std::fs::write(path, json).map_err(|e| line_core::LineError::new(e.to_string()))
    }

    pub fn load_from_file(&self, path: &std::path::Path) -> line_core::LineResult<()> {
        if !path.exists() {
            return Ok(());
        }
        let raw =
            std::fs::read_to_string(path).map_err(|e| line_core::LineError::new(e.to_string()))?;
        let loaded: LocalData =
            serde_json::from_str(&raw).map_err(|e| line_core::LineError::new(e.to_string()))?;
        *self.inner.lock().unwrap() = loaded;
        Ok(())
    }
}

impl AndroidLocalStore {
    pub fn section(&self, name: &str) -> BTreeMap<String, Value> {
        self.inner
            .lock()
            .unwrap()
            .sections
            .get(name)
            .cloned()
            .unwrap_or_default()
    }

    pub fn put(&self, section: &str, key: &str, value: Value) {
        self.inner
            .lock()
            .unwrap()
            .sections
            .entry(section.to_string())
            .or_default()
            .insert(key.to_string(), value);
    }
}
