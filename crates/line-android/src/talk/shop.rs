use line_core::thrift::ThriftValue;
use serde::Serialize;

use super::value::{field, int, items, py_str, s, st, text, truthy};
use super::{Result, Talk};
use crate::config::SHOP_PATH;

const PAGE: i32 = 100;
const MAX_PAGES: usize = 100;

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct OwnedProduct {
    pub package_id: String,
    pub name: Option<String>,
    pub version: Option<i64>,
    pub hash: String,
    pub resource_type: Option<i64>,
    pub granted_by_default: bool,
    pub valid_until: Option<i64>,
    pub availability: Option<i64>,
}

impl Talk {
    pub(super) fn region_code(&self) -> Result<String> {
        let local = self
            .local()
            .profile()?
            .and_then(|p| p.get("regionCode").filter(|v| truthy(v)).cloned());
        Ok(match local {
            Some(v) => py_str(&v),
            None => self.session.profile_region_code().unwrap_or_default(),
        })
    }

    pub fn get_owned_product_summaries(&self) -> Result<Vec<OwnedProduct>> {
        let language = self.session.rpc().config().shop_language(None);
        let region = self.region_code()?;
        let mut out = Vec::new();
        let mut offset = 0;
        for _ in 0..MAX_PAGES {
            let params = [
                (2, s("stickershop")),
                (3, ThriftValue::I32(offset)),
                (4, ThriftValue::I32(PAGE)),
                (
                    5,
                    st(vec![(1, s(language.as_str())), (2, s(region.as_str()))]),
                ),
            ];
            let res = self
                .session
                .call_path(SHOP_PATH, "getOwnedProductSummaries", &params)?;
            let page = items(field(res.as_ref(), 1));
            for it in page {
                let it = Some(it);
                let Some(package_id) = text(field(it, 1)).filter(|id| !id.is_empty()) else {
                    continue;
                };
                let sticker = field(field(it, 93), 1);
                out.push(OwnedProduct {
                    package_id,
                    name: text(field(it, 11)),
                    version: int(field(it, 21)),
                    hash: text(field(sticker, 3)).unwrap_or_default(),
                    resource_type: int(field(sticker, 5)),
                    granted_by_default: int(field(it, 32)).is_some_and(|v| v != 0),
                    valid_until: int(field(it, 94)),
                    availability: int(field(it, 97)),
                });
            }
            let answered = int(field(res.as_ref(), 2)).unwrap_or(0);
            let total = int(field(res.as_ref(), 3)).unwrap_or(0);
            if page.is_empty() || total - answered <= i64::from(PAGE) {
                break;
            }
            offset += page.len() as i32;
        }
        Ok(out)
    }
}
