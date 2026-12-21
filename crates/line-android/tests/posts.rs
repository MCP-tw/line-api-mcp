mod common;

use common::{legy_headers, Account, Reply, ME};
use serde_json::json;

const GROUP: &str = "c0123456789abcdef0123456789abcdef";
const HOST: &str = "https://legy.line-apps.com";
const MYHOME: &str = "1341209850";
const NOTE: &str = "1655599932";
const SQUARE_NOTE: &str = "1657618623";

fn account(replies: usize) -> Account {
    let a = Account::new((0..replies).map(|_| Reply::ok(json!({}))).collect());
    a.seed_channels(&[MYHOME, NOTE, SQUARE_NOTE]);
    a
}

fn with_length(channel: &str, body: &str) -> Vec<(String, String)> {
    let mut h = legy_headers(channel, &[]);
    h.push(("content-length".into(), body.len().to_string()));
    h
}

#[test]
fn create_post_matches_linejs() {
    let a = account(2);
    let talk = a.talk();
    talk.create_post(GROUP, "hello 世界").unwrap();
    talk.create_post(ME, "mine").unwrap();
    let sent = a.rpc.sent();
    let body = r##"{"postInfo":{"readPermission":{"type":"ALL","gids":[]}},"contents":{"contentsStyle":{"textStyle":{"textSizeMode":"NORMAL","backgroundColor":"#FFFFFF","textAnimation":"NONE"},"mediaStyle":{"displayType":"GRID_1_A"}},"stickers":[],"locations":[],"media":[],"text":"hello 世界"}}"##;
    assert_eq!(sent[0].kind, "post");
    assert_eq!(
        sent[0].target,
        format!("{HOST}/mh/api/v57/post/create.json?homeId={GROUP}&sourceType=TIMELINE")
    );
    assert_eq!(String::from_utf8(sent[0].body.clone()).unwrap(), body);
    assert_eq!(sent[0].headers, with_length(MYHOME, body));
    assert_eq!(
        sent[1].target,
        format!("{HOST}/mh/api/v57/post/create.json?homeId={ME}&sourceType=TIMELINE")
    );
}

#[test]
fn create_post_refuses_other_users() {
    let a = account(0);
    let err = a
        .talk()
        .create_post("u1111111111111111111111111111111f", "x")
        .unwrap_err();
    assert_eq!(err.to_string(), "Not support oto");
    assert!(a.rpc.sent().is_empty());
}

#[test]
fn update_post_matches_linejs() {
    let a = account(1);
    a.talk().update_post(GROUP, "1150000", "edited").unwrap();
    let sent = &a.rpc.sent()[0];
    let body = format!(
        r##"{{"postInfo":{{"postId":"1150000","editableContents":["ALL"],"readPermission":{{"homeID":"{GROUP}"}}}},"contents":{{"sticonMetas":[],"contentsStyle":{{"textStyle":{{"textSizeMode":"NORMAL","textAnimation":"NONE"}},"stickerStyle":{{"backgroundColor":"#FFFFFF"}},"mediaStyle":{{}}}},"stickers":[],"textMeta":[],"locations":[],"media":[],"text":"edited"}}}}"##
    );
    assert_eq!(
        sent.target,
        format!("{HOST}/mh/api/v57/post/update.json?homeId={GROUP}")
    );
    assert_eq!(String::from_utf8(sent.body.clone()).unwrap(), body);
    assert_eq!(sent.headers, with_length(MYHOME, &body));
}

#[test]
fn delete_post_matches_linejs() {
    let a = account(2);
    let talk = a.talk();
    talk.delete_post(GROUP, "1150000").unwrap();
    talk.delete_post("s9999", "77").unwrap();
    let sent = a.rpc.sent();
    assert_eq!(sent[0].kind, "post");
    assert_eq!(
        sent[0].target,
        format!("{HOST}/mh/api/v57/post/delete.json?homeId={GROUP}&postId=1150000")
    );
    assert!(sent[0].body.is_empty());
    assert_eq!(sent[0].headers, with_length(MYHOME, ""));
    assert_eq!(
        sent[1].target,
        format!("{HOST}/sn/api/v57/post/delete.json?homeId=s9999&postId=77")
    );
    assert_eq!(sent[1].headers, with_length(SQUARE_NOTE, ""));
}

#[test]
fn like_post_matches_linejs() {
    let a = account(2);
    let talk = a.talk();
    talk.like_post(GROUP, "1150000", "good").unwrap();
    talk.like_post(GROUP, "1150000", "surprised").unwrap();
    let sent = a.rpc.sent();
    let body = r#"{"sourceType":"TIMELINE","likeType":"1003","contentId":"1150000"}"#;
    assert_eq!(
        sent[0].target,
        format!("{HOST}/ext/note/nt/api/v57/like/create.json?homeId={GROUP}")
    );
    assert_eq!(String::from_utf8(sent[0].body.clone()).unwrap(), body);
    assert_eq!(sent[0].headers, with_length(NOTE, body));
    assert_eq!(sent[1].json()["likeType"], "1005");
    let err = talk.like_post(GROUP, "1", "wow").unwrap_err();
    assert!(err
        .to_string()
        .starts_with("like must be one of good, love"));
}

#[test]
fn share_post_matches_linejs() {
    let a = account(1);
    a.talk().share_post(GROUP, "1150000", ME).unwrap();
    let sent = &a.rpc.sent()[0];
    let body = format!(r#"{{"postId":"1150000","receiveMids":["{ME}"]}}"#);
    assert_eq!(
        sent.target,
        format!("{HOST}/mh/api/v57/post/sendPostToTalk.json")
    );
    assert_eq!(String::from_utf8(sent.body.clone()).unwrap(), body);
    assert_eq!(sent.headers, with_length(MYHOME, &body));
}

#[test]
fn post_api_errors() {
    let a = Account::new(vec![
        Reply::json(json!({"code": 403, "message": "not allowed"})),
        Reply::Http(500, Vec::new(), Vec::new()),
    ]);
    a.seed_channels(&[MYHOME]);
    let talk = a.talk();
    let err = talk.delete_post(GROUP, "1").unwrap_err();
    assert_eq!(err.code(), Some(403));
    assert!(err.to_string().contains("not allowed"));
    let err = talk.delete_post(GROUP, "1").unwrap_err();
    assert!(err.to_string().contains("myhome API answered HTTP 500"));
}
