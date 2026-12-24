mod account;
pub mod codec;
mod contact;
mod event;
pub mod events;
mod failed;
pub mod fcm;
pub mod fullsync;
mod group;
pub mod inflight;
mod keybackup;
mod message;
mod ops;
mod raw;
mod reaction;
mod room;
pub mod stream;
pub mod sync;
mod uen;

use std::io;

pub use account::{Account, Talk};
pub use contact::{ContactRetry, CONTACT_RETRY_KEY};
pub use event::{Event, GroupSync};
pub use events::{Client, EventsThread, SyncStatus};
pub use failed::failed_copy_created_ms;
pub use fullsync::{CategoryResult, FullSync, Outcome};
pub use inflight::{Decision, SendEntry, SendRegistry, INFLIGHT_SENDS};
pub use keybackup::{
    lifetime_key_backup_request, validate_lifetime_key_backup, LIFETIME_KEY_BACKUP_PATH,
};
pub use message::counts_as_unread;
pub use ops::{background_worker, Job, Processor, Runner, Sleep};
pub use reaction::{org_json, org_json_opt_int};
pub use stream::{
    open_duplex, push_headers, push_url, Check, Duplex, Link, Listener, Monotonic, Signals,
};
pub use uen::{random_between, store_universal_events, uen_execution_time};

use crate::e2ee::E2eeError;
use crate::{session, transport};
use codec::SyncError;

pub const SYNC_REASON_UNKNOWN: i32 = 1;
pub const SYNC_REASON_OPERATION: i32 = 3;
pub const SYNC_REASON_FULL_SYNC: i32 = 4;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error(transparent)]
    Talk(#[from] transport::Error),
    #[error(transparent)]
    Session(#[from] session::Error),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    E2ee(#[from] E2eeError),
    #[error(transparent)]
    Sync(#[from] SyncError),
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Unsupported(String),
    #[error("REGISTER_E2EE_PUBLICKEY on a secondary device: the app wipes its data")]
    ForcedLogout,
    #[error("{message}")]
    Stream {
        message: String,
        io: bool,
        status: Option<u16>,
    },
    #[error("full sync failed: {}", fullsync::py_results(.0))]
    FullSyncFailed(Vec<(String, CategoryResult)>),
    #[error("push stream: gave up after {reconnects} reconnects ({})", .cause.as_ref().map_or_else(|| "None".into(), ToString::to_string))]
    GaveUp {
        reconnects: u32,
        cause: Option<Box<Error>>,
    },
    #[error("stopped")]
    Stopped,
    #[error("idle in the background")]
    Idle,
}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Self::Talk(transport::Error::Io(e))
    }
}

pub type Result<T, E = Error> = std::result::Result<T, E>;
