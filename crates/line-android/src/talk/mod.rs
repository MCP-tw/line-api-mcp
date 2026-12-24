mod album;
mod announcements;
mod chats;
mod contacts;
mod e2ee;
pub(crate) mod legy;
mod notes;
mod posts;
mod react;
mod send;
mod shop;
mod square;
mod value;

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use line_core::error::LineError;
use line_store::LocalStore;
use thiserror::Error;

use crate::compact::CompactError;
use crate::e2ee::{E2ee, E2eeError};
use crate::session::{self, Session};
use crate::transport::NativeError;

pub use album::AlbumPhoto;
pub use announcements::Announcement;
pub use contacts::{contact_from_v3, contact_status, unknown_label, MentionPart};
pub use notes::RecallInfo;
pub use posts::LIKE_TYPES;
pub use send::{InflightSends, MediaForward, Outgoing, SendOutcome};
pub use shop::OwnedProduct;

#[derive(Debug, Error)]
pub enum Error {
    #[error(transparent)]
    Session(#[from] session::Error),
    #[error(transparent)]
    E2ee(#[from] E2eeError),
    #[error(transparent)]
    Compact(#[from] CompactError),
    #[error(transparent)]
    Store(#[from] line_store::Error),
    #[error(transparent)]
    Line(#[from] LineError),
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Unsupported(String),
    #[error("{0}")]
    MediaFlow(String),
    #[error("{0}")]
    EncryptionRequired(String),
}

impl From<NativeError> for Error {
    fn from(e: NativeError) -> Self {
        Self::Session(e.into())
    }
}

impl Error {
    pub fn native(&self) -> Option<&NativeError> {
        match self {
            Self::Session(e) => e.native(),
            _ => None,
        }
    }

    pub fn code(&self) -> Option<i64> {
        match self {
            Self::Session(e) => e.native().and_then(|n| n.code),
            Self::E2ee(e) => e.code(),
            Self::Line(e) => e.code.as_ref().and_then(serde_json::Value::as_i64),
            _ => None,
        }
    }
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

pub struct Talk {
    session: Arc<Session>,
    e2ee: Option<Arc<Mutex<E2ee>>>,
    inflight: Option<Arc<dyn InflightSends>>,
    media_forward: Option<Arc<dyn MediaForward>>,
    note_actors: Mutex<HashMap<(String, String), String>>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Talk {
    pub fn new(session: impl Into<Arc<Session>>, e2ee: Option<E2ee>) -> Self {
        let mut talk = Self {
            session: session.into(),
            e2ee: None,
            inflight: None,
            media_forward: None,
            note_actors: Mutex::new(HashMap::new()),
        };
        talk.set_e2ee(e2ee);
        talk
    }

    pub fn open(session: impl Into<Arc<Session>>) -> Result<Self> {
        let session = session.into();
        let has_keys = !session.store().e2ee_keys(session.mid()).all()?.is_empty();
        let e2ee = if has_keys {
            Some(E2ee::load(session.store().clone(), session.mid())?)
        } else {
            None
        };
        Ok(Self::new(session, e2ee))
    }

    pub fn set_e2ee(&mut self, e2ee: Option<E2ee>) {
        self.e2ee = e2ee.map(|e| Arc::new(Mutex::new(e)));
        self.session
            .set_e2ee(self.e2ee.clone().map(|e| e as Arc<dyn session::E2ee>));
    }

    pub fn set_inflight(&mut self, inflight: Arc<dyn InflightSends>) {
        self.inflight = Some(inflight);
    }

    pub fn set_media_forward(&mut self, forward: Arc<dyn MediaForward>) {
        self.media_forward = Some(forward);
    }

    pub fn session(&self) -> &Session {
        &self.session
    }

    pub fn shared_session(&self) -> Arc<Session> {
        Arc::clone(&self.session)
    }

    pub fn mid(&self) -> &str {
        self.session.mid()
    }

    pub fn e2ee(&self) -> Option<MutexGuard<'_, E2ee>> {
        self.e2ee.as_deref().map(lock)
    }

    pub fn shared_e2ee(&self) -> Option<Arc<Mutex<E2ee>>> {
        self.e2ee.clone()
    }

    fn local(&self) -> LocalStore<'_> {
        self.session.store().local(self.session.mid())
    }

    fn now_ms(&self) -> i64 {
        (self.session.now() * 1000.0) as i64
    }
}
