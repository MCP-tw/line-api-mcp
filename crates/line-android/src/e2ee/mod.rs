pub mod crypto;
mod group;
pub mod keys;
pub mod message;
mod state;

use line_core::error::LineError;

pub use keys::{ChatState, GroupSharedKey, KeyServer, Negotiation, PublicKey};
pub use state::E2ee;

pub const KEY_VERSION: i32 = 1;
pub const DEFAULT_SPEC_VERSION: i32 = 2;
pub const ENCRYPTABLE_CONTENT_TYPES: [i32; 2] = [0, 15];
pub const STICKER_CONTENT_TYPE: i32 = 7;
pub const MEDIA_CONTENT_TYPES: [i32; 4] = [1, 2, 3, 14];
pub const DECRYPTABLE_CONTENT_TYPES: [i32; 6] = [0, 1, 2, 3, 14, 15];
pub const TO_TYPE_USER: i64 = 0;

pub const NOT_FOUND: i64 = 5;
pub const INVALID_MID: i64 = 9;
pub const E2EE_INVALID_ARGUMENT: i64 = 85;
pub const UNRESOLVABLE_KEY_CODES: [i64; 3] = [E2EE_INVALID_ARGUMENT, NOT_FOUND, INVALID_MID];
pub const RETRY_PLAIN_CODES: [i64; 2] = [98, 100];

pub const MY_KEY_MISSING: &str = "MY_KEY_MISSING";
pub const CREATOR_KEY_UNAVAILABLE: &str = "CREATOR_KEY_UNAVAILABLE";
pub const SHARED_KEY_UNDECRYPTABLE: &str = "SHARED_KEY_UNDECRYPTABLE";

#[derive(Debug, thiserror::Error)]
pub enum E2eeError {
    #[error("{0}")]
    Failed(String),
    #[error("{0}")]
    Unresolvable(String),
    #[error("{0}")]
    OwnKeyMissing(String),
    #[error(transparent)]
    Talk(#[from] LineError),
    #[error(transparent)]
    Store(#[from] line_store::Error),
}

impl E2eeError {
    pub fn code(&self) -> Option<i64> {
        match self {
            Self::Talk(e) => talk_code(e),
            _ => None,
        }
    }

    fn has_code(&self, codes: &[i64]) -> bool {
        self.code().is_some_and(|c| codes.contains(&c))
    }
}

fn talk_code(e: &LineError) -> Option<i64> {
    e.code.as_ref().and_then(serde_json::Value::as_i64)
}

pub type Result<T, E = E2eeError> = std::result::Result<T, E>;

fn is_user(mid: &str) -> bool {
    matches!(mid.as_bytes().first(), Some(b'u' | b'U'))
}
