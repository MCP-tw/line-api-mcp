use line_core::error::LineError;
use line_core::thrift::ThriftValue;
use line_store::Reaction;

use super::send::is_square;
use super::value::{py_repr, st};
use super::{Error, Result, Talk};

const REACTIONS: [(&str, i32); 6] = [
    ("nice", 2),
    ("love", 3),
    ("fun", 4),
    ("amazing", 5),
    ("sad", 6),
    ("omg", 7),
];
const MESSAGE_NOT_FOUND: i64 = 64;

impl Talk {
    pub fn react(&self, message_id: &str, reaction: Option<&str>) -> Result<()> {
        let invalid = || {
            Error::Invalid(format!(
                "invalid server message id: {}",
                py_repr(message_id)
            ))
        };
        let id: i64 = message_id.trim().parse().map_err(|_| invalid())?;
        if id == -1 || id == 0 {
            return Err(invalid());
        }
        match reaction.filter(|r| !r.is_empty()) {
            Some(name) => {
                let Some(&(_, code)) = REACTIONS.iter().find(|(n, _)| *n == name) else {
                    let names: Vec<&str> = REACTIONS.iter().map(|(n, _)| *n).collect();
                    return Err(Error::Invalid(format!(
                        "unsupported reaction {}; must be one of {} or empty to cancel",
                        py_repr(name),
                        names.join(", ")
                    )));
                };
                let req = st(vec![
                    (1, ThriftValue::I32(self.session.req_seq()? as i32)),
                    (2, ThriftValue::I64(id)),
                    (3, st(vec![(1, ThriftValue::I32(code))])),
                ]);
                self.session.call("react", &[(1, req)])?;
            }
            None => {
                let req = st(vec![
                    (1, ThriftValue::I32(self.session.req_seq()? as i32)),
                    (2, ThriftValue::I64(id)),
                ]);
                self.session.call("cancelReaction", &[(1, req)])?;
            }
        }
        Ok(())
    }

    pub fn react_message(
        &self,
        chat: &str,
        message_id: &str,
        reaction: Option<&str>,
    ) -> Result<()> {
        if is_square(chat) {
            return Err(LineError::new("reactions are not supported on Square chats").into());
        }
        self.react(message_id, reaction)
            .map_err(|e| match e.native().map(|n| n.code) {
                Some(Some(MESSAGE_NOT_FOUND)) => LineError::with_code(
                    "MESSAGE_NOT_FOUND: the message no longer exists on the server",
                    MESSAGE_NOT_FOUND,
                )
                .into(),
                _ => e,
            })?;
        let id: i64 = message_id
            .trim()
            .parse()
            .map_err(|_| Error::Invalid(message_id.into()))?;
        let messages = self.session.store().messages(self.mid());
        match reaction.filter(|r| !r.is_empty()) {
            Some(name) => messages.put_reaction(
                id,
                chat,
                &Reaction {
                    member_id: self.mid().into(),
                    reaction_time_millis: self.now_ms(),
                    reaction_type: name.into(),
                    custom_reaction: None,
                },
            )?,
            None => {
                messages.delete_reaction(id, self.mid())?;
            }
        }
        Ok(())
    }
}
