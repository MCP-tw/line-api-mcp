use std::collections::BTreeMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::thread;

use indexmap::IndexSet;
use line_core::thrift::ThriftValue;
use line_store::{SyncProgress, FULL_SYNC_CATEGORIES};
use serde_json::{json, Map, Value};

use super::raw::{field, items, json_int, json_str, json_truthy, now_ms, py_int, strings, text};
use super::stream::Link;
use super::sync::native_code;
use super::{Account, Error, Processor, Result, SYNC_REASON_FULL_SYNC};
use crate::structs::convert_struct;
use crate::transport;

pub const LONG_MAX: i64 = i64::MAX;
pub const RETRY_LIMIT_KEY: &str = "function.sync.category_sync_max_retry_count";
const RETRY_LIMIT_DEFAULT: i64 = 10;
const NOT_AVAILABLE_API: i64 = 117;
const MUST_REFRESH_V3_TOKEN: i64 = 119;
const UNLIMITED_WHEN_INITIAL: [&str; 4] =
    ["profile", "multi_profile", "extended_profile", "settings"];
const NOT_SYNCED: [&str; 5] = [
    "extended_profile",
    "general_storage_settings",
    "announcement",
    "chat_room_bgm",
    "message_request_box",
];
const FRIEND_LOCAL: [&str; 2] = ["FRIEND", "BLOCKED"];
const RECOMMENDATION_LOCAL: [&str; 2] = ["RECOMMENDED", "BLOCKED_RECOMMENDED"];
const BLOCKED_LOCAL: [&str; 2] = ["BLOCKED", "BLOCKED_RECOMMENDED"];
const MESSAGE_PAGE: i32 = 100;
const BOX_GROUP: usize = 10;
const READ_RANGE_CHUNK: usize = 10;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CategoryResult {
    Success,
    Degraded,
    Retryable,
    Critical,
    Skipped,
}

impl CategoryResult {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Success => "success",
            Self::Degraded => "degraded",
            Self::Retryable => "retryable",
            Self::Critical => "critical",
            Self::Skipped => "skipped",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    pub results: Vec<(String, CategoryResult)>,
    pub result: &'static str,
}

impl Outcome {
    pub fn failed(&self) -> bool {
        self.result == "failure"
    }

    pub fn to_json(&self) -> Value {
        let ran: Vec<&str> = self.results.iter().map(|(c, _)| c.as_str()).collect();
        if self.result == "nothing pending" {
            return json!({"ran": ran, "result": self.result});
        }
        let results: Map<String, Value> = self
            .results
            .iter()
            .map(|(c, r)| (c.clone(), json!(r.as_str())))
            .collect();
        json!({"ran": ran, "results": results, "result": self.result})
    }
}

pub(super) fn py_results(results: &[(String, CategoryResult)]) -> String {
    let body: Vec<String> = results
        .iter()
        .map(|(c, r)| format!("'{c}': '{}'", r.as_str()))
        .collect();
    format!("{{{}}}", body.join(", "))
}

fn classify(e: &Error) -> CategoryResult {
    match (e, native_code(e)) {
        (_, Some(NOT_AVAILABLE_API)) => CategoryResult::Degraded,
        (Error::Talk(transport::Error::Io(_)), _) => CategoryResult::Retryable,
        (_, Some(MUST_REFRESH_V3_TOKEN)) => CategoryResult::Retryable,
        _ => CategoryResult::Critical,
    }
}

fn first_error<R>(results: Vec<Result<R>>) -> Result<()> {
    results.into_iter().try_for_each(|r| r.map(drop))
}

fn join<A: Send, B>(a: impl FnOnce() -> A + Send, b: impl FnOnce() -> B) -> (A, B) {
    thread::scope(|s| {
        let a = s.spawn(a);
        let b = b();
        (a.join().unwrap_or_else(|p| std::panic::resume_unwind(p)), b)
    })
}

fn pool<I: Sync, R: Send>(items: &[I], workers: usize, job: impl Fn(&I) -> R + Sync) -> Vec<R> {
    let next = AtomicUsize::new(0);
    let slots: Vec<Mutex<Option<R>>> = items.iter().map(|_| Mutex::new(None)).collect();
    thread::scope(|s| {
        for _ in 0..workers.min(items.len()) {
            s.spawn(|| loop {
                let i = next.fetch_add(1, Ordering::SeqCst);
                let Some(item) = items.get(i) else { break };
                *slots[i].lock().unwrap() = Some(job(item));
            });
        }
    });
    slots
        .into_iter()
        .filter_map(|s| s.into_inner().unwrap())
        .collect()
}

struct MessageBox {
    id: String,
    kind: i64,
    last_seen: i64,
    delivered: Option<i64>,
    hidden: bool,
}

