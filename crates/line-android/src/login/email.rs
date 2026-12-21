use std::collections::BTreeMap;
use std::io::Read;
use std::time::Duration;

use aes::cipher::{BlockEncrypt, KeyInit};
use aes::Aes256;
use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use flate2::read::GzDecoder;
use line_core::rsa::encrypt_pkcs1;
use line_core::thrift::{binary, Fields, ThriftValue};
use line_store::Store;
use serde_json::{Map, Value};

use super::keychain::{channel_key_iv, key_chain_hash, CurveKey};
use super::qr::{complete, token_v3_to_json, Completion, LoginEvents, LoginResult};
use super::{last, text, Error, Result};
use crate::config::{
    AndroidTabletDevice, DEVICE_TYPE, E2EE_LOGIN_PATH, REGISTRATION_PATH, TALK_SERVICE_PATH,
};
use crate::e2ee::crypto::sha;
use crate::session::Rpc;
use crate::transport::{unwrap_result, NativeError};

pub const EMAIL_PIN: &str = "114514";

const PASSWORD_SYMBOLS: &str = "!@#$%^&*()_+-=[]{};':\"\\|,.<>/?";
const EMAIL_LOCAL_SYMBOLS: &str = ".!#$%&'*+/=?^_`{|}~-";

struct RsaKey {
    keynm: String,
    modulus: Vec<u8>,
    exponent: Vec<u8>,
    session_key: String,
}

fn invalid(method: &str, message: &str) -> Error {
    Error::Transport(NativeError::new(method, None, message).into())
}

pub fn valid_email(email: &str) -> bool {
    let Some((local, domain)) = email.split_once('@') else {
        return false;
    };
    !local.is_empty()
        && local
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || EMAIL_LOCAL_SYMBOLS.contains(c))
        && domain.split('.').all(|label| {
            !label.is_empty() && label.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        })
}

pub fn valid_password(password: &str) -> bool {
    password.len() >= 8
        && password
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || PASSWORD_SYMBOLS.contains(c))
}

fn length_prefixed(parts: &[&str]) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    for part in parts {
        out.push(u8::try_from(part.len()).ok()?);
        out.extend_from_slice(part.as_bytes());
    }
    Some(out)
}

fn ecb_encrypt(key: &[u8; 32], data: &[u8]) -> Vec<u8> {
    let cipher = Aes256::new(key.into());
    data.chunks(16)
        .flat_map(|chunk| {
            let mut block = [0u8; 16];
            block[..chunk.len()].copy_from_slice(chunk);
            let mut block = block.into();
            cipher.encrypt_block(&mut block);
            <[u8; 16]>::from(block)
        })
        .collect()
}

fn meta_strings(meta: &Map<String, Value>) -> BTreeMap<String, String> {
    meta.iter()
        .filter_map(|(k, v)| {
            let text = match v {
                Value::String(s) => s.clone(),
                Value::Number(n) => n.to_string(),
                Value::Bool(b) => b.to_string(),
                _ => return None,
            };
            Some((k.clone(), text))
        })
        .collect()
}

pub struct EmailLogin<'a, R: Rpc> {
    rpc: &'a R,
    store: &'a Store,
    curve: CurveKey,
}

impl<'a, R: Rpc> EmailLogin<'a, R> {
    pub fn new(rpc: &'a R, store: &'a Store) -> Self {
        Self::with_curve(rpc, store, CurveKey::generate())
    }

    pub fn with_curve(rpc: &'a R, store: &'a Store, curve: CurveKey) -> Self {
        Self { rpc, store, curve }
    }

