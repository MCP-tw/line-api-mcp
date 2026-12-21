use std::path::{Path, PathBuf};

use crate::media::MediaError;

pub struct Scratch(PathBuf);

impl Scratch {
    pub fn new() -> Result<Self, MediaError> {
        let dir = std::env::temp_dir().join(format!("line-media-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).map_err(failed)?;
        Ok(Self(dir))
    }

    pub fn file(&self, name: &str, data: &[u8]) -> Result<PathBuf, MediaError> {
        let path = self.path(name);
        std::fs::write(&path, data).map_err(failed)?;
        Ok(path)
    }

    pub fn path(&self, name: &str) -> PathBuf {
        self.0.join(name)
    }

    pub fn read(path: &Path) -> Result<Vec<u8>, MediaError> {
        std::fs::read(path).map_err(failed)
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

pub fn failed(e: impl std::fmt::Display) -> MediaError {
    MediaError::Failed(e.to_string())
}