pub struct FullSync<'a, T: Link> {
    ops: &'a Processor<T>,
}

impl<'a, T: Link> FullSync<'a, T> {
    pub fn new(ops: &'a Processor<T>) -> Self {
        Self { ops }
    }

    fn account(&self) -> &Account<T> {
        &self.ops.account
    }

    pub fn category(&self, name: &str) -> Result<CategoryResult> {
        if NOT_SYNCED.contains(&name) {
            return Ok(CategoryResult::Success);
        }
        match name {
            "profile" => self.profile(),
            "settings" => self.account().get_settings(SYNC_REASON_FULL_SYNC),
            "contact" => self.contact(),
            "group" => self.group(),
            "message" => self.message(),
            "read_count" => self.read_count(),
            "lyp_premium_user_status"
            | "multi_profile"
            | "premium_backup_status"
            | "scheduled_message" => return Ok(CategoryResult::Degraded),
            _ => Ok(()),
        }
        .map(|()| CategoryResult::Success)
    }

    fn profile(&self) -> Result<()> {
        if let Some(p) = self.account().get_profile(SYNC_REASON_FULL_SYNC)? {
            self.account().local().save_profile(&p)?;
        }
        Ok(())
    }

    fn local_with_status(&self, statuses: &[&str]) -> Result<Vec<String>> {
        let mut mine: Vec<String> = self
            .account()
            .local()
            .section("contacts")?
            .into_iter()
            .filter(|(_, c)| {
                c.get("contactStatus")
                    .and_then(Value::as_str)
                    .is_some_and(|s| statuses.contains(&s))
            })
            .map(|(m, _)| m)
            .collect();
        mine.sort();
        Ok(mine)
    }

    fn both(&self, user: &str, bot: &str, field2: i32) -> Result<Vec<String>> {
        let account = self.account();
        let (a, b) = join(
            || account.relation_ids(user, field2),
            || account.relation_ids(bot, field2),
        );
        let mut ids: IndexSet<String> = a?.into_iter().collect();
        ids.extend(b?);
        Ok(ids.into_iter().collect())
    }

    fn contact(&self) -> Result<()> {
        self.sync_relation(
            self.both("getUserFriendIds", "getBotFriendIds", 0)?,
            &FRIEND_LOCAL,
        )?;
        self.sync_relation(
            self.account().relation_ids("getUserRecommendIds", 0)?,
            &RECOMMENDATION_LOCAL,
        )?;
        self.sync_relation(
            self.both("getUserBlockIds", "getBotBlockIds", 2)?,
            &BLOCKED_LOCAL,
        )
    }

    fn sync_relation(&self, server: Vec<String>, statuses: &[&str]) -> Result<()> {
        let mut targets: IndexSet<String> = server.into_iter().collect();
        targets.extend(self.local_with_status(statuses)?);
        self.account().sync_contacts(
            &targets.into_iter().collect::<Vec<_>>(),
            SYNC_REASON_FULL_SYNC,
        )
    }

    fn group(&self) -> Result<()> {
        let account = self.account();
        for joined in [true, false] {
            let request = ThriftValue::Struct(vec![
                (1, ThriftValue::Bool(joined)),
                (2, ThriftValue::Bool(!joined)),
            ]);
            let res = account.call(
                "getAllChatMids",
                &[(1, request), (2, ThriftValue::I32(SYNC_REASON_FULL_SYNC))],
            )?;
            let list = res
                .as_ref()
                .and_then(|r| field(r, if joined { 1 } else { 2 }));
            let want = if joined { "MEMBER" } else { "INVITED" };
            let mut mids: IndexSet<String> = items(list)
                .iter()
                .map(|m| text(m).unwrap_or_default())
                .collect();
            mids.extend(
                account
                    .local()
                    .section("groups")?
                    .into_iter()
                    .filter(|(_, g)| {
                        g.is_object()
                            && g.get("_membership")
                                .and_then(Value::as_str)
                                .unwrap_or("MEMBER")
                                == want
                    })
                    .map(|(m, _)| m),
            );
            account.sync_groups(&mids.into_iter().collect::<Vec<_>>(), SYNC_REASON_FULL_SYNC)?;
        }
        Ok(())
    }