    pub fn run(
        self,
        email: &str,
        password: &str,
        events: &mut impl LoginEvents,
        post_login: impl FnOnce(&LoginResult) -> Value,
    ) -> Result<LoginResult> {
        if !valid_email(email) {
            return Err(invalid("loginV2", "invalid email"));
        }
        if !valid_password(password) {
            return Err(invalid("loginV2", "invalid password"));
        }
        let rsa = self.rsa_key_info()?;
        let message = length_prefixed(&[&rsa.session_key, email, password])
            .ok_or_else(|| invalid("loginV2", "email or password is too long"))?;
        let credentials = encrypt_pkcs1(&rsa.modulus, &rsa.exponent, &message, |buf| {
            getrandom::fill(buf).expect("OS random source")
        })
        .map(hex::encode)
        .map_err(|e| invalid("getRSAKeyInfo", &e.0))?;
        let secret = ecb_encrypt(&sha(&[EMAIL_PIN.as_bytes()]), self.curve.public());
        let cert = self
            .store
            .device()
            .certificate()?
            .map(|c| c.trim().to_string())
            .filter(|c| !c.is_empty());

        events.status("Signing in with email and password");
        let mut res = self.login_v2(&rsa.keynm, &credentials, cert.as_deref(), None, &secret)?;
        let mut key_chain = Err("login did not go through the E2EE key exchange".to_string());
        if !matches!(last(&res, 9), Some(ThriftValue::Struct(_))) {
            let verifier = text(&res, 3).ok_or(Error::MissingField(3))?;
            events.pin(EMAIL_PIN);
            let meta = self.e2ee_login_info(&verifier)?;
            let (device_secret, meta) = self.device_secret(meta)?;
            let confirmed = self.confirm_e2ee_login(&verifier, &device_secret)?;
            events.status("PIN confirmed");
            res = self.login_v2(
                &rsa.keynm,
                &credentials,
                cert.as_deref(),
                Some(&confirmed),
                &secret,
            )?;
            key_chain = Ok(meta);
        }

        let certificate = text(&res, 2)
            .map(|c| c.trim().to_string())
            .filter(|c| !c.is_empty());
        if let Some(c) = &certificate {
            self.store.device().set_certificate(Some(c))?;
        }
        let token_v3 = match last(&res, 9) {
            Some(ThriftValue::Struct(t)) => token_v3_to_json(t),
            _ => Map::new(),
        };
        let done = Completion {
            method: "loginV2",
            token_v3,
            fallback_access: text(&res, 1),
            mid: text(&res, 10).unwrap_or_default(),
            certificate,
            key_chain,
        };
        complete(self.rpc, self.store, &self.curve, done, events, post_login)
    }

    fn rsa_key_info(&self) -> Result<RsaKey> {
        let method = "getRSAKeyInfo";
        let body = binary::write_request(
            method,
            &[(1, ThriftValue::Struct(vec![(2, ThriftValue::I32(0))]))],
            AndroidTabletDevice::THRIFT_SEQID,
        );
        let raw = self.rpc.call_raw(TALK_SERVICE_PATH, &body, method, &[])?;
        let fields = binary::read_response(&raw).map_err(|e| invalid(method, &e.to_string()))?;
        let key = match unwrap_result(method, fields).map_err(crate::transport::Error::from)? {
            Some(ThriftValue::Struct(f)) => f,
            _ => return Err(invalid(method, "no RSA key in the answer")),
        };
        let hex_field = |id: i16| {
            text(&key, id)
                .and_then(|h| hex::decode(h.trim()).ok())
                .ok_or(Error::MissingField(id))
        };
        Ok(RsaKey {
            keynm: text(&key, 1).ok_or(Error::MissingField(1))?,
            modulus: hex_field(2)?,
            exponent: hex_field(3)?,
            session_key: text(&key, 4).ok_or(Error::MissingField(4))?,
        })
    }

