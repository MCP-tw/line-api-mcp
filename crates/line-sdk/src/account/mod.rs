mod album;
mod call;
mod chats;
mod groups;
mod location;
mod media;
mod messages;
mod posts;
mod stickers;

pub use media::Blob;
pub use stickers::{package_info, sticker_meta};

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::{Duration, Instant};

use line_android::media::Media;
use line_android::push::fcm::Google;
use line_android::push::EventsThread;
use line_android::session::{SavedState, Session};
use line_android::talk::Talk;
use line_core::pacing::Pacer;
use line_core::LineError;
use line_store::{Chat, Messages, Store};
use serde_json::{json, Map, Value};

use crate::backend::{connect_with, Backend, Connect, Inflight};
use crate::cdn::{self, Http};
use crate::format::{
    self, contact_name, is_group, is_official, is_user, msg_time, py_str, truthy, Names,
};
use crate::Result;

const EVENTS_STOP: Duration = Duration::from_secs(5);
const CATCH_UP_WAIT: Duration = Duration::from_secs(5);
const CACHE_SOURCE: &str = "local database line.db (full sync, push stream and messages sent here)";

fn ttl(name: &str, default: f64) -> Duration {
    let secs = std::env::var(name)
        .ok()
        .and_then(|v| v.trim().parse().ok())
        .unwrap_or(default);
    Duration::from_secs_f64(f64::max(secs, 0.0))
}

fn boxes_ttl() -> Duration {
    ttl("LINE_CACHE_BOXES_TTL", 30.0)
}

