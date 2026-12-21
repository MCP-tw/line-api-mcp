mod account;
pub mod codec;
mod contact;
mod event;
mod failed;
mod group;
pub mod inflight;
mod keybackup;
mod message;
mod ops;
mod raw;
mod reaction;
mod room;
pub mod sync;
mod uen;

pub use account::{Account, Talk};
pub use contact::{ContactRetry, CONTACT_RETRY_KEY};
pub use event::{Event, GroupSync};
pub use failed::failed_copy_created_ms;
pub use inflight::{Decision, SendEntry, SendRegistry, INFLIGHT_SENDS};
pub use keybackup::{lifetime_key_backup_request, validate_lifetime_key_backup, LIFETIME_KEY_BACKUP_PATH};
pub use message::counts_as_unread;
pub use ops::{background_worker, Job, Processor, Runner, Sleep};
pub use reaction::{org_json, org_json_opt_int};
pub use uen::{random_between, store_universal_events, uen_execution_time};

use crate::e2ee::E2eeError;
use crate::transport;

pub const SYNC_REASON_UNKNOWN: i32 = 1;
pub const SYNC_REASON_OPERATION: i32 = 3;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error(transparent)]
    Talk(#[from] transport::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    E2ee(#[from] E2eeError),
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Unsupported(String),
    #[error("REGISTER_E2EE_PUBLICKEY on a secondary device: the app wipes its data")]
    ForcedLogout,
}

pub type Result<T, E = Error> = std::result::Result<T, E>;
