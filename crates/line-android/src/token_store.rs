use line_core::{LineError, LineResult};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct SavedTokens {
    pub mid: String,
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: Option<String>,
    #[serde(default)]
    pub token_v3: Option<String>,
    #[serde(default)]
    pub duration_until_refresh_sec: Option<i64>,
    #[serde(default)]
    pub saved_at_epoch_sec: i64,
}

pub fn default_tokens_path() -> PathBuf {
    let home = std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    home.join(".line-client").join("android_tokens.json")
}

pub fn load_tokens(path: &Path) -> LineResult<Option<SavedTokens>> {
    if !path.exists() {
        return Ok(None);
    }
    let raw = std::fs::read_to_string(path).map_err(|e| LineError::new(e.to_string()))?;
    let tokens: SavedTokens =
        serde_json::from_str(&raw).map_err(|e| LineError::new(e.to_string()))?;
    Ok(Some(tokens))
}

pub fn save_tokens(path: &Path, tokens: &SavedTokens) -> LineResult<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| LineError::new(e.to_string()))?;
    }
    let json = serde_json::to_string_pretty(tokens).map_err(|e| LineError::new(e.to_string()))?;
    std::fs::write(path, json).map_err(|e| LineError::new(e.to_string()))
}

pub fn remove_tokens(path: &Path) -> LineResult<()> {
    if path.exists() {
        std::fs::remove_file(path).map_err(|e| LineError::new(e.to_string()))?;
    }
    Ok(())
}
