use serde_json::{json, Value};

use super::model::Reaction;
use super::{field, int, text};
use crate::{Error, Result};

const PREDEFINED_REACTION: [(i64, &str); 6] = [
    (2, "nice"),
    (3, "love"),
    (4, "fun"),
    (5, "amazing"),
    (6, "sad"),
    (7, "omg"),
];

pub fn paid_reaction_json(
    product_id: &str,
    emoji_id: &str,
    resource_type: i64,
    version: i64,
) -> String {
    json!({"paidReactionType": {"productId": product_id, "emojiId": emoji_id,
                                "resourceType": resource_type, "version": version}})
    .to_string()
}

pub fn message_reactions(message: &Value) -> Result<Vec<Reaction>> {
    let mut out = Vec::new();
    for gf in message
        .get("reactions")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let member = text(field(gf, 1, "fromUserMid")).unwrap_or_default();
        let at = int(field(gf, 2, "atMillis"));
        let hf = field(gf, 3, "reactionType");
        let predefined = hf
            .and_then(|h| field(h, 1, "predefinedReactionType"))
            .filter(|v| !v.is_null());
        let paid = hf
            .and_then(|h| field(h, 2, "paidReactionType"))
            .filter(|v| !v.is_null());
        if let Some(pre) = predefined {
            let code = int(Some(pre));
            let kind = PREDEFINED_REACTION
                .iter()
                .find(|(c, _)| *c == code)
                .map(|(_, k)| *k)
                .ok_or_else(|| {
                    Error::Invalid(format!("unknown predefined reaction type {code}"))
                })?;
            out.push(Reaction {
                member_id: member,
                reaction_time_millis: at,
                reaction_type: kind.into(),
                custom_reaction: None,
            });
        } else if let Some(paid) = paid {
            let rt = int(field(paid, 3, "resourceType"));
            let custom = paid_reaction_json(
                &text(field(paid, 1, "productId")).unwrap_or_else(|| "None".into()),
                &text(field(paid, 2, "emojiId")).unwrap_or_else(|| "None".into()),
                if matches!(rt, 1 | 2) { rt } else { 1 },
                int(field(paid, 4, "version")),
            );
            out.push(Reaction {
                member_id: member,
                reaction_time_millis: at,
                reaction_type: String::new(),
                custom_reaction: Some(custom),
            });
        }
    }
    Ok(out)
}
