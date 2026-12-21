use line_store::Package;
use serde_json::{json, Map, Value};

use super::media::Blob;
use super::messages::merge;
use super::Account;
use crate::cdn;
use crate::format::{chat_kind, iso_time, py_str, to_type, truthy};
use crate::{Error, Result};

const TEXT_TYPES: [i64; 2] = [7, 8];
const DAY_SECONDS: f64 = 86_400.0;

fn type_name(resource_type: Option<i64>) -> &'static str {
    match resource_type {
        Some(2) => "animation",
        Some(3) => "sound",
        Some(4) => "animation_sound",
        Some(5) => "popup",
        Some(6) => "popup_sound",
        Some(7) => "name_text",
        Some(8) => "per_sticker_text",
        _ => "static",
    }
}

fn stkopt(resource_type: Option<i64>) -> &'static str {
    match resource_type {
        Some(2) => "A",
        Some(3) => "S",
        Some(4) => "AS",
        Some(5) => "P",
        Some(6) => "PS",
        _ => "",
    }
}

fn given(v: Option<&str>) -> Option<&str> {
    v.filter(|s| !s.is_empty())
}

fn is_text(p: &Package) -> bool {
    p.resource_type.is_some_and(|t| TEXT_TYPES.contains(&t))
}

pub fn package_info(p: &Package) -> Map<String, Value> {
    let mut out = Map::new();
    out.insert("package_id".into(), p.package_id.clone().into());
    out.insert("name".into(), p.name.clone().unwrap_or_default().into());
    out.insert("version".into(), p.version.into());
    out.insert("type".into(), type_name(p.resource_type).into());
    if is_text(p) {
        out.insert("sendable".into(), false.into());
    }
    out
}

pub fn sticker_meta(p: &Package, sticker_id: &str) -> Map<String, Value> {
    let mut meta = Map::new();
    meta.insert("STKPKGID".into(), p.package_id.clone().into());
    meta.insert("STKVER".into(), p.version.unwrap_or(0).to_string().into());
    meta.insert("STKID".into(), sticker_id.into());
    let opt = stkopt(p.resource_type);
    if !opt.is_empty() {
        meta.insert("STKOPT".into(), opt.into());
    }
    if !p.hash.is_empty() {
        meta.insert("STKHASH".into(), p.hash.clone().into());
    }
    meta
}

fn described(item: &mut Map<String, Value>, description: Option<String>) {
    match description {
        Some(d) => item.insert("description".into(), d.into()),
        None => item.insert("described".into(), false.into()),
    };
}

impl Account {
    fn owned(&self, refresh: bool) -> Result<Vec<Package>> {
        let stickers = self.store().stickers();
        let rows = if refresh {
            Vec::new()
        } else {
            stickers.owned(self.mid())?
        };
        if !rows.is_empty() {
            return Ok(rows);
        }
        self.pacer.before_action();
        let fetched = self
            .talk
            .get_owned_product_summaries()
            .map_err(|e| match e.native() {
                Some(n) => Error::line(format!("could not list the owned stickers: {n}")),
                None => e.into(),
            })?;
        let packages: Vec<Package> = fetched
            .into_iter()
            .map(|p| Package {
                package_id: p.package_id,
                name: p.name,
                version: p.version,
                hash: p.hash,
                resource_type: p.resource_type,
                granted_by_default: p.granted_by_default,
                valid_until: p.valid_until,
                availability: p.availability,
                fetched_at: None,
            })
            .collect();
        stickers.save_owned(self.mid(), &packages)?;
        Ok(stickers.owned(self.mid())?)
    }

    pub fn owned_package(&self, package_id: &str) -> Result<Package> {
        for refresh in [false, true] {
            if let Some(p) = self
                .owned(refresh)?
                .into_iter()
                .find(|p| p.package_id == package_id)
            {
                return Ok(p);
            }
        }
        Err(Error::Lookup(format!(
            "package {package_id} is not among the owned stickers (line_list_owned_stickers)"
        )))
    }

    fn description(&self, pkg: &str, sid: &str) -> Result<Option<String>> {
        Ok(self.store().stickers().description(pkg, sid)?)
    }

