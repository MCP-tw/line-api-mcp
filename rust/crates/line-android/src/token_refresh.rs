use crate::config::{TALK_PATH, TOKEN_REFRESH_PATH};
use crate::filelock::FileLock;
use crate::token_store::{load_tokens, save_tokens, SavedTokens};
use line_core::{LineError, LineResult, Transport};
use line_thrift::{CompactReader, CompactType, CompactWriter, ThriftValue};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

pub struct TokenRefresher<'a, T: Transport> {
    transport: &'a T,
    tokens_path: PathBuf,
    lock_path: PathBuf,
}

impl<'a, T: Transport> TokenRefresher<'a, T> {
    pub fn new(transport: &'a T, tokens_path: &Path) -> Self {
        let lock_path = tokens_path.with_file_name("android_refresh.lock");
        Self {
            transport,
            tokens_path: tokens_path.to_path_buf(),
            lock_path,
        }
    }

    pub fn refresh_if_due(&self, current: &SavedTokens, now_epoch_sec: i64) -> LineResult<SavedTokens> {
        let due = current
            .duration_until_refresh_sec
            .map(|d| now_epoch_sec >= current.saved_at_epoch_sec + d)
            .unwrap_or(false);
        if !due {
            return Ok(current.clone());
        }
        let Some(_guard) = FileLock::try_acquire(&self.lock_path)? else {
            return Ok(load_tokens(&self.tokens_path)?.unwrap_or_else(|| current.clone()));
        };
        let refresh_tok = current
            .refresh_token
            .as_deref()
            .ok_or_else(|| LineError::not_logged_in("missing refresh token"))?;

        let report_body = CompactWriter::write_request(
            "reportRefreshedAccessToken",
            &[(2, ThriftValue::String(current.access_token.clone()))],
            1,
        );
        let _ = self
            .transport
            .post(TALK_PATH, &report_body, &BTreeMap::new(), Some(&current.access_token));

        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(refresh_tok.to_string()))]);
        let body = CompactWriter::write_request("refresh", &[(1, req)], 1);
        let resp = self
            .transport
            .post(TOKEN_REFRESH_PATH, &body, &BTreeMap::new(), Some(&current.access_token))?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("refresh HTTP {}", resp.status),
                resp.status as i64,
            ));
        }

        let mut next = current.clone();
        if let Ok(mut reader) = {
            let mut r = CompactReader::new(&resp.body);
            r.read_message_begin().map(|_| r)
        } {
            if let Ok(ThriftValue::Struct(fields)) = reader.read_value(CompactType::Struct) {
                if let Some((_, ThriftValue::Struct(ok))) = fields.iter().find(|(id, _)| *id == 0) {
                    for (fid, val) in ok {
                        match (fid, val) {
                            (1, ThriftValue::Binary(b)) => {
                                next.access_token = String::from_utf8_lossy(b).into_owned();
                            }
                            (2, ThriftValue::I32(d)) => {
                                next.duration_until_refresh_sec = Some(*d as i64);
                            }
                            (5, ThriftValue::Binary(b)) => {
                                next.refresh_token = Some(String::from_utf8_lossy(b).into_owned());
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
        next.saved_at_epoch_sec = now_epoch_sec;

        let report_after = CompactWriter::write_request(
            "reportRefreshedAccessToken",
            &[(2, ThriftValue::String(next.access_token.clone()))],
            1,
        );
        let _ = self
            .transport
            .post(TALK_PATH, &report_after, &BTreeMap::new(), Some(&next.access_token));

        save_tokens(&self.tokens_path, &next)?;
        Ok(next)
    }
}
