use std::collections::BTreeMap;

use aes::cipher::{BlockEncrypt, KeyInit};
use aes::Aes256;
use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use line_core::thrift::compact::CompactReader;
use line_core::thrift::ThriftValue;
use line_store::KeyPair;
use thiserror::Error;

use super::{int, last};
use crate::e2ee::crypto::{cbc_decrypt, fold, generate_key, public_of, sha, shared_secret};

#[derive(Debug, Error, PartialEq, Eq)]
#[error("{0}")]
pub struct KeyChainError(pub String);

fn fail<T>(message: impl Into<String>) -> Result<T, KeyChainError> {
    Err(KeyChainError(message.into()))
}

pub struct CurveKey {
    private: [u8; 32],
    public: [u8; 32],
}

impl CurveKey {
    pub fn generate() -> Self {
        let (private, public) = generate_key();
        Self { private, public }
    }

    pub fn from_private(private: [u8; 32]) -> Self {
        let public = public_of(&private).expect("32-byte key");
        Self { private, public }
    }

    pub(super) fn public(&self) -> &[u8; 32] {
        &self.public
    }

    pub fn public_b64(&self) -> String {
        STANDARD.encode(self.public)
    }

    pub(super) fn shared(&self, peer_public: &[u8]) -> Result<[u8; 32], KeyChainError> {
        shared_secret(&self.private, peer_public).map_err(|e| KeyChainError(e.to_string()))
    }
}

pub fn channel_key_iv(shared: &[u8]) -> ([u8; 32], [u8; 16]) {
    (sha(&[shared, b"Key"]), fold(&sha(&[shared, b"IV"])))
}

pub fn key_chain_hash(key: &[u8; 32], encrypted_key_chain: &[u8]) -> [u8; 16] {
    let mut block = fold(&sha(&[encrypted_key_chain])).into();
    Aes256::new(key.into()).encrypt_block(&mut block);
    block.into()
}

fn b64(text: &str) -> Result<Vec<u8>, KeyChainError> {
    let clean: String = text
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '/' | '='))
        .collect();
    STANDARD
        .decode(clean)
        .map_err(|e| KeyChainError(e.to_string()))
}

pub fn unwrap_key_chain(
    curve: &CurveKey,
    meta: &BTreeMap<String, String>,
) -> Result<Vec<KeyPair>, KeyChainError> {
    let get = |k: &str| meta.get(k).map(String::as_str);
    if let Some(code) = get("errorCode").filter(|c| !c.is_empty() && *c != "SUCCESS") {
        return fail(format!("login metaData errorCode={code}"));
    }
    let (Some(chain), Some(public)) = (get("encryptedKeyChain"), get("publicKey")) else {
        return fail("login metaData has no E2EE key chain");
    };
    let Some(hash) = get("hashKeyChain").filter(|h| !h.is_empty()) else {
        return fail("login metaData has no hashKeyChain; LINE for Android does not decrypt such a key chain");
    };
    let (key, iv) = channel_key_iv(&curve.shared(&b64(public)?)?);
    let ct = b64(chain)?;
    if b64(hash)? != key_chain_hash(&key, &ct) {
        return fail("hashKeyChain does not match the encrypted key chain (wrong channel key?)");
    }
    if ct.is_empty() || !ct.len().is_multiple_of(16) {
        return fail("encryptedKeyChain is not a whole number of AES blocks");
    }
    let plain = cbc_decrypt(&key, &iv, &ct).map_err(|_| {
        KeyChainError("key chain has bad PKCS7 padding (wrong channel key?)".into())
    })?;
    let fields = CompactReader::new(&plain).read_struct().map_err(|e| {
        KeyChainError(format!(
            "key chain did not decode (wrong channel key?): {e}"
        ))
    })?;
    let entries = match last(&fields, 1) {
        Some(ThriftValue::List(_, items)) if !items.is_empty() => items,
        _ => return fail("key chain is empty"),
    };
    let mut keys = BTreeMap::new();
    for entry in entries {
        let ThriftValue::Struct(k) = entry else {
            return fail("key chain entry has no 32-byte key pair");
        };
        let (Some(public_key), Some(private_key)) = (bytes32(k, 4), bytes32(k, 5)) else {
            return fail("key chain entry has no 32-byte key pair");
        };
        let key_id = int(k, 2).unwrap_or(0);
        let version = int(k, 1).filter(|&v| v != 0).unwrap_or(1);
        let created_time = int(k, 6).unwrap_or(0);
        keys.insert(
            key_id,
            KeyPair {
                key_id,
                version,
                public_key,
                private_key,
                created_time,
            },
        );
    }
    if let Some(expected) = get("keyId").filter(|e| !e.is_empty()) {
        let digits = expected.trim_start_matches('-');
        if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
            let present = expected
                .parse::<i64>()
                .is_ok_and(|id| keys.contains_key(&id));
            if !present {
                return fail(format!("key chain does not contain keyId {expected}"));
            }
        }
    }
    Ok(keys.into_values().collect())
}

fn bytes32(fields: &[(i16, ThriftValue)], id: i16) -> Option<Vec<u8>> {
    match last(fields, id)? {
        ThriftValue::Binary(b) if b.len() == 32 => Some(b.clone()),
        _ => None,
    }
}
