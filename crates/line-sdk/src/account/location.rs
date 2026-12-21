use serde_json::{json, Map, Value};

use super::messages::merge;
use super::Account;
use crate::format::{chat_kind, iso_time, to_type, truthy};
use crate::{Error, Result};

impl Account {
    pub fn send_location(
        &self,
        chat_id: &str,
        latitude: f64,
        longitude: f64,
        title: Option<&str>,
        address: Option<&str>,
    ) -> Result<Value> {
        if chat_kind(chat_id) == "square" {
            return Err(Error::Value(
                "locations are not sent to Square chats".into(),
            ));
        }
        if !(-90.0..=90.0).contains(&latitude) || !(-180.0..=180.0).contains(&longitude) {
            return Err(Error::Value(
                "latitude must be within -90..90 and longitude within -180..180".into(),
            ));
        }
        let mut location = Map::new();
        for (key, value) in [("title", title), ("address", address)] {
            if let Some(v) = value.map(str::trim).filter(|v| !v.is_empty()) {
                location.insert(key.into(), v.into());
            }
        }
        location.insert("latitude".into(), latitude.into());
        location.insert("longitude".into(), longitude.into());
        let location = Value::Object(location);
        self.pacer.before_send(chat_id, "[location]");
        let res = self.talk.send_location(chat_id, location.clone())?;
        if truthy(res.get("id")) {
            let mut sent = json!({
                "to": chat_id, "toType": to_type(chat_id), "contentType": 15, "text": null,
                "contentMetadata": {}, "location": location,
            });
            merge(&mut sent, &res);
            sent["from"] = self.mid().into();
            sent["createdTime"] = self.sent_time(&res);
            self.remember_sent(chat_id, sent);
        }
        Ok(json!({
            "sent": true, "message_id": res.get("id").cloned().unwrap_or(Value::Null),
            "time": iso_time(res.get("createdTime")), "location": location,
        }))
    }
}
