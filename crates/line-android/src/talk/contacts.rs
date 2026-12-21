use line_core::thrift::{CompactType, ThriftValue};
use serde_json::{json, Map, Value};

use super::chats::{no_full_sync, unique};
use super::value::{field, has, items, non_empty_struct, raw, s, st, text, truthy};
use super::{Error, Result, Talk};
use crate::config::RELATION_PATH;
use crate::session::{SYNC_REASON_UNKNOWN, SYNC_REASON_USER_INITIATED};

const CONTACTS_BULK: usize = 100;
const MAX_FRIEND_PAGES: usize = 100;
const MAX_MENTIONS: usize = 20;
const USER_TYPE_BOT: i64 = 2;

const CONTACTS_OFF: &str = "the friend list is not available yet on LINE for Android: the app reads it from its \
local contact table, filled by the full sync's contact category. The MCP server runs it in the background (SDK: \
listen()); try again when line_login_status shows sync.full_sync done";

const UNKNOWN_LABELS: [(&str, &str); 19] = [
    ("", "Unknown"),
    ("ja", "Unknown"),
    ("de", "Unbekannt"),
    ("th", "Unknown"),
    ("vi", "Unknown"),
    ("in", "Tidak Diketahui"),
    ("ko", "Unknown"),
    ("ar", "غير معروف"),
    ("fr", "Inconnu"),
    ("tr", "Bilinmiyor"),
    ("es", "desconocido"),
    ("ms", "Tidak diketahui"),
    ("it", "Sconosciuto"),
    ("ru", "Неизвестный"),
    ("zh_CN", "不明"),
    ("pt_BR", "Desconhecido"),
    ("es_ES", "desconocido"),
    ("pt_PT", "Desconhecido"),
    ("zh_TW", "不明"),
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MentionPart {
    Text(String),
    Mention(String),
    All,
}

pub fn unknown_label(locale: &str) -> &'static str {
    let normalized = locale.replace('-', "_");
    let (lang, country) = normalized.split_once('_').unwrap_or((&normalized, ""));
    let mut lang = lang.to_lowercase();
    let country = country.split('_').next().unwrap_or_default().to_uppercase();
    if lang == "id" {
        lang = "in".into();
    }
    let find = |key: &str| {
        UNKNOWN_LABELS
            .iter()
            .find(|(k, _)| *k == key)
            .map(|(_, v)| *v)
    };
    find(&format!("{lang}_{country}"))
        .or_else(|| find(&lang))
        .unwrap_or("Unknown")
}

pub fn contact_status(entry: &ThriftValue) -> &'static str {
    let entry = Some(entry);
    let friend = field(entry, 4);
    let block = field(entry, 5);
    let rec = field(entry, 6);
    let is_friend = has(friend, 1) || has(friend, 2);
    let blocked = field(block, 1).or_else(|| field(block, 2));
    if let Some(blocked) = blocked {
        if truthy(&raw(field(Some(blocked), 3))) {
            return "DELETED_BLOCKED";
        }
        return if is_friend {
            "BLOCKED"
        } else {
            "BLOCKED_RECOMMENDED"
        };
    }
    if is_friend {
        "FRIEND"
    } else if has(rec, 1) {
        "RECOMMENDED"
    } else {
        "UNSPECIFIED"
    }
}