fn messages_ttl() -> Duration {
    ttl("LINE_CACHE_MESSAGES_TTL", 60.0)
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

pub(crate) fn id_of(m: &Value) -> String {
    m.get("id").map(py_str).unwrap_or_else(|| "None".into())
}

#[derive(Default)]
struct Cache {
    contact_ids: Option<Vec<String>>,
    chat_mids: Option<Vec<String>>,
    boxes: Option<(Instant, Vec<Value>)>,
    recent: HashMap<String, (Instant, Vec<Value>)>,
    index: HashMap<String, HashMap<String, Value>>,
}

pub struct Account {
    talk: Arc<Talk>,
    media: Arc<Media>,
    backend: Backend,
    pacer: Pacer,
    cdn: Box<dyn Http>,
    download_dir: Option<PathBuf>,
    profile: OnceLock<Map<String, Value>>,
    cache: Mutex<Cache>,
    events: Mutex<Option<EventsThread<Backend>>>,
}

impl Account {
    pub fn open() -> Result<Self> {
        Self::open_in(Store::open_default()?)
    }

    pub fn open_in(store: Store) -> Result<Self> {
        let transport = crate::login::transport(&store)?;
        let session = Arc::new(Session::open(store, transport.clone())?);
        let _ = session.startup();
        let media = Media::new(session.clone());
        let google = Google::built_in().filter(|_| transport.device.config.fcm);
        let mut account = Self::new(session, media, connect_with(transport))?;
        account.backend.google = google;
        Ok(account)
    }

    pub fn new(session: Arc<Session>, media: Media, connect: Connect) -> Result<Self> {
        let media = Arc::new(media);
        let mut talk = Talk::open(session)?;
        talk.set_media_forward(media.clone());
        talk.set_inflight(Arc::new(Inflight::default()));
        let talk = Arc::new(talk);
        Ok(Self {
            backend: Backend::new(talk.clone(), connect),
            talk,
            media,
            pacer: Pacer::default(),
            cdn: Box::new(cdn::client()),
            download_dir: None,
            profile: OnceLock::new(),
            cache: Mutex::default(),
            events: Mutex::default(),
        })
    }

    pub fn with_pacer(mut self, pacer: Pacer) -> Self {
        self.pacer = pacer;
        self
    }

    pub fn with_cdn(mut self, cdn: Box<dyn Http>) -> Self {
        self.cdn = cdn;
        self
    }

    pub fn with_download_dir(mut self, dir: PathBuf) -> Self {
        self.download_dir = Some(dir);
        self
    }

    pub fn platform(&self) -> &'static str {
        "android"
    }

    pub fn mid(&self) -> &str {
        self.talk.mid()
    }

    pub fn talk(&self) -> &Talk {
        &self.talk
    }

    pub fn session(&self) -> &Session {
        self.talk.session()
    }

    pub fn store(&self) -> &Store {
        self.session().store()
    }

    pub fn pacer(&self) -> &Pacer {
        &self.pacer
    }

    fn db(&self) -> Messages<'_> {
        self.store().messages(self.mid())
    }

    fn now_ms(&self) -> i64 {
        (self.session().now() * 1000.0) as i64
    }

    pub fn profile(&self) -> &Map<String, Value> {
        self.profile
            .get_or_init(|| self.talk.profile().unwrap_or_default())
    }

    fn display_name(&self) -> Value {
        self.profile()
            .get("displayName")
            .cloned()
            .unwrap_or(Value::Null)
    }

    pub fn whoami(&self) -> Value {
        let p = self.profile();
        let field = |k: &str| p.get(k).cloned().unwrap_or(Value::Null);
        json!({
            "platform": self.platform(), "mid": self.mid(), "display_name": field("displayName"),
            "region": field("regionCode"), "status_message": field("statusMessage"),
            "e2ee_enabled": self.talk.e2ee().is_some(),
        })
    }

    pub fn register_push_token(&self, fcm_token: &str) -> Result<()> {
        if fcm_token.trim().is_empty() {
            return Err(crate::Error::Value("push token is empty".into()));
        }
        Ok(self.session().update_notification_token(fcm_token)?)
    }

    pub fn ensure_events(&self) -> Result<()> {
        let mut events = lock(&self.events);
        let thread = events.get_or_insert_with(|| {
            EventsThread::new(self.backend.clone(), self.store().clone(), self.mid())
        });
        Ok(thread.ensure()?)
    }

    fn catch_up(&self) {
        if let Some(t) = lock(&self.events).as_ref() {
            t.wait_caught_up(CATCH_UP_WAIT);
        }
    }

    pub fn stop_events(&self) {
        if let Some(t) = lock(&self.events).as_ref() {
            t.stop(EVENTS_STOP);
        }
    }

    pub fn events_status(&self) -> Result<Option<Value>> {
        let events = lock(&self.events);
        let Some(t) = events.as_ref() else {
            return Ok(None);
        };
        Ok(Some(
            serde_json::to_value(t.status()?).expect("status serializes"),
        ))
    }

    pub fn check_ready(&self) -> Result<()> {
        let events = lock(&self.events);
        let Some(t) = events.as_ref() else {
            return Ok(());
        };
        if !t.first_sync_running()? {
            return Ok(());
        }
        let left = t.status()?.remaining.filter(|l| !l.is_empty());
        let left = left.map_or_else(String::new, |l| format!("; left: {}", l.join(", ")));
        Err(LineError::new(format!(
            "the first sync after login is still running (usually 1-2 minutes{left}). Nothing was sent or changed: \
wait until line_login_status shows sync.full_sync = \"done\", then call this again"
        ))
        .into())
    }

    pub fn session_replaced(&self) -> bool {
        matches!(self.session().saved_state(), Ok(SavedState::Other))
    }

    fn with_cache(&self, mut result: Map<String, Value>) -> Result<Value> {
        let mut info = Map::new();
        info.insert("source".into(), CACHE_SOURCE.into());
        info.insert(
            "local_revision".into(),
            self.db().sync_state()?.local_revision.into(),
        );
        if let Some(sync) = self.events_status()? {
            info.insert("sync".into(), sync);
        }
        result.insert("cache".into(), Value::Object(info));
        Ok(Value::Object(result))
    }

    fn chat_box(&self, row: &Chat) -> Result<Value> {
        let unread = (row.message_count - row.read_message_count).max(0);
        let last = self.db().messages(&row.chat_id, 5, None)?;
        let non_empty = |s: &Option<String>| s.clone().filter(|s| !s.is_empty());
        let seen = if unread > 0 {
            non_empty(&row.read_up)
        } else {
            non_empty(&row.last_message_id).or(non_empty(&row.read_up))
        };
        Ok(json!({
            "id": row.chat_id, "unreadCount": unread.to_string(), "lastMessages": last,
            "lastSeenMessageId": seen.unwrap_or_else(|| "0".into()), "archived": row.is_archived,
            "lastDeliveredMessageId": {"deliveredTime": row.last_created_time.unwrap_or(0), "messageId": row.last_message_id},
        }))
    }

    fn message_boxes(&self) -> Result<Vec<Value>> {
        self.db()
            .chats()?
            .iter()
            .filter(|r| !r.is_archived)
            .map(|r| self.chat_box(r))
            .collect()
    }

    fn boxes(&self, force: bool) -> Result<Vec<Value>> {
        if let Some((at, boxes)) = lock(&self.cache).boxes.as_ref() {
            if !force && at.elapsed() <= boxes_ttl() {
                return Ok(boxes.clone());
            }
        }
        let boxes = self.message_boxes()?;
        lock(&self.cache).boxes = Some((Instant::now(), boxes.clone()));
        Ok(boxes)
    }

    fn recent(&self, chat: &str, force: bool) -> Result<Vec<Value>> {
        if let Some((at, page)) = lock(&self.cache).recent.get(chat) {
            if !force && at.elapsed() <= messages_ttl() {
                return Ok(page.clone());
            }
        }
        let mut msgs = self.db().messages(chat, 50, None)?;
        msgs.sort_by_key(|m| std::cmp::Reverse(msg_time(m)));
        let mut cache = lock(&self.cache);
        cache
            .recent
            .insert(chat.into(), (Instant::now(), msgs.clone()));
        let seen = cache.index.entry(chat.into()).or_default();
        for m in &msgs {
            seen.insert(id_of(m), m.clone());
        }
        Ok(msgs)
    }

    fn remember(&self, chat: &str, msgs: &[Value]) {
        let mut cache = lock(&self.cache);
        let seen = cache.index.entry(chat.into()).or_default();
        for m in msgs {
            seen.insert(id_of(m), m.clone());
        }
    }

    fn indexed(&self, chat: &str, id: &str) -> Option<Value> {
        lock(&self.cache)
            .index
            .get(chat)
            .and_then(|s| s.get(id))
            .cloned()
    }

    fn find_message(&self, chat: &str, id: &str) -> Result<Option<Value>> {
        if let Some(m) = self.indexed(chat, id) {
            return Ok(Some(m));
        }
        self.recent(chat, false)?;
        match self.indexed(chat, id) {
            None => Ok(self.db().message_by_id(chat, id)?),
            found => Ok(found),
        }
    }

    fn read_ranges(&self, chat: &str) -> Result<Map<String, Value>> {
        Ok(self
            .talk
            .read_ranges(chat)?
            .as_object()
            .cloned()
            .unwrap_or_default())
    }

    fn group(&self, chat: &str) -> Result<Value> {
        Ok(self
            .talk
            .groups(&[chat])?
            .remove(chat)
            .unwrap_or_else(|| json!({})))
    }

    fn member_mids(group: &Value) -> Vec<String> {
        group
            .pointer("/extra/groupExtra/memberMids")
            .and_then(Value::as_object)
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default()
    }

    pub fn names<S: AsRef<str>>(&self, mids: &[S]) -> Result<Names> {
        let mut unique: Vec<&str> = Vec::new();
        for m in mids.iter().map(AsRef::as_ref).filter(|m| !m.is_empty()) {
            if !unique.contains(&m) {
                unique.push(m);
            }
        }
        let me = self.mid();
        let users: Vec<&str> = unique
            .iter()
            .copied()
            .filter(|m| is_user(m) && *m != me)
            .collect();
        let groups: Vec<&str> = unique.iter().copied().filter(|m| is_group(m)).collect();
        let mut out = Names::new();
        if !users.is_empty() {
            let contacts = self.talk.contacts(&users)?;
            for m in users {
                out.insert(m.into(), contact_name(contacts.get(m)));
            }
        }
        if !groups.is_empty() {
            let chats = match self.talk.groups(&groups) {
                Ok(c) => c,
                Err(line_android::talk::Error::Line(_)) => Map::new(),
                Err(e) => return Err(e.into()),
            };
            for m in groups {
                let name = chats
                    .get(m)
                    .and_then(|c| c.get("chatName"))
                    .filter(|v| truthy(Some(v)));
                out.insert(m.into(), name.map(py_str).unwrap_or_default());
            }
        }
        if unique.contains(&me) {
            let name = self
                .profile()
                .get("displayName")
                .filter(|v| truthy(Some(v)))
                .map_or("me".into(), py_str);
            out.insert(me.into(), name);
        }
        Ok(out)
    }

    pub fn official_set(&self, ids: &[String]) -> Result<HashSet<String>> {
        let users: Vec<&str> = ids
            .iter()
            .map(String::as_str)
            .filter(|m| is_user(m))
            .collect();
        let contacts = if users.is_empty() {
            Map::new()
        } else {
            self.talk.contacts(&users)?
        };
        Ok(users
            .into_iter()
            .filter(|m| is_official(contacts.get(*m)))
            .map(String::from)
            .collect())
    }

    fn box_time(b: &Value) -> i64 {
        let t = b["lastMessages"]
            .as_array()
            .into_iter()
            .flatten()
            .map(msg_time)
            .max()
            .unwrap_or(0);
        if t != 0 {
            return t;
        }
        b.get("lastDeliveredMessageId")
            .filter(|v| v.is_object())
            .and_then(|v| v.get("deliveredTime"))
            .filter(|v| truthy(Some(v)))
            .and_then(format::py_int)
            .unwrap_or(0)
    }

    fn box_for(&self, chat: &str) -> Result<(Option<Value>, bool)> {
        if let Some(b) = self
            .boxes(false)?
            .into_iter()
            .find(|b| b["id"].as_str() == Some(chat))
        {
            return Ok((Some(b), true));
        }
        Ok((
            self.db()
                .chat(chat)?
                .map(|r| self.chat_box(&r))
                .transpose()?,
            false,
        ))
    }

    fn send_read_receipt(&self, chat: &str, newest_first: &[Value]) -> Result<Option<String>> {
        let (b, cached) = self.box_for(chat)?;
        let b = b.unwrap_or_else(|| json!({}));
        let last_seen = format::int_of(b.get("lastSeenMessageId"))?;
        let mut target = None;
        for m in newest_first {
            let skip = m
                .pointer("/contentMetadata/SKIP_BADGE_COUNT")
                .and_then(Value::as_str)
                == Some("true");
            if format::int_of(m.get("id"))? > last_seen
                && m.get("from").and_then(Value::as_str) != Some(self.mid())
                && !skip
            {
                target = Some(id_of(m));
                break;
            }
        }
        let Some(target) = target else {
            return Ok(None);
        };
        self.talk.mark_read(chat, &target)?;
        if cached {
            if let Some((_, boxes)) = lock(&self.cache).boxes.as_mut() {
                if let Some(b) = boxes.iter_mut().find(|b| b["id"].as_str() == Some(chat)) {
                    b["unreadCount"] = json!("0");
                    b["lastSeenMessageId"] = json!(target);
                }
            }
        }
        Ok(Some(target))
    }

    fn remember_sent(&self, chat: &str, sent: Value) {
        self.talk.store_sent(chat, &sent);
        let mut cache = lock(&self.cache);
        cache
            .index
            .entry(chat.into())
            .or_default()
            .insert(id_of(&sent), sent.clone());
        if let Some((_, page)) = cache.recent.get_mut(chat) {
            page.insert(0, sent);
        }
    }

    pub fn format(&self, m: &Value, names: &Names) -> Value {
        let stickers = self.store().stickers();
        let describe = |pkg: &str, sid: &str| stickers.description(pkg, sid).ok().flatten();
        format::format_message(m, names, self.mid(), &describe)
    }

    fn sent_time(&self, res: &Value) -> Value {
        res.get("createdTime")
            .filter(|v| truthy(Some(v)))
            .cloned()
            .unwrap_or_else(|| json!(self.now_ms().to_string()))
    }
}

impl Drop for Account {
    fn drop(&mut self) {
        self.stop_events();
    }
}