    fn login_v2(
        &self,
        keynm: &str,
        credentials: &str,
        cert: Option<&str>,
        verifier: Option<&str>,
        secret: &[u8],
    ) -> Result<Fields> {
        let s = |v: &str| ThriftValue::String(v.into());
        let mut fields = vec![
            (1, ThriftValue::I32(if verifier.is_some() { 1 } else { 2 })),
            (2, ThriftValue::I32(1)),
            (3, s(keynm)),
            (4, s(credentials)),
            (5, ThriftValue::Bool(false)),
            (6, s("")),
            (7, s(DEVICE_TYPE)),
        ];
        fields.extend(cert.map(|c| (8, s(c))));
        fields.extend(verifier.map(|v| (9, s(v))));
        fields.extend([
            (10, ThriftValue::Binary(secret.to_vec())),
            (11, ThriftValue::I32(1)),
            (12, s("System Product Name")),
        ]);
        let value = self.rpc.call(
            REGISTRATION_PATH,
            "loginV2",
            &[(2, ThriftValue::Struct(fields))],
            &[],
            None,
        )?;
        Ok(match value {
            Some(ThriftValue::Struct(f)) => f,
            _ => Vec::new(),
        })
    }

    fn e2ee_login_info(&self, verifier: &str) -> Result<Map<String, Value>> {
        let method = "LF1";
        let config = self.rpc.config();
        let url = format!("{}{E2EE_LOGIN_PATH}", config.host);
        let (ua, app, lal) = (config.user_agent(), config.app_name(), config.lal(None));
        let headers = [
            ("accept", "application/x-thrift"),
            ("user-agent", ua.as_str()),
            ("x-line-application", app.as_str()),
            ("x-line-access", verifier),
            ("x-lal", lal.as_str()),
            ("x-lpv", "1"),
            ("x-lhm", "GET"),
            ("accept-encoding", "gzip"),
        ];
        let timeout = Duration::from_secs(AndroidTabletDevice::PIN_POLL_TIMEOUT + 10);
        let r = self
            .rpc
            .get_with_timeout(&url, &headers, timeout)
            .map_err(|e| invalid(method, &e.to_string()))?;
        if r.status != 200 {
            return Err(Error::Transport(
                NativeError::http(method, String::new(), i64::from(r.status)).into(),
            ));
        }
        let mut content = r.content;
        if content.starts_with(&[0x1f, 0x8b]) {
            let mut out = Vec::new();
            GzDecoder::new(content.as_slice())
                .read_to_end(&mut out)
                .map_err(|e| invalid(method, &e.to_string()))?;
            content = out;
        }
        let body: Value =
            serde_json::from_slice(&content).map_err(|e| invalid(method, &e.to_string()))?;
        body["result"]["metadata"]
            .as_object()
            .filter(|m| m.contains_key("encryptedKeyChain") && m.contains_key("publicKey"))
            .cloned()
            .ok_or_else(|| invalid(method, "no E2EE key chain in the answer"))
    }

    fn device_secret(
        &self,
        meta: Map<String, Value>,
    ) -> Result<([u8; 16], BTreeMap<String, String>)> {
        let mut meta = meta_strings(&meta);
        let decode = |k: &str| {
            meta.get(k)
                .and_then(|v| STANDARD.decode(v).ok())
                .ok_or_else(|| invalid("LF1", &format!("{k} is not base64")))
        };
        let public = decode("publicKey")?;
        let chain = decode("encryptedKeyChain")?;
        let shared = self
            .curve
            .shared(&public)
            .map_err(|e| invalid("LF1", &e.0))?;
        let secret = key_chain_hash(&channel_key_iv(&shared).0, &chain);
        meta.entry("hashKeyChain".into())
            .or_insert_with(|| STANDARD.encode(secret));
        Ok((secret, meta))
    }

    fn confirm_e2ee_login(&self, verifier: &str, device_secret: &[u8]) -> Result<String> {
        let value = self.rpc.call(
            REGISTRATION_PATH,
            "confirmE2EELogin",
            &[
                (1, ThriftValue::String(verifier.into())),
                (2, ThriftValue::Binary(device_secret.to_vec())),
            ],
            &[],
            None,
        )?;
        value
            .as_ref()
            .and_then(super::value_text)
            .filter(|v| !v.is_empty())
            .ok_or_else(|| invalid("confirmE2EELogin", "no verifier in the answer"))
    }
}