pub fn contact_from_v3(entry: &ThriftValue) -> Map<String, Value> {
    let e = Some(entry);
    let profile = field(e, 3);
    let status = match field(profile, 4) {
        Some(v @ ThriftValue::Struct(_)) => text(field(Some(v), 1)),
        v => text(v),
    };
    let friend = field(e, 4);
    let detail = [field(friend, 1), field(friend, 2)]
        .into_iter()
        .find(|d| non_empty_struct(*d))
        .flatten();
    let block = field(e, 5);
    let user_type = raw(field(e, 2));
    let capable = user_type.as_i64() == Some(USER_TYPE_BOT);
    let str_or_null = |v: Option<String>| v.map_or(Value::Null, Value::from);
    [
        ("mid", str_or_null(text(field(e, 1)))),
        ("displayName", str_or_null(text(field(profile, 2)))),
        (
            "displayNameOverridden",
            str_or_null(text(field(detail, 3)).filter(|t| !t.is_empty())),
        ),
        (
            "statusMessage",
            str_or_null(status.filter(|t| !t.is_empty())),
        ),
        ("picturePath", str_or_null(text(field(profile, 3)))),
        ("pictureStatus", str_or_null(text(field(profile, 9)))),
        ("userType", user_type),
        ("capableBuddy", Value::Bool(capable)),
        (
            "isFriend",
            Value::Bool(non_empty_struct(friend) && !has(friend, 3)),
        ),
        (
            "isBlocked",
            Value::Bool(non_empty_struct(block) && !has(block, 3)),
        ),
        ("favoriteTime", raw(field(detail, 4))),
        ("hidden", raw(field(detail, 6))),
        ("contactStatus", contact_status(entry).into()),
    ]
    .into_iter()
    .filter(|(_, v)| !v.is_null())
    .map(|(k, v)| (k.to_string(), v))
    .collect()
}

impl Talk {
    fn relation(
        &self,
        method: &str,
        request: Vec<(i16, ThriftValue)>,
    ) -> Result<Option<ThriftValue>> {
        Ok(self
            .session
            .call_path(RELATION_PATH, method, &[(1, st(request))])?)
    }

    pub fn get_user_friend_ids(&self, full_sync: bool) -> Result<Vec<String>> {
        if !full_sync {
            return Err(no_full_sync("getUserFriendIds", "", "listing all friends"));
        }
        let mut mids: Vec<String> = Vec::new();
        let mut token: Option<String> = None;
        for _ in 0..MAX_FRIEND_PAGES {
            let request = token.take().map(|t| vec![(1, s(t))]).unwrap_or_default();
            let res = self.relation("getUserFriendIds", request)?;
            mids.extend(
                items(field(res.as_ref(), 1))
                    .iter()
                    .filter_map(|m| text(Some(m))),
            );
            token = text(field(res.as_ref(), 2)).filter(|t| !t.is_empty());
            if token.is_none() {
                break;
            }
        }
        Ok(unique(mids.iter().map(String::as_str))
            .into_iter()
            .map(String::from)
            .collect())
    }

    pub fn get_all_contact_ids(&self) -> Result<Vec<String>> {
        Err(no_full_sync(
            "getUserFriendIds (it has no getAllContactIds)",
            "",
            "listing all friends",
        ))
    }

    pub fn get_contacts_v3(
        &self,
        mids: &[&str],
        sync_reason: i32,
    ) -> Result<Vec<(String, ThriftValue)>> {
        let mut out: Vec<(String, ThriftValue)> = Vec::new();
        for chunk in unique(mids.iter().copied()).chunks(CONTACTS_BULK) {
            let entries = chunk.iter().map(|m| st(vec![(1, s(*m))])).collect();
            let request = vec![
                (1, ThriftValue::List(CompactType::Struct, entries)),
                (2, ThriftValue::I32(sync_reason)),
                (3, ThriftValue::Bool(false)),
            ];
            let res = self.relation("getContactsV3", request)?;
            for entry in items(field(res.as_ref(), 1)) {
                let Some(mid) = text(field(Some(entry), 1)).filter(|m| !m.is_empty()) else {
                    continue;
                };
                match out.iter_mut().find(|(m, _)| *m == mid) {
                    Some(slot) => slot.1 = entry.clone(),
                    None => out.push((mid, entry.clone())),
                }
            }
        }
        Ok(out)
    }

    pub fn get_contacts(
        &self,
        mids: &[&str],
        sync_reason: Option<i32>,
    ) -> Result<Map<String, Value>> {
        let reason = sync_reason.unwrap_or(SYNC_REASON_USER_INITIATED);
        Ok(self
            .get_contacts_v3(mids, reason)?
            .into_iter()
            .map(|(mid, entry)| (mid, Value::Object(contact_from_v3(&entry))))
            .collect())
    }