    pub fn list_owned_stickers(&self, refresh: bool) -> Result<Value> {
        let packages: Vec<Value> = self
            .owned(refresh)?
            .iter()
            .map(|p| Value::Object(package_info(p)))
            .collect();
        Ok(json!({"packages": packages}))
    }

    pub fn list_package_stickers(&self, package_id: &str) -> Result<Value> {
        let mut p = self.owned_package(package_id)?;
        let stickers = self.store().stickers();
        let mut ids = stickers.package_stickers(&p.package_id)?;
        if ids.is_empty() {
            self.pacer.before_action();
            let config = self.session().rpc().config();
            let info = cdn::fetch_product_info(
                &*self.cdn,
                config,
                &p.package_id,
                p.version.unwrap_or(0),
                &p.hash,
            )?;
            if info.stickers.is_empty() {
                return Err(Error::Lookup("the package lists no stickers".into()));
            }
            ids = info.stickers;
            stickers.save_package_stickers(&p.package_id, &ids, Some(&info.title))?;
            if let Some(stored) = stickers.package(self.mid(), &p.package_id)? {
                p = stored;
            }
        }
        let descriptions = stickers.descriptions()?;
        let list: Vec<Value> = ids
            .iter()
            .map(|sid| {
                let mut item = Map::new();
                item.insert("sticker_id".into(), sid.clone().into());
                described(
                    &mut item,
                    descriptions
                        .get(&(p.package_id.clone(), sid.clone()))
                        .cloned(),
                );
                Value::Object(item)
            })
            .collect();
        let mut out = package_info(&p);
        out.insert("stickers".into(), list.into());
        Ok(Value::Object(out))
    }

    pub fn list_frequent_stickers(&self, limit: i64, days: Option<i64>) -> Result<Value> {
        let since = days
            .filter(|d| *d != 0)
            .map(|d| ((self.session().now() - d as f64 * DAY_SECONDS) * 1000.0) as i64);
        let rows = self.db().own_sticker_usage(limit, since)?;
        let stickers = self.store().stickers();
        let descriptions = stickers.descriptions()?;
        let owned = stickers.owned(self.mid())?;
        let mut out = Vec::new();
        for row in rows {
            let mut item = Map::new();
            item.insert("package_id".into(), row.package_id.clone().into());
            item.insert("sticker_id".into(), row.sticker_id.clone().into());
            item.insert("count".into(), row.count.into());
            item.insert(
                "last_used".into(),
                iso_time(Some(&row.last_used_ms.into())).into(),
            );
            described(
                &mut item,
                descriptions
                    .get(&(row.package_id.clone(), row.sticker_id.clone()))
                    .cloned(),
            );
            let pkg = owned.iter().find(|p| p.package_id == row.package_id);
            if !owned.is_empty() {
                item.insert("owned".into(), pkg.is_some().into());
            }
            if let Some(name) = pkg.and_then(|p| p.name.clone()).filter(|n| !n.is_empty()) {
                item.insert("package_name".into(), name.into());
            }
            out.push(Value::Object(item));
        }
        Ok(json!({"stickers": out}))
    }

