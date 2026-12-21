use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde::Serialize;
use serde_json::Value;

use super::audio::{self, Recorder};
use super::incoming::INCOMING_CALLS;
use super::opus::{Encoder, FRAME_SAMPLES};
use super::planet::crypto::random_bytes;
use super::planet::schema::{pack_user_agent, UserAgent};
use super::planet::{End, Identity, Transport};
use super::route::{self, IncomingCall};
use super::Error;
use crate::session::Session;

const SIGNAL_TIMEOUT: Duration = Duration::from_secs(10);
const ANSWER_TIMEOUT: Duration = Duration::from_secs(60);
const FRAME: Duration = Duration::from_millis(20);
const HOLD: Duration = Duration::from_secs(1);
const AMPKIT_VERSION: &str = "12.1.13-63078245f";
const ENGINE_VERSION: &str = "8.2.0-694e2367";
const OS_VERSION: &str = "36";
const OS_VERSION_INFO: &str = "16";
const DEVICE_NAME: &str = "Pixel 6a";
const MANUFACTURER: &str = "google";

pub static CALLS: LazyLock<Calls> = LazyLock::new(Calls::default);

#[derive(Debug, Clone, Default)]
pub struct Media {
    pub audio_file: Option<PathBuf>,
    pub record_to: Option<PathBuf>,
    pub max_seconds: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum CallState {
    Ringing,
    Active,
    Ended,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CallInfo {
    pub call_id: String,
    pub peer: String,
    pub direction: &'static str,
    pub state: CallState,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ended: Option<String>,
    pub sent_frames: u64,
    pub received_frames: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub record_to: Option<String>,
}

struct Active {
    info: Arc<Mutex<CallInfo>>,
    transport: Arc<Transport>,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

#[derive(Default)]
pub struct Calls(Mutex<HashMap<String, Active>>);

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn identity(session: &Session, dev_id: String) -> Identity {
    let ua = pack_user_agent(&UserAgent {
        os_name: "Android".into(),
        os_version: OS_VERSION.into(),
        device_name: DEVICE_NAME.into(),
        app_version: Some(AMPKIT_VERSION.into()),
        engine_version: Some(ENGINE_VERSION.into()),
        app_release_info: Some(format!(
            "ANDROID\t{}\tAndroid OS\t{OS_VERSION_INFO}",
            session.rpc().config().app_version
        )),
        manufacturer: Some(MANUFACTURER.into()),
    });
    Identity {
        local_mid: session.mid().to_string(),
        ua,
        dev_id,
    }
}

fn random_dev_id() -> String {
    STANDARD.encode(random_bytes::<32>())
}

fn stored_dev_id(session: &Session) -> Result<String, Error> {
    let local = session.store().local(session.mid());
    if let Some(id) = local
        .get("call", "dev_id")?
        .as_ref()
        .and_then(Value::as_str)
    {
        return Ok(id.to_string());
    }
    let id = random_dev_id();
    local.put("call", "dev_id", Some(&Value::String(id.clone())))?;
    Ok(id)
}

struct Pump {
    transport: Arc<Transport>,
    info: Arc<Mutex<CallInfo>>,
    stop: Arc<AtomicBool>,
    samples: Option<Vec<i16>>,
    recorder: Option<Recorder>,
    max: Duration,
}

impl Pump {
    fn answered(&self, wait: bool) -> Result<(), Error> {
        if wait && !self.transport.wait_answer(ANSWER_TIMEOUT)? {
            return Err(Error::Protocol(
                "call answered, but media was not established".into(),
            ));
        }
        lock(&self.info).state = CallState::Active;
        Ok(())
    }

    fn run(&mut self) -> Result<(), Error> {
        let started = Instant::now();
        let mut encoder = Encoder::new()?;
        let mut offset = 0;
        let mut next = Instant::now();
        let mut done_at: Option<Instant> = None;
        loop {
            if self.stop.load(Ordering::SeqCst) || self.transport.end().is_some() {
                return Ok(());
            }
            let now = Instant::now();
            if now.duration_since(started) >= self.max {
                return Ok(());
            }
            match &self.samples {
                Some(samples) if offset < samples.len() => {
                    if now >= next {
                        let mut frame = [0i16; FRAME_SAMPLES];
                        let end = (offset + FRAME_SAMPLES).min(samples.len());
                        frame[..end - offset].copy_from_slice(&samples[offset..end]);
                        let packet = encoder.encode(&frame)?;
                        let mut payload = Vec::with_capacity(packet.len() + 1);
                        payload.push(0);
                        payload.extend_from_slice(&packet);
                        self.transport.send_audio(&payload)?;
                        lock(&self.info).sent_frames += 1;
                        offset += FRAME_SAMPLES;
                        next += FRAME;
                    }
                }
                Some(_) => {
                    let at = *done_at.get_or_insert(now);
                    if self.recorder.is_none() && now.duration_since(at) >= HOLD {
                        return Ok(());
                    }
                }
                None => {}
            }
            let wait = next
                .saturating_duration_since(Instant::now())
                .clamp(Duration::from_millis(1), FRAME);
            if let Some(payload) = self.transport.recv_audio(wait) {
                lock(&self.info).received_frames += 1;
                if let Some(r) = self.recorder.as_mut() {
                    r.push(&payload)?;
                }
            }
        }
    }

    fn finish(self, mut result: Result<(), Error>) {
        if let Some(r) = self.recorder {
            if let Err(e) = r.finish() {
                result = result.and(Err(e));
            }
        }
        self.transport.close();
        let mut info = lock(&self.info);
        info.state = CallState::Ended;
        info.ended = Some(match (result, self.transport.end()) {
            (Err(Error::Ended(end)), _) | (Ok(()), Some(end)) => end.to_string(),
            (Err(e), _) => e.to_string(),
            (Ok(()), None) => End::Local.to_string(),
        });
    }
}

fn spawn_pump(mut pump: Pump, wait_answer: bool) -> JoinHandle<()> {
    thread::spawn(move || {
        let result = pump.answered(wait_answer).and_then(|()| pump.run());
        pump.finish(result);
    })
}

fn load_media(media: &Media) -> Result<(Option<Vec<i16>>, Option<Recorder>), Error> {
    let samples = media.audio_file.as_deref().map(audio::load).transpose()?;
    let recorder = media
        .record_to
        .as_deref()
        .map(Recorder::create)
        .transpose()?;
    Ok((samples, recorder))
}

impl Calls {
    fn begin(&self, mid: &str) -> Result<(), Error> {
        let mut calls = lock(&self.0);
        if let Some(active) = calls.get(mid) {
            if lock(&active.info).state != CallState::Ended {
                return Err(Error::Protocol("another call is in progress".into()));
            }
        }
        if let Some(mut old) = calls.remove(mid) {
            if let Some(t) = old.thread.take() {
                let _ = t.join();
            }
        }
        Ok(())
    }

    fn launch(
        &self,
        mid: &str,
        transport: Transport,
        info: CallInfo,
        media: &Media,
        prepared: (Option<Vec<i16>>, Option<Recorder>),
        wait_answer: bool,
    ) -> CallInfo {
        let info = Arc::new(Mutex::new(info));
        let transport = Arc::new(transport);
        let stop = Arc::new(AtomicBool::new(false));
        let pump = Pump {
            transport: transport.clone(),
            info: info.clone(),
            stop: stop.clone(),
            samples: prepared.0,
            recorder: prepared.1,
            max: Duration::from_secs(media.max_seconds.max(1)),
        };
        let thread = Some(spawn_pump(pump, wait_answer));
        let snapshot = lock(&info).clone();
        lock(&self.0).insert(
            mid.to_string(),
            Active {
                info,
                transport,
                stop,
                thread,
            },
        );
        snapshot
    }

    pub fn start(&self, session: &Session, to: &str, media: &Media) -> Result<CallInfo, Error> {
        let mid = session.mid();
        self.begin(mid)?;
        let prepared = load_media(media)?;
        let route = route::acquire(session, to)?;
        let transport =
            Transport::connect(&route, identity(session, random_dev_id()), SIGNAL_TIMEOUT)?;
        transport.invite(to)?;
        let info = CallInfo {
            call_id: transport.call_id(),
            peer: to.to_string(),
            direction: "outgoing",
            state: CallState::Ringing,
            ended: None,
            sent_frames: 0,
            received_frames: 0,
            record_to: media.record_to.as_ref().map(|p| p.display().to_string()),
        };
        Ok(self.launch(mid, transport, info, media, prepared, true))
    }

    fn incoming(session: &Session, call_id: &str) -> Result<(IncomingCall, Transport), Error> {
        let call = INCOMING_CALLS
            .take(session.mid(), call_id)
            .ok_or_else(|| Error::Protocol(format!("no ringing call {call_id}")))?;
        let transport = Transport::connect(
            &call.route,
            identity(session, stored_dev_id(session)?),
            SIGNAL_TIMEOUT,
        )?;
        transport.verify_incoming(&call)?;
        Ok((call, transport))
    }

    pub fn answer(
        &self,
        session: &Session,
        call_id: &str,
        media: &Media,
    ) -> Result<CallInfo, Error> {
        let mid = session.mid();
        self.begin(mid)?;
        let prepared = load_media(media)?;
        let (call, transport) = Self::incoming(session, call_id)?;
        transport.accept_incoming()?;
        let info = CallInfo {
            call_id: call.call_id,
            peer: call.caller,
            direction: "incoming",
            state: CallState::Active,
            ended: None,
            sent_frames: 0,
            received_frames: 0,
            record_to: media.record_to.as_ref().map(|p| p.display().to_string()),
        };
        Ok(self.launch(mid, transport, info, media, prepared, false))
    }

    pub fn decline(&self, session: &Session, call_id: &str) -> Result<(), Error> {
        let (_, transport) = Self::incoming(session, call_id)?;
        transport.close();
        Ok(())
    }

    pub fn hangup(&self, mid: &str) -> Option<CallInfo> {
        let mut active = lock(&self.0).remove(mid)?;
        active.stop.store(true, Ordering::SeqCst);
        active.transport.close();
        if let Some(t) = active.thread.take() {
            let _ = t.join();
        }
        let info = lock(&active.info).clone();
        Some(info)
    }

    pub fn status(&self, mid: &str) -> Option<CallInfo> {
        lock(&self.0).get(mid).map(|a| lock(&a.info).clone())
    }
}
