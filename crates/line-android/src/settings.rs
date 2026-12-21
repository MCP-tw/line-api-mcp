//! Android per-account settings & configurations store (`src/android/settings.py`).

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AccountSettings {
    pub e2ee_enable: bool,
    pub configurations: BTreeMap<String, String>,
    pub configurations_revision: i64,
    pub media_flow_map: BTreeMap<i32, i32>,
    pub media_flow_expires_at: i64,
}

impl AccountSettings {
    /// `lh8.c.b()`: encryption is used only when both `e2ee_enable` and
    /// `configurations["function.e2ee"] == "Y"` are true.
    pub fn should_encrypt(&self) -> bool {
        self.e2ee_enable
            && self
                .configurations
                .get("function.e2ee")
                .map(|v| v == "Y")
                .unwrap_or(false)
    }

    pub fn file_extension_allowed(&self, ext: &str) -> bool {
        let Some(wl) = self.configurations.get("function.file.extension.whitelist") else {
            return false;
        };
        let target = ext.trim_start_matches('.').to_lowercase();
        wl.split(',')
            .map(|s| s.trim().to_lowercase())
            .any(|s| s == target)
    }
}

/// Persistent counter helper mirroring `SeqStore`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct CounterStore {
    values: BTreeMap<String, i64>,
}

impl CounterStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn next(&mut self, key: &str, start: i64) -> i64 {
        let entry = self.values.entry(key.to_string()).or_insert(start - 1);
        *entry = if *entry == i64::MAX { start } else { *entry + 1 };
        *entry
    }

    pub fn get(&self, key: &str) -> Option<i64> {
        self.values.get(key).copied()
    }
}

impl AccountSettings {
    pub fn save_to_file(&self, path: &std::path::Path) -> line_core::LineResult<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| line_core::LineError::new(e.to_string()))?;
        }
        let json = serde_json::to_string_pretty(self)
            .map_err(|e| line_core::LineError::new(e.to_string()))?;
        std::fs::write(path, json).map_err(|e| line_core::LineError::new(e.to_string()))
    }

    pub fn load_from_file(path: &std::path::Path) -> line_core::LineResult<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        let raw =
            std::fs::read_to_string(path).map_err(|e| line_core::LineError::new(e.to_string()))?;
        serde_json::from_str(&raw).map_err(|e| line_core::LineError::new(e.to_string()))
    }
}

impl CounterStore {
    pub fn save_to_file(&self, path: &std::path::Path) -> line_core::LineResult<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| line_core::LineError::new(e.to_string()))?;
        }
        let json = serde_json::to_string_pretty(self)
            .map_err(|e| line_core::LineError::new(e.to_string()))?;
        std::fs::write(path, json).map_err(|e| line_core::LineError::new(e.to_string()))
    }

    pub fn load_from_file(path: &std::path::Path) -> line_core::LineResult<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        let raw =
            std::fs::read_to_string(path).map_err(|e| line_core::LineError::new(e.to_string()))?;
        serde_json::from_str(&raw).map_err(|e| line_core::LineError::new(e.to_string()))
    }
}