    pub fn send_sticker(
        &self,
        chat_id: &str,
        package_id: &str,
        sticker_id: &str,
        reply_to_message_id: Option<&str>,
    ) -> Result<Value> {
        if chat_kind(chat_id) == "square" {
            return Err(Error::Value("stickers are not sent to Square chats".into()));
        }
        let p = self.owned_package(package_id)?;
        if is_text(&p) {
            return Err(Error::Value(
                "this sticker package needs text typed by the user (text stickers); not supported"
                    .into(),
            ));
        }
        let stickers = self.store().stickers();
        if !stickers
            .package_stickers(&p.package_id)?
            .iter()
            .any(|s| s == sticker_id)
        {
            self.list_package_stickers(&p.package_id)?;
            if !stickers
                .package_stickers(&p.package_id)?
                .iter()
                .any(|s| s == sticker_id)
            {
                return Err(Error::Lookup(format!(
                    "sticker {sticker_id} is not in package {} (line_list_package_stickers)",
                    p.package_id
                )));
            }
        }
        let meta = sticker_meta(&p, sticker_id);
        self.pacer.before_send(chat_id, "[sticker]");
        let reply = reply_to_message_id.filter(|r| !r.is_empty());
        let res = self.talk.send_sticker(chat_id, meta.clone(), reply)?;
        if truthy(res.get("id")) {
            let mut sent = json!({
                "to": chat_id, "toType": to_type(chat_id), "contentType": 7, "text": null, "contentMetadata": meta,
            });
            merge(&mut sent, &res);
            sent["from"] = self.mid().into();
            sent["createdTime"] = self.sent_time(&res);
            if let Some(r) = reply {
                sent["relatedMessageId"] = r.into();
            }
            self.remember_sent(chat_id, sent);
        }
        Ok(json!({
            "sent": true, "message_id": res.get("id").cloned().unwrap_or(Value::Null),
            "time": iso_time(res.get("createdTime")), "package_id": p.package_id, "sticker_id": sticker_id,
        }))
    }

    pub fn get_sticker_image(
        &self,
        chat_id: Option<&str>,
        message_id: Option<&str>,
        package_id: Option<&str>,
        sticker_id: Option<&str>,
    ) -> Result<Blob> {
        let (chat_id, message_id, package_id, sticker_id) = (
            given(chat_id),
            given(message_id),
            given(package_id),
            given(sticker_id),
        );
        let by_message = chat_id.is_some() || message_id.is_some();
        let by_package = package_id.is_some() || sticker_id.is_some();
        if by_message == by_package
            || (by_message && (chat_id.is_none() || message_id.is_none()))
            || (by_package && (package_id.is_none() || sticker_id.is_none()))
        {
            return Err(Error::Value(
                "give chat_id + message_id, or package_id + sticker_id".into(),
            ));
        }
        let meta = match (package_id, sticker_id, chat_id, message_id) {
            (Some(pkg), Some(sid), _, _) => {
                let p = self.owned_package(pkg)?;
                if is_text(&p) {
                    return Err(Error::NotImplemented(
                        "text stickers are drawn from templates by the app; there is no image to fetch".into(),
                    ));
                }
                sticker_meta(&p, sid)
            }
            (_, _, Some(chat), Some(id)) => {
                let msg = match self.find_message(chat, id)? {
                    Some(m) => Some(m),
                    None => self.db().message_by_id(chat, id)?,
                };
                let Some(msg) = msg else {
                    return Err(Error::Lookup(
                        "message not found in the latest messages; read it first with get_messages"
                            .into(),
                    ));
                };
                if msg.get("contentType").and_then(Value::as_i64) != Some(7) {
                    return Err(Error::Value("message is not a sticker".into()));
                }
                msg.get("contentMetadata")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default()
            }
            _ => unreachable!(),
        };
        let field = |k: &str| meta.get(k).map_or_else(String::new, py_str);
        let (pkg, sid) = (field("STKPKGID"), field("STKID"));
        let mut info = Map::new();
        info.insert("package_id".into(), pkg.clone().into());
        info.insert("sticker_id".into(), sid.clone().into());
        if let Some(d) = self.description(&pkg, &sid)? {
            info.insert("description".into(), d.into());
        }
        if let Some(cached) = self.store().stickers().image(&pkg, &sid)? {
            info.insert("cached".into(), true.into());
            return Ok(Blob {
                info,
                data: cached.data,
            });
        }
        self.pacer.before_action();
        let (data, animated) = cdn::fetch(&*self.cdn, self.session().rpc().config(), &meta)?;
        self.store()
            .stickers()
            .save_image(&pkg, &sid, &data, ".png")?;
        info.insert("cached".into(), false.into());
        info.insert("animated".into(), animated.into());
        Ok(Blob { info, data })
    }

    pub fn describe_sticker(
        &self,
        package_id: &str,
        sticker_id: &str,
        description: &str,
    ) -> Result<String> {
        Ok(self
            .store()
            .stickers()
            .describe(package_id, sticker_id, description)?)
    }
}
