use serde::Serialize;
use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum GroupSync {
    Stored,
    Deleted,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Event {
    Message {
        chat_id: String,
        message: Value,
        received: bool,
    },
    Read {
        chat_id: String,
        message_id: String,
    },
    Unsend {
        chat_id: Option<String>,
        message_id: String,
        kind: &'static str,
    },
    ChatRemoved {
        chat_id: String,
    },
    AllMessagesRemoved,
    ReadBy {
        chat_id: String,
        member: String,
        message_id: String,
    },
    ChatHidden {
        chat_id: String,
        hidden: bool,
    },
    Edit {
        chat_id: Option<String>,
        message_id: String,
        message: Value,
    },
    MessageUpdated {
        message_id: String,
    },
    Group {
        chat_id: String,
        result: GroupSync,
    },
    GroupInvite {
        chat_id: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        inviter: Option<String>,
        mids: Vec<String>,
    },
    GroupInvited {
        chat_id: String,
        inviter: String,
        mids: Vec<String>,
    },
    GroupInvitationCancelled {
        chat_id: String,
        mids: Vec<String>,
    },
    GroupLeft {
        chat_id: String,
    },
    GroupMemberLeft {
        chat_id: String,
        mid: String,
    },
    GroupJoined {
        chat_id: String,
    },
    GroupMemberJoined {
        chat_id: String,
        mid: String,
    },
    GroupMemberRemoved {
        chat_id: String,
        mids: Vec<String>,
    },
    Reaction {
        chat_id: String,
        message_id: String,
        member: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        removed: Option<bool>,
        #[serde(skip_serializing_if = "Option::is_none")]
        reaction: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        custom: Option<String>,
    },
    MessageFailed {
        chat_id: String,
        message_id: String,
        resendable: bool,
    },
    Contact {
        mid: String,
        op: &'static str,
    },
    Profile,
    Settings {
        attributes: Vec<i64>,
    },
    SendFailed {
        chat_id: String,
        seq: i64,
        code: i64,
        resend: bool,
    },
    IncomingCall {
        call_id: String,
        caller: String,
    },
    CallCancelled {
        call_id: String,
        caller: String,
    },
}

impl Event {
    pub fn to_json(&self) -> Value {
        serde_json::to_value(self).expect("events serialize")
    }
}
