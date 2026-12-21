use line_core::thrift::ThriftValue;
use line_store::Messages;
use serde_json::Value;

use super::raw::{field, int, items, json_int, json_truthy};
use super::Result;
use crate::structs::convert_struct;

const GLOBAL: [(i64, &str); 35] = [
    (26, "AGREEMENTS"),
    (42, "HOME_SEASONAL_EFFECT"),
    (55, "AI_FRIENDS"),
    (41, "HOME_SAFETYCHECK"),
    (37, "HOME_SERVICE_LIST"),
    (27, "INSTANT_NEWS"),
    (10, "CALLRATE"),
    (6, "LEGY_CONNECTION_INFO"),
    (4, "CHANNEL_INFO_REFRESH"),
    (1, "NOTICE"),
    (57, "PREMIUM_PRODUCT_DEFINITION"),
    (25, "CHAT_APP_SYNC"),
    (7, "OFFICIAL_ACCOUNT_NEW"),
    (44, "CHATROOM_CONTENT_METADATA_TAG_DRIVEN_EFFECT"),
    (51, "NEWS_ROW_TAB"),
    (31, "CHATROOM_CONTINUOUS_EFFECT"),
    (23, "NEWSTAB_NEW_INFO"),
    (32, "CHATROOM_KEYWORD_DRIVEN_EFFECT"),
    (33, "CLEAR_SEARCH_INDEX"),
    (35, "PAY_RULE_UPDATED"),
    (54, "CMS_POPUPMETAS_UPDATED"),
    (36, "SMART_CH"),
    (56, "COMMERCE_TW_TAB"),
    (11, "CONFIGURATION"),
    (43, "OPENCHAT_MAIN"),
    (58, "DATAMODE"),
    (12, "STICON"),
    (24, "SUGGEST_DICTIONARIES_V2"),
    (21, "EXTENDED_PROFILE"),
    (47, "FONTMETAS_UPDATED"),
    (15, "USER_SETTINGS"),
    (59, "GCS_CONSUMABLE_BADGE"),
    (53, "GCS_REFRESH_ALL"),
    (39, "WALLET_TAB_REFRESH"),
    (52, "GCS_REFRESH"),
];
const INDIVIDUAL: [(i64, &str); 7] = [
    (131072, "HOME_NOTIFICATION_ITEM_EXIST"),
    (16777216, "AI_FRIENDS_EVENT_EXIST"),
    (33554432, "CALENDAR_ITEM_EXIST"),
    (128, "OTOGROUP_ITEM_EXIST"),
    (32768, "SMARTCH_UPDATED"),
    (67108864, "WALLET_NOTIFICATION_ITEM_EXIST"),
    (256, "GROUPHOME_NEW_ITEM_EXIST"),
];

fn lookup(table: &[(i64, &'static str)], key: i64) -> Option<&'static str> {
    table.iter().find(|(k, _)| *k == key).map(|(_, v)| *v)
}

pub fn uen_execution_time(
    event: &Value,
    now_ms: i64,
    rand: &mut impl FnMut(i64, i64) -> i64,
) -> i64 {
    let min = json_int(event.get("minDelayInMinutes")) * 60000;
    let mut max = json_int(event.get("maxDelayInMinutes")) * 60000;
    if json_truthy(event.get("maxDelayHardLimit")) {
        max = (json_int(event.get("createTimeMillis")) + max - now_ms).max(0);
    }
    if min < max {
        max = rand(min, max);
    }
    now_ms + max
}

pub fn random_between(low: i64, high: i64) -> i64 {
    let mut buf = [0u8; 8];
    getrandom::fill(&mut buf).expect("system randomness");
    low + (u64::from_le_bytes(buf) % (high - low) as u64) as i64
}

pub fn store_universal_events(
    messages: &Messages,
    operation_response: &ThriftValue,
    now_ms: i64,
    rand: &mut impl FnMut(i64, i64) -> i64,
) -> Result<()> {
    let individual = field(operation_response, 4).filter(|v| matches!(v, ThriftValue::Struct(_)));
    let global = field(operation_response, 3).filter(|v| matches!(v, ThriftValue::Struct(_)));
    let mut individual_revision = None;
    let mut global_revision = None;
    if let Some(ind) = individual {
        individual_revision = Some(field(ind, 2).and_then(int).unwrap_or(0));
        for bit in items(field(ind, 1)) {
            if let Some(key) = int(bit).and_then(|b| lookup(&INDIVIDUAL, b)) {
                messages.put_uen_job(key, 0)?;
            }
        }
    }
    if let Some(glob) = global {
        global_revision = Some(field(glob, 2).and_then(int).unwrap_or(0));
        if let Some(ThriftValue::Map(_, _, events)) = field(glob, 1) {
            for (t, ev) in events {
                let Some(key) = int(t).and_then(|t| lookup(&GLOBAL, t)) else {
                    continue;
                };
                let ev = convert_struct(ev, "GlobalEvent");
                messages.put_uen_job(key, uen_execution_time(&ev, now_ms, rand))?;
            }
        }
    }
    if individual_revision.is_some() || global_revision.is_some() {
        messages.update_sync_state(|s| {
            if let Some(r) = individual_revision {
                s.individual_revision = r;
            }
            if let Some(r) = global_revision {
                s.global_revision = r;
            }
        })?;
    }
    Ok(())
}
