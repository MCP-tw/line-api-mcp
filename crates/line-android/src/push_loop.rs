use crate::push::{OpOutcome, Operation, OperationProcessor};
use crate::push_codec::{
    decode_sync_result, sync_request, FrameReader, SessionEvent, SessionState, XkValue, SERVICES,
    SERVICE_TALK,
};
use line_core::{LineError, LineResult, Message};
use std::collections::BTreeMap;

pub struct PushDriver {
    reader: FrameReader,
    session: SessionState,
    processor: OperationProcessor,
}

#[derive(Debug, Default, PartialEq, Eq)]
pub struct PushStepResult {
    pub outbound_frames: Vec<Vec<u8>>,
    pub applied_ops: usize,
    pub has_more_ops: bool,
    pub retry_after: Option<i64>,
    pub force_logout: bool,
}

impl PushDriver {
    pub fn new(processor: OperationProcessor) -> Self {
        Self {
            reader: FrameReader::new(),
            session: SessionState::new(SERVICES),
            processor,
        }
    }

    pub fn build_sync_frame(
        &mut self,
        last_revision: i64,
        last_global_revision: i64,
        last_individual_revision: i64,
    ) -> LineResult<Vec<u8>> {
        let payload = sync_request(
            last_revision,
            last_global_revision,
            last_individual_revision,
            None,
            &BTreeMap::new(),
        );
        self.session
            .request(SERVICE_TALK, &payload)
            .map(|(_, frame)| frame)
            .map_err(LineError::new)
    }

    pub fn feed_bytes(&mut self, data: &[u8]) -> LineResult<PushStepResult> {
        let mut res = PushStepResult::default();
        for (ptype, payload) in self.reader.feed(data) {
            let (out, events) = self.session.handle(ptype, &payload);
            res.outbound_frames.extend(out);
            for ev in events {
                match ev {
                    SessionEvent::RetryAfter(secs) => res.retry_after = Some(secs),
                    SessionEvent::SignOn(_, body) => {
                        let sync_resp = decode_sync_result(&body)
                            .map_err(|e| LineError::new(e.to_string()))?;
                        if let Some(XkValue::Struct(op_resp)) = sync_resp.get(&1) {
                            if let Some(XkValue::Bool(more)) = op_resp.get(&2) {
                                res.has_more_ops = *more;
                            }
                            if let Some(XkValue::List(ops)) = op_resp.get(&1) {
                                for raw_op in ops {
                                    if let Some(op) = parse_xk_operation(raw_op) {
                                        match self.processor.apply(&op)? {
                                            OpOutcome::Applied => res.applied_ops += 1,
                                            OpOutcome::ForceLogout => res.force_logout = true,
                                            OpOutcome::Ignored => {}
                                        }
                                    }
                                }
                            }
                        }
                    }
                    SessionEvent::Push(_, _) | SessionEvent::PingAck(_) => {}
                }
            }
        }
        Ok(res)
    }
}

fn xk_str(v: Option<&XkValue>) -> Option<String> {
    match v {
        Some(XkValue::Str(s)) => Some(s.clone()),
        Some(XkValue::Bytes(b)) => Some(String::from_utf8_lossy(b).into_owned()),
        _ => None,
    }
}

fn parse_xk_operation(val: &XkValue) -> Option<Operation> {
    let XkValue::Struct(map) = val else {
        return None;
    };
    let revision = match map.get(&1) {
        Some(XkValue::I64(r)) => *r,
        _ => 0,
    };
    let op_type = match map.get(&3) {
        Some(XkValue::I32(t)) => *t,
        _ => 0,
    };
    let created_time = match map.get(&2) {
        Some(XkValue::I64(t)) => *t,
        _ => 0,
    };
    let message = match map.get(&20) {
        Some(XkValue::Struct(m)) => {
            let mut metadata = BTreeMap::new();
            if let Some(XkValue::Map(entries)) = m.get(&18) {
                for (k, v) in entries {
                    if let (Some(ks), Some(vs)) = (xk_str(Some(k)), xk_str(Some(v))) {
                        metadata.insert(ks, vs);
                    }
                }
            }
            Some(Message {
                from_mid: xk_str(m.get(&1)).unwrap_or_default(),
                to_mid: xk_str(m.get(&2)).unwrap_or_default(),
                id: xk_str(m.get(&4)).unwrap_or_default(),
                created_time: match m.get(&5) {
                    Some(XkValue::I64(t)) => *t,
                    _ => 0,
                },
                delivered_time: match m.get(&6) {
                    Some(XkValue::I64(t)) => *t,
                    _ => 0,
                },
                text: xk_str(m.get(&10)),
                content_type: match m.get(&15) {
                    Some(XkValue::I32(ct)) => *ct,
                    _ => 0,
                },
                content_metadata: metadata,
                related_message_id: xk_str(m.get(&21)),
                message_relation_type: match m.get(&22) {
                    Some(XkValue::I32(v)) => Some(*v),
                    _ => None,
                },
                app_extension_type: match m.get(&25) {
                    Some(XkValue::I32(v)) => Some(*v),
                    _ => None,
                },
                ..Default::default()
            })
        }
        _ => None,
    };
    Some(Operation {
        revision,
        op_type,
        created_time,
        param1: xk_str(map.get(&10)),
        param2: xk_str(map.get(&11)),
        param3: xk_str(map.get(&12)),
        message,
    })
}

pub const RESTART_SECONDS: u64 = 10;
pub const FIRST_SYNC_WAIT_SECONDS: u64 = 600;
pub const CONNECT_RETRY_MS: u64 = 1500;
pub const SESSION_ERROR_DELAY_MS: u64 = 10000;

pub struct PushRunner {
    lock_path: std::path::PathBuf,
    stop_flag: std::sync::Arc<std::sync::atomic::AtomicBool>,
    first_sync_done: std::sync::Arc<std::sync::atomic::AtomicBool>,
}

impl PushRunner {
    pub fn new(tokens_path: &std::path::Path) -> Self {
        Self {
            lock_path: tokens_path.with_file_name("android_push.lock"),
            stop_flag: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
            first_sync_done: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
        }
    }

    pub fn try_acquire_lock(&self) -> LineResult<Option<crate::filelock::FileLock>> {
        crate::filelock::FileLock::try_acquire(&self.lock_path)
    }

    pub fn first_sync_running(&self, local_revision: i64) -> bool {
        if local_revision > 0 {
            self.first_sync_done
                .store(true, std::sync::atomic::Ordering::SeqCst);
            return false;
        }
        !self
            .first_sync_done
            .load(std::sync::atomic::Ordering::SeqCst)
    }

    pub fn mark_first_sync_done(&self) {
        self.first_sync_done
            .store(true, std::sync::atomic::Ordering::SeqCst);
    }

    pub fn stop(&self) {
        self.stop_flag
            .store(true, std::sync::atomic::Ordering::SeqCst);
    }

    pub fn is_stopped(&self) -> bool {
        self.stop_flag.load(std::sync::atomic::Ordering::SeqCst)
    }

    pub fn backoff_seconds(attempt: u32) -> u64 {
        let _ = attempt;
        2
    }

    pub fn reconnect_delay_ms() -> u64 {
        1500
    }
}