    fn chat_messages(&self, chat: &str) -> Result<IndexSet<String>> {
        let account = self.account();
        let rev = account.messages().sync_state()?.local_revision;
        let mut anchor = (LONG_MAX, LONG_MAX);
        let mut senders = IndexSet::new();
        loop {
            let request = ThriftValue::Struct(vec![
                (1, ThriftValue::String(chat.to_string())),
                (
                    2,
                    ThriftValue::Struct(vec![
                        (1, ThriftValue::I64(anchor.0)),
                        (2, ThriftValue::I64(anchor.1)),
                    ]),
                ),
                (3, ThriftValue::I32(MESSAGE_PAGE)),
                (6, ThriftValue::I64(rev)),
            ]);
            let params = [(2, request), (3, ThriftValue::I32(SYNC_REASON_FULL_SYNC))];
            let res = account.call("getPreviousMessagesV2WithRequest", &params)?;
            let page: Vec<Value> = items(res.as_ref())
                .iter()
                .map(|m| convert_struct(m, "Message"))
                .collect();
            let Some(last) = page.last() else {
                return Ok(senders);
            };
            for m in &page {
                self.ops.background_negotiation(m)?;
                let m = match &self.ops.e2ee {
                    Some(_) if json_truthy(m.get("chunks")) => self.ops.decrypt(m),
                    _ => m.clone(),
                };
                account.messages().add_message(chat, &m, false, true)?;
                if let Some(from) = json_str(&m, "from").filter(|f| !f.is_empty()) {
                    senders.insert(from.to_string());
                }
            }
            anchor = (
                json_int(last.get("deliveredTime")),
                json_int(last.get("id")) - 1,
            );
        }
    }

    fn sync_missing(&self, mids: impl IntoIterator<Item = String>) -> Result<()> {
        let stored = self.account().local().section("contacts")?;
        let missing: Vec<String> = mids
            .into_iter()
            .filter(|m| !stored.contains_key(m))
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        self.account()
            .sync_contacts(&missing, SYNC_REASON_FULL_SYNC)
    }

    fn messages_of(&self, boxes: &[MessageBox]) -> Result<()> {
        first_error(pool(boxes, 2, |b| {
            let senders = self.chat_messages(&b.id)?;
            let _ = self.sync_missing(senders);
            Ok(())
        }))
    }

    fn supplementary(&self, boxes: &[MessageBox]) -> Result<()> {
        let account = self.account();
        let ids = |kind| {
            boxes
                .iter()
                .filter(|b| b.kind == kind)
                .map(|b| b.id.clone())
                .collect::<Vec<_>>()
        };
        let (users, rooms) = (ids(1), ids(2));
        let stored = account.local().section("groups")?;
        let groups: Vec<String> = ids(3)
            .into_iter()
            .filter(|g| !stored.contains_key(g))
            .collect();
        let sync_rooms = || account.sync_rooms(&rooms, SYNC_REASON_FULL_SYNC);
        let sync_users = || self.sync_missing(users.iter().cloned());
        let sync_groups = || account.sync_groups(&groups, SYNC_REASON_FULL_SYNC);
        let all: [&(dyn Fn() -> Result<()> + Sync); 3] = [&sync_rooms, &sync_users, &sync_groups];
        let jobs = &all[..if groups.is_empty() { 2 } else { 3 }];
        first_error(pool(jobs, 3, |job| job()))
    }

    fn message(&self) -> Result<()> {
        let account = self.account();
        let local = account.local();
        let mut min_chat = local
            .get("fullSyncProgress", "message")?
            .and_then(|v| v.as_str().map(String::from));
        loop {
            let rev = account.messages().sync_state()?.local_revision;
            let mut request: Vec<(i16, ThriftValue)> = min_chat
                .take()
                .map(|c| (1, ThriftValue::String(c)))
                .into_iter()
                .collect();
            request.extend([
                (3, ThriftValue::Bool(true)),
                (4, ThriftValue::I32(MESSAGE_PAGE)),
                (5, ThriftValue::Bool(false)),
                (6, ThriftValue::I32(0)),
                (8, ThriftValue::I64(rev)),
            ]);
            let params = [
                (2, ThriftValue::Struct(request)),
                (3, ThriftValue::I32(SYNC_REASON_FULL_SYNC)),
            ];
            let res = account.call("getMessageBoxes", &params)?;
            let raw = items(res.as_ref().and_then(|r| field(r, 1)));
            let boxes: Vec<MessageBox> = raw.iter().filter_map(message_box).collect();
            for group in boxes.chunks(BOX_GROUP) {
                let (a, b) = join(|| self.messages_of(group), || self.supplementary(group));
                a?;
                b?;
                for b in group {
                    account.messages().write_synced_chat(
                        &b.id,
                        b.kind,
                        b.last_seen,
                        b.delivered,
                        b.hidden,
                    )?;
                }
                local.put(
                    "fullSyncProgress",
                    "message",
                    Some(&json!(group[group.len() - 1].id)),
                )?;
            }
            let has_next = res
                .as_ref()
                .and_then(|r| field(r, 2))
                .is_some_and(|v| super::raw::truthy(Some(v)));
            let Some(last) = raw.last().filter(|_| has_next) else {
                local.put("fullSyncProgress", "message", None)?;
                return Ok(());
            };
            min_chat = Some(field(last, 1).and_then(text).unwrap_or_default());
        }
    }

