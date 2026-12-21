use std::collections::BTreeMap;

use line_core::thrift::{CompactType, Fields, ThriftValue};

use super::{Result, Session};
use crate::config::USER_SETTING_PATH;
use crate::transport::NativeError;

pub const BULK_SETTING_KEYS: [&str; 19] = [
    "sticker.preview",
    "googleassistant.sync.address.book",
    "googleassistant.recommendation.sync.shown",
    "theme.currentid",
    "chat.effect.enabled",
    "chat.swipetoreply.enabled",
    "chat.autobackup.frequency",
    "chat.silentmessage",
    "account.login.emailpassword.allowed",
    "account.login.channel.twofactor.forced",
    "chat.scrollpreview.enabled",
    "sticker.keyboard.order",
    "sticon.keyboard.order",
    "hometab.effect.enabled",
    "chat.ai.talk.suggestions.communication.agreement",
    "chat.calendarhyperlink.enabled",
    "calendar.scheduling.agent.enabled",
    "premium.appicon",
    "premium.appfont.fontid",
];
const BULK_SETTING_CHUNK: usize = 32;
const SETTING_VALUE_FIELDS: std::ops::RangeInclusive<i16> = 1..=13;
const E2EE_ENABLE_FIELD: i16 = 61;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Configurations {
    pub revision: Option<i64>,
    pub config_map: BTreeMap<String, String>,
}

fn java_string_hash(s: &str) -> i32 {
    s.encode_utf16().fold(0i32, |h, unit| {
        h.wrapping_mul(31).wrapping_add(i32::from(unit))
    })
}

fn java_setting_key_hash(key: &str) -> i32 {
    [1231, java_string_hash(key), 1237]
        .into_iter()
        .fold(1i32, |h, e| h.wrapping_mul(31).wrapping_add(e))
}

fn java_hash_order<'a>(items: &[&'a str], hash: impl Fn(&str) -> i32) -> Vec<&'a str> {
    let mut unique: Vec<&str> = Vec::new();
    let mut cap = 16;
    for &item in items {
        if !unique.contains(&item) {
            unique.push(item);
            if unique.len() > cap * 3 / 4 {
                cap *= 2;
            }
        }
    }
    let bucket = |k: &str| {
        let h = hash(k) as u32;
        ((h ^ (h >> 16)) as usize) & (cap - 1)
    };
    let mut indexed: Vec<(usize, usize, &str)> = unique
        .iter()
        .enumerate()
        .map(|(i, k)| (bucket(k), i, *k))
        .collect();
    indexed.sort();
    indexed.into_iter().map(|(_, _, k)| k).collect()
}

pub fn bulk_setting_chunks<'a>(keys: &[&'a str]) -> Vec<Vec<&'a str>> {
    java_hash_order(keys, java_string_hash)
        .chunks(BULK_SETTING_CHUNK)
        .map(|chunk| java_hash_order(chunk, java_setting_key_hash))
        .collect()
}

fn field(fields: &[(i16, ThriftValue)], id: i16) -> Option<&ThriftValue> {
    fields.iter().rev().find(|(f, _)| *f == id).map(|(_, v)| v)
}

fn struct_field(v: Option<&ThriftValue>, id: i16) -> Option<&ThriftValue> {
    match v? {
        ThriftValue::Struct(fields) => field(fields, id),
        _ => None,
    }
}

fn text(v: &ThriftValue) -> String {
    match v {
        ThriftValue::String(s) => s.clone(),
        ThriftValue::Binary(b) => String::from_utf8_lossy(b).into_owned(),
        other => format!("{other:?}"),
    }
}

fn has_value(g: &ThriftValue) -> bool {
    let ThriftValue::Struct(fields) = g else {
        return false;
    };
    if field(fields, 1).is_none() {
        return false;
    }
    match struct_field(struct_field(Some(g), 1), 1) {
        Some(ThriftValue::Struct(p)) => p.iter().any(|(id, _)| SETTING_VALUE_FIELDS.contains(id)),
        _ => false,
    }
}

impl Session {
    pub fn bulk_get_settings(&self) -> Result<BTreeMap<String, ThriftValue>> {
        let mut out = BTreeMap::new();
        for chunk in bulk_setting_chunks(&BULK_SETTING_KEYS) {
            let entries = chunk
                .iter()
                .map(|k| ThriftValue::Struct(vec![(1, ThriftValue::String(k.to_string()))]))
                .collect();
            let request =
                ThriftValue::Struct(vec![(1, ThriftValue::Set(CompactType::Struct, entries))]);
            let res = self.call_path(USER_SETTING_PATH, "bulkGetSetting", &[(2, request)])?;
            let values = match struct_field(res.as_ref(), 1) {
                Some(ThriftValue::Map(_, _, entries)) => entries.clone(),
                _ => Vec::new(),
            };
            let mut bad: Vec<String> = values
                .iter()
                .filter(|(_, g)| !has_value(g))
                .map(|(k, _)| text(k))
                .collect();
            if !bad.is_empty() {
                bad.sort();
                let message = format!("Failed to download settings: {}", bad.join(", "));
                return Err(NativeError::new("bulkGetSetting", None, message).into());
            }
            out.extend(values.into_iter().map(|(k, v)| (text(&k), v)));
        }
        Ok(out)
    }

    pub fn get_configurations(&self, sync_reason: i32) -> Result<Configurations> {
        let revision = self.config().revision;
        let country = self.rpc.config().locale_country(None);
        let s = |v: &str| ThriftValue::String(v.to_string());
        let res = self.call(
            "getConfigurations",
            &[
                (2, ThriftValue::I64(revision)),
                (3, s("")),
                (4, s("")),
                (5, s(&country)),
                (6, s("")),
                (7, ThriftValue::I32(sync_reason)),
            ],
        )?;
        let revision = match struct_field(res.as_ref(), 1) {
            Some(ThriftValue::I64(n)) => Some(*n),
            Some(ThriftValue::I32(n)) => Some(i64::from(*n)),
            _ => None,
        };
        let config_map: BTreeMap<String, String> = match struct_field(res.as_ref(), 2) {
            Some(ThriftValue::Map(_, _, entries)) => {
                entries.iter().map(|(k, v)| (text(k), text(v))).collect()
            }
            _ => BTreeMap::new(),
        };
        self.config()
            .apply_configurations(revision.unwrap_or(0), &config_map)?;
        Ok(Configurations {
            revision,
            config_map,
        })
    }

    pub fn get_settings(&self, sync_reason: i32) -> Result<Fields> {
        let fields = match self.call("getSettings", &[(1, ThriftValue::I32(sync_reason))])? {
            Some(ThriftValue::Struct(fields)) => fields,
            _ => Vec::new(),
        };
        let enabled = matches!(
            field(&fields, E2EE_ENABLE_FIELD),
            Some(ThriftValue::Bool(true))
        );
        self.config().set_e2ee_enable(enabled)?;
        Ok(fields)
    }
}