    pub fn profile(&self) -> Result<Map<String, Value>> {
        Ok(self.local().profile()?.unwrap_or_default())
    }

    pub fn contacts(&self, mids: &[&str]) -> Result<Map<String, Value>> {
        let stored = self.local().section("contacts")?;
        Ok(unique(mids.iter().copied())
            .into_iter()
            .filter_map(|m| {
                stored
                    .get(m)
                    .filter(|c| truthy(c))
                    .map(|c| (m.to_string(), c.clone()))
            })
            .collect())
    }

    pub fn group_member_contacts(&self, mids: &[&str]) -> Result<Map<String, Value>> {
        let mut stored = self.local().section("contacts")?;
        let mids = unique(mids.iter().copied());
        let need: Vec<&str> = mids
            .iter()
            .copied()
            .filter(|m| !stored.contains_key(*m))
            .collect();
        if !need.is_empty() {
            let mut got = Map::new();
            for chunk in need.chunks(CONTACTS_BULK) {
                got.extend(self.get_contacts(chunk, Some(SYNC_REASON_UNKNOWN))?);
            }
            got.retain(|_, c| truthy(c));
            self.local()
                .put_many("contacts", got.iter().map(|(k, v)| (k.as_str(), v)))?;
            stored.extend(got);
        }
        Ok(mids
            .into_iter()
            .filter_map(|m| {
                stored
                    .get(m)
                    .filter(|c| truthy(c))
                    .map(|c| (m.to_string(), c.clone()))
            })
            .collect())
    }

    pub fn all_contact_ids(&self) -> Result<Vec<String>> {
        if !self.synced("contact")? {
            return Err(Error::Unsupported(CONTACTS_OFF.into()));
        }
        Ok(self
            .local()
            .section("contacts")?
            .into_iter()
            .filter(|(_, c)| c.get("contactStatus").and_then(Value::as_str) == Some("FRIEND"))
            .map(|(m, _)| m)
            .collect())
    }

    pub fn compose_mentions(&self, parts: &[MentionPart]) -> Result<(String, Map<String, Value>)> {
        let stored = self.local().section("contacts")?;
        let me = self.profile()?;
        let unknown = unknown_label(&self.session.rpc().config().locale);
        let name_of = |mid: &str| -> String {
            if mid == self.mid() {
                return me
                    .get("displayName")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string();
            }
            match stored.get(mid).filter(|c| truthy(c)) {
                Some(c) => ["displayName", "displayNameOverridden"]
                    .iter()
                    .find_map(|k| c.get(*k).and_then(Value::as_str).filter(|n| !n.is_empty()))
                    .unwrap_or(unknown)
                    .to_string(),
                None => unknown.to_string(),
            }
        };
        let mut text = String::new();
        let mut mentionees = Vec::new();
        for part in parts {
            let (label, target) = match part {
                MentionPart::Text(t) => {
                    text.push_str(t);
                    continue;
                }
                MentionPart::All => ("@All".to_string(), ("A", "1".to_string())),
                MentionPart::Mention(mid) => {
                    let name = name_of(mid);
                    let label = format!("@{}", if name.is_empty() { "Unknown" } else { &name });
                    (label, ("M", mid.clone()))
                }
            };
            let start = text.encode_utf16().count();
            let end = start + label.encode_utf16().count();
            text.push_str(&label);
            let mut entry = Map::new();
            entry.insert("S".into(), start.to_string().into());
            entry.insert("E".into(), end.to_string().into());
            entry.insert(target.0.into(), target.1.into());
            mentionees.push(Value::Object(entry));
            if !text.ends_with(' ') {
                text.push(' ');
            }
        }
        if mentionees.len() > MAX_MENTIONS {
            return Err(Error::Invalid(format!(
                "at most {MAX_MENTIONS} mentions per message"
            )));
        }
        let mut meta = Map::new();
        if !mentionees.is_empty() {
            meta.insert(
                "MENTION".into(),
                json!({"MENTIONEES": mentionees}).to_string().into(),
            );
        }
        Ok((text, meta))
    }
}
