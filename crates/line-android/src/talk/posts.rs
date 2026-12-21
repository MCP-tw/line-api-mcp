use line_core::error::LineError;
use serde_json::{json, Map, Value};

use super::legy::{urlencode, Method};
use super::{Result, Talk};
use crate::config::LegyService;

pub const LIKE_TYPES: [(&str, &str); 6] = [
    ("good", "1003"),
    ("love", "1001"),
    ("funny", "1002"),
    ("amazing", "1004"),
    ("sad", "1006"),
    ("surprised", "1005"),
];

fn require(value: &str, name: &str) -> Result<()> {
    if value.is_empty() {
        return Err(LineError::new(format!("{name} is required")).into());
    }
    Ok(())
}

impl Talk {
    fn post_api(
        &self,
        op: &str,
        home_id: &str,
        path_and_query: &str,
        body: Option<&Value>,
    ) -> Result<Map<String, Value>> {
        self.legy_api(
            op,
            LegyService::for_home(home_id),
            path_and_query,
            Method::Post(body),
            &[],
        )
    }

    pub fn create_post(&self, home_id: &str, text: &str) -> Result<Map<String, Value>> {
        require(home_id, "homeId")?;
        if home_id.starts_with('u') && home_id != self.mid() {
            return Err(LineError::new("Not support oto").into());
        }
        let query = urlencode(&[("homeId", home_id), ("sourceType", "TIMELINE")]);
        let body = json!({
            "postInfo": {"readPermission": {"type": "ALL", "gids": []}},
            "contents": {
                "contentsStyle": {
                    "textStyle": {
                        "textSizeMode": "NORMAL",
                        "backgroundColor": "#FFFFFF",
                        "textAnimation": "NONE",
                    },
                    "mediaStyle": {"displayType": "GRID_1_A"},
                },
                "stickers": [],
                "locations": [],
                "media": [],
                "text": text,
            },
        });
        self.post_api(
            "createPost",
            home_id,
            &format!("/api/v57/post/create.json?{query}"),
            Some(&body),
        )
    }

    pub fn update_post(
        &self,
        home_id: &str,
        post_id: &str,
        text: &str,
    ) -> Result<Map<String, Value>> {
        require(home_id, "homeId")?;
        require(post_id, "postId")?;
        let query = urlencode(&[("homeId", home_id)]);
        let body = json!({
            "postInfo": {
                "postId": post_id,
                "editableContents": ["ALL"],
                "readPermission": {"homeID": home_id},
            },
            "contents": {
                "sticonMetas": [],
                "contentsStyle": {
                    "textStyle": {"textSizeMode": "NORMAL", "textAnimation": "NONE"},
                    "stickerStyle": {"backgroundColor": "#FFFFFF"},
                    "mediaStyle": {},
                },
                "stickers": [],
                "textMeta": [],
                "locations": [],
                "media": [],
                "text": text,
            },
        });
        self.post_api(
            "updatePost",
            home_id,
            &format!("/api/v57/post/update.json?{query}"),
            Some(&body),
        )
    }

    pub fn delete_post(&self, home_id: &str, post_id: &str) -> Result<Map<String, Value>> {
        require(home_id, "homeId")?;
        require(post_id, "postId")?;
        let query = urlencode(&[("homeId", home_id), ("postId", post_id)]);
        self.post_api(
            "deletePost",
            home_id,
            &format!("/api/v57/post/delete.json?{query}"),
            None,
        )
    }

    pub fn like_post(
        &self,
        home_id: &str,
        post_id: &str,
        like: &str,
    ) -> Result<Map<String, Value>> {
        require(home_id, "homeId")?;
        require(post_id, "postId")?;
        let Some((_, like_type)) = LIKE_TYPES.iter().find(|(name, _)| *name == like) else {
            let names: Vec<&str> = LIKE_TYPES.iter().map(|(n, _)| *n).collect();
            return Err(LineError::new(format!("like must be one of {}", names.join(", "))).into());
        };
        let query = urlencode(&[("homeId", home_id)]);
        let body = json!({"sourceType": "TIMELINE", "likeType": like_type, "contentId": post_id});
        self.legy_api(
            "likePost",
            LegyService::Note,
            &format!("/api/v57/like/create.json?{query}"),
            Method::Post(Some(&body)),
            &[],
        )
    }

    pub fn share_post(
        &self,
        home_id: &str,
        post_id: &str,
        chat: &str,
    ) -> Result<Map<String, Value>> {
        require(home_id, "homeId")?;
        require(post_id, "postId")?;
        require(chat, "chatMid")?;
        let body = json!({"postId": post_id, "receiveMids": [chat]});
        self.post_api(
            "sharePost",
            home_id,
            "/api/v57/post/sendPostToTalk.json",
            Some(&body),
        )
    }
}