    fn read_count(&self) -> Result<()> {
        let account = self.account();
        let chats = account.messages().chat_ids()?;
        let mut got = Vec::new();
        for chunk in chats.chunks(READ_RANGE_CHUNK) {
            let params = [
                (2, strings(chunk)),
                (3, ThriftValue::I32(SYNC_REASON_FULL_SYNC)),
            ];
            let res = account.call("getMessageReadRange", &params)?;
            got.extend(
                items(res.as_ref())
                    .iter()
                    .map(|r| convert_struct(r, "TMessageReadRange")),
            );
        }
        for item in got {
            if let Some(chat) = json_str(&item, "chatId").filter(|c| !c.is_empty()) {
                let ranges = item
                    .get("ranges")
                    .filter(|r| json_truthy(Some(r)))
                    .cloned()
                    .unwrap_or(json!({}));
                account.local().save_read_ranges(chat, &ranges)?;
            }
        }
        Ok(())
    }

    fn retry_limit(&self) -> Result<i64> {
        let config = self.account().config()?;
        Ok(config
            .current()
            .get(RETRY_LIMIT_KEY)
            .map_or(Some(RETRY_LIMIT_DEFAULT), |v| py_int(v))
            .unwrap_or(RETRY_LIMIT_DEFAULT))
    }

    pub fn run(&self) -> Result<Outcome> {
        let account = self.account();
        let messages = account.messages();
        let Some(pending) = messages.full_sync()?.filter(|p| !p.categories.is_empty()) else {
            return Ok(Outcome {
                results: Vec::new(),
                result: "nothing pending",
            });
        };
        let mut progress: BTreeMap<String, SyncProgress> = pending.progress.clone();
        let initial = messages.sync_state()?.initial_full_sync_prepared;
        let limit = self.retry_limit()?;
        let mut results = Vec::new();
        let mut left = pending.categories.clone();
        let save = |left: &[String], progress: &BTreeMap<String, SyncProgress>| {
            messages.save_full_sync(
                pending.next_local_revision,
                &pending.trigger_reasons,
                left,
                Some(progress),
            )
        };
        for c in FULL_SYNC_CATEGORIES
            .iter()
            .filter(|c| pending.categories.iter().any(|p| p == *c))
        {
            let st = *progress.entry(c.to_string()).or_default();
            let cap = if initial && UNLIMITED_WHEN_INITIAL.contains(c) {
                i64::from(i32::MAX)
            } else {
                limit
            };
            if st.retry > cap || !st.api {
                results.push((c.to_string(), CategoryResult::Skipped));
                continue;
            }
            let r = self.category(c).unwrap_or_else(|e| {
                let r = classify(&e);
                if r == CategoryResult::Retryable && native_code(&e) == Some(MUST_REFRESH_V3_TOKEN)
                {
                    let _ = account.talk.forced_refresh();
                }
                r
            });
            results.push((c.to_string(), r));
            match r {
                CategoryResult::Success => {
                    left.retain(|l| l != c);
                    progress.remove(*c);
                    let _ = account
                        .local()
                        .put("fullSyncDone", c, Some(&json!(now_ms())));
                }
                CategoryResult::Degraded => {
                    progress.insert(c.to_string(), SyncProgress { api: false, ..st });
                }
                CategoryResult::Critical => {
                    progress.insert(
                        c.to_string(),
                        SyncProgress {
                            retry: st.retry + 1,
                            ..st
                        },
                    );
                }
                _ => {}
            }
            if matches!(r, CategoryResult::Retryable | CategoryResult::Critical) {
                save(&left, &progress)?;
                return Ok(Outcome {
                    results,
                    result: "failure",
                });
            }
        }
        save(&left, &progress)?;
        messages.update_sync_state(|s| {
            s.local_revision = pending.next_local_revision;
            s.initial_full_sync_prepared = false;
            s.other_full_sync_requested = false;
        })?;
        Ok(Outcome {
            results,
            result: "success",
        })
    }
}

fn message_box(raw: &ThriftValue) -> Option<MessageBox> {
    let b = convert_struct(raw, "MessageBox");
    let kind = match b.get("midType").and_then(Value::as_i64)? {
        0 => 1,
        1 => 2,
        2 => 3,
        _ => return None,
    };
    let id = json_str(&b, "id").filter(|id| !id.is_empty())?.to_string();
    Some(MessageBox {
        id,
        kind,
        last_seen: json_int(b.get("lastSeenMessageId")),
        delivered: b
            .get("lastDeliveredMessageId")
            .and_then(|l| l.get("deliveredTime"))
            .and_then(Value::as_i64),
        hidden: field(raw, 10).is_some(),
    })
}
