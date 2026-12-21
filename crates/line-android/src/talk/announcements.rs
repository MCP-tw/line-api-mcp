use line_core::error::LineError;
use serde::Serialize;

use super::send::is_square;
use super::value::{field, int, is_struct, items, s, text};
use super::{Result, Talk};

const EMPTY_CODES: [i64; 4] = [0, 5, 9, 10];
const MAX_SHOWN: usize = 5;

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Announcement {
    pub seq: i64,
    #[serde(rename = "type")]
    pub kind: String,
    pub text: String,
    pub link: Option<String>,
    pub thumbnail: Option<String>,
    pub creator_mid: String,
    pub created_time: i64,
    pub delete_permission: String,
}

fn label(v: Option<i64>, names: &[&str]) -> String {
    let n = v.unwrap_or(0);
    usize::try_from(n)
        .ok()
        .and_then(|i| names.get(i))
        .map_or_else(
            || v.map_or("None".into(), |n| n.to_string()),
            |s| (*s).to_string(),
        )
}

impl Talk {
    pub fn get_chat_room_announcements(&self, chat: &str) -> Result<Vec<Announcement>> {
        let res = match self
            .session
            .call("getChatRoomAnnouncements", &[(2, s(chat))])
        {
            Ok(res) => res,
            Err(e)
                if e.native()
                    .is_some_and(|n| n.code.is_some_and(|c| EMPTY_CODES.contains(&c))) =>
            {
                return Ok(Vec::new())
            }
            Err(e) => return Err(e.into()),
        };
        let mut out: Vec<Announcement> = items(res.as_ref())
            .iter()
            .filter(|raw| is_struct(Some(raw)))
            .map(|raw| {
                let raw = Some(raw);
                let contents = field(raw, 3).filter(|c| is_struct(Some(c)));
                let non_empty = |id| text(field(contents, id)).filter(|t| !t.is_empty());
                Announcement {
                    seq: int(field(raw, 1)).unwrap_or(0),
                    kind: label(int(field(raw, 2)), &["message", "note", "channel"]),
                    text: non_empty(2).unwrap_or_default(),
                    link: non_empty(3),
                    thumbnail: non_empty(4),
                    creator_mid: text(field(raw, 4)).unwrap_or_default(),
                    created_time: int(field(raw, 5)).unwrap_or(0),
                    delete_permission: label(
                        int(field(raw, 6)),
                        &["anyone", "creator_only", "no_one"],
                    ),
                }
            })
            .collect();
        out.sort_by_key(|a| std::cmp::Reverse(a.seq));
        out.truncate(MAX_SHOWN);
        Ok(out)
    }

    pub fn get_announcements(&self, chat: &str) -> Result<Vec<Announcement>> {
        if is_square(chat) {
            return Err(LineError::new("Square chats are not supported for announcements").into());
        }
        if !chat.starts_with(['c', 'C']) {
            return Err(LineError::new("only group chats (C...) have announcements").into());
        }
        self.get_chat_room_announcements(chat)
    }
}
