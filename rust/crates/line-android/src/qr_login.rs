use crate::e2ee::{aes256_cbc_decrypt, fold, sha256, E2eeError};
use line_core::{Device, LineError, LineResult, Transport};
use line_thrift::{CompactType, CompactWriter, ThriftValue};
use std::collections::BTreeMap;

pub struct QrLoginClient<'a, D: Device, T: Transport> {
    device: &'a D,
    transport: &'a T,
}

impl<'a, D: Device, T: Transport> QrLoginClient<'a, D, T> {
    pub fn new(device: &'a D, transport: &'a T) -> Self {
        Self { device, transport }
    }

    pub fn build_create_session(&self) -> Vec<u8> {
        CompactWriter::write_request("createSession", &[], self.device.thrift_seqid())
    }

    pub fn build_create_qr_code_for_secure(&self, session_id: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(session_id.to_string()))]);
        CompactWriter::write_request(
            "createQrCodeForSecure",
            &[(1, req)],
            self.device.thrift_seqid(),
        )
    }

    pub fn build_verify_certificate(&self, session_id: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![
            (1, ThriftValue::String(session_id.to_string())),
            (2, ThriftValue::String(String::new())),
        ]);
        CompactWriter::write_request("verifyCertificate", &[(1, req)], self.device.thrift_seqid())
    }

    pub fn build_create_pin_code(&self, session_id: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(session_id.to_string()))]);
        CompactWriter::write_request("createPinCode", &[(1, req)], self.device.thrift_seqid())
    }

    pub fn build_login_v2_for_secure(&self, session_id: &str, nonce: &str) -> Vec<u8> {
        let mut fields = vec![
            (1, ThriftValue::String(session_id.to_string())),
            (2, ThriftValue::String(self.device.system_name())),
            (3, ThriftValue::String(self.device.model_name())),
            (5, ThriftValue::String(nonce.to_string())),
        ];
        if let Some(auto_login) = self.device.auto_login_required() {
            fields.push((4, ThriftValue::Bool(auto_login)));
        }
        fields.sort_by_key(|(id, _)| *id);
        CompactWriter::write_request(
            "qrCodeLoginV2ForSecure",
            &[(1, ThriftValue::Struct(fields))],
            self.device.thrift_seqid(),
        )
    }

    pub fn build_check_qr_verified(&self, session_id: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(session_id.to_string()))]);
        CompactWriter::write_request(
            "checkQrCodeVerified",
            &[(1, req)],
            self.device.thrift_seqid(),
        )
    }

    pub fn build_check_pin_verified(&self, session_id: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![(1, ThriftValue::String(session_id.to_string()))]);
        CompactWriter::write_request(
            "checkPinCodeVerified",
            &[(1, req)],
            self.device.thrift_seqid(),
        )
    }

    pub fn post_sqr(&self, body: &[u8]) -> LineResult<Vec<u8>> {
        let resp = self
            .transport
            .post(self.device.sqr_path(), body, &BTreeMap::new(), None)?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        Ok(resp.body)
    }

    pub fn post_sqr_lp(&self, body: &[u8], session_id: &str) -> LineResult<Vec<u8>> {
        let mut headers = BTreeMap::new();
        headers.insert("x-line-access".to_string(), session_id.to_string());
        let resp = self
            .transport
            .post(self.device.sqr_lp_path(), body, &headers, None)?;
        if resp.status >= 400 {
            return Err(LineError::with_code(
                format!("HTTP {}", resp.status),
                resp.status as i64,
            ));
        }
        Ok(resp.body)
    }
}

pub fn unwrap_keychain_strict(
    shared: &[u8; 32],
    encrypted_keychain: &[u8],
    hash_keychain: Option<&[u8]>,
) -> Result<Vec<u8>, E2eeError> {
    let expected_hash = hash_keychain
        .ok_or_else(|| E2eeError::Error("missing hashKeyChain".to_string()))?;
    let key = sha256(&[shared, b"Key"]);
    let iv = fold(&sha256(&[shared, b"IV"]));
    let plain = aes256_cbc_decrypt(&key, &iv, encrypted_keychain)?;
    let actual_hash = sha256(&[&plain]);
    if actual_hash.as_slice() != expected_hash {
        return Err(E2eeError::Error("hashKeyChain mismatch".to_string()));
    }
    Ok(plain)
}

pub fn encode_qr_login_map(entries: &[(&str, &str)]) -> ThriftValue {
    let items = entries
        .iter()
        .map(|(k, v)| (ThriftValue::String((*k).to_string()), ThriftValue::String((*v).to_string())))
        .collect();
    ThriftValue::Map(CompactType::Binary, CompactType::Binary, items)
}

pub fn build_qr_url(callback_url: &str, curve_public_b64: &str) -> String {
    let sep = if callback_url.contains('?') { '&' } else { '?' };
    format!("{callback_url}{sep}secret={curve_public_b64}&e2eeVersion=1")
}

impl<'a, D: Device, T: Transport> QrLoginClient<'a, D, T> {
    pub fn run_flow<FQ, FP>(
        &self,
        nonce: &str,
        curve_public_b64: &str,
        mut on_qr: FQ,
        mut on_pin: FP,
    ) -> LineResult<crate::token_store::SavedTokens>
    where
        FQ: FnMut(&str),
        FP: FnMut(&str),
    {
        let sess_raw = self.post_sqr(&self.build_create_session())?;
        let sess_val = crate::backend::parse_thrift_reply(&sess_raw)?;
        let session_id = match sess_val {
            Some(ThriftValue::Struct(fields)) => fields
                .iter()
                .find(|(id, _)| *id == 1)
                .and_then(|(_, v)| match v {
                    ThriftValue::String(s) => Some(s.clone()),
                    ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                    _ => None,
                })
                .ok_or_else(|| LineError::new("createSession missing authSessionId"))?,
            _ => return Err(LineError::new("createSession invalid reply")),
        };

        let qr_raw = self.post_sqr(&self.build_create_qr_code_for_secure(&session_id))?;
        let qr_val = crate::backend::parse_thrift_reply(&qr_raw)?;
        let callback_url = match qr_val {
            Some(ThriftValue::Struct(fields)) => fields
                .iter()
                .find(|(id, _)| *id == 1)
                .and_then(|(_, v)| match v {
                    ThriftValue::String(s) => Some(s.clone()),
                    ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                    _ => None,
                })
                .ok_or_else(|| LineError::new("createQrCodeForSecure missing callbackUrl"))?,
            _ => return Err(LineError::new("createQrCodeForSecure invalid reply")),
        };
        on_qr(&build_qr_url(&callback_url, curve_public_b64));

        let _ = self.post_sqr_lp(&self.build_check_qr_verified(&session_id), &session_id)?;

        let cert_res = self
            .post_sqr(&self.build_verify_certificate(&session_id))
            .and_then(|raw| crate::backend::parse_thrift_reply(&raw));
        let needs_pin = match cert_res {
            Ok(_) => false,
            Err(e) if e.code == Some(2) => true,
            Err(e) => return Err(e),
        };
        if needs_pin {
            let pin_raw = self.post_sqr(&self.build_create_pin_code(&session_id))?;
            let pin_val = crate::backend::parse_thrift_reply(&pin_raw)?;
            let pin = match pin_val {
                Some(ThriftValue::Struct(fields)) => fields
                    .iter()
                    .find(|(id, _)| *id == 1)
                    .and_then(|(_, v)| match v {
                        ThriftValue::String(s) => Some(s.clone()),
                        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                        _ => None,
                    })
                    .ok_or_else(|| LineError::new("createPinCode missing pinCode"))?,
                _ => return Err(LineError::new("createPinCode invalid reply")),
            };
            on_pin(&pin);
            let _ = self.post_sqr_lp(&self.build_check_pin_verified(&session_id), &session_id)?;
        }

        let login_raw = self.post_sqr(&self.build_login_v2_for_secure(&session_id, nonce))?;
        let login_val = crate::backend::parse_thrift_reply(&login_raw)?;
        let mut tokens = crate::token_store::SavedTokens::default();
        if let Some(ThriftValue::Struct(fields)) = login_val {
            let mut fallback_access = None;
            for (fid, v) in fields {
                match (fid, v) {
                    (2, ThriftValue::String(s)) => fallback_access = Some(s),
                    (2, ThriftValue::Binary(b)) => {
                        fallback_access = Some(String::from_utf8_lossy(&b).into_owned());
                    }
                    (3, ThriftValue::Struct(v3)) => {
                        for (k, val) in v3 {
                            let s = match val {
                                ThriftValue::String(s) => Some(s),
                                ThriftValue::Binary(b) => Some(String::from_utf8_lossy(&b).into_owned()),
                                _ => None,
                            };
                            match k {
                                1 => {
                                    if let Some(tok) = s {
                                        tokens.access_token = tok;
                                    }
                                }
                                2 => tokens.refresh_token = s,
                                _ => {}
                            }
                        }
                    }
                    (4, ThriftValue::String(s)) => tokens.mid = s,
                    (4, ThriftValue::Binary(b)) => {
                        tokens.mid = String::from_utf8_lossy(&b).into_owned();
                    }
                    _ => {}
                }
            }
            if tokens.access_token.is_empty() {
                if let Some(acc) = fallback_access {
                    tokens.access_token = acc;
                }
            }
        }
        if tokens.access_token.is_empty() {
            return Err(LineError::new("qrCodeLoginV2ForSecure missing accessToken"));
        }
        Ok(tokens)
    }
}

pub fn generate_curve_keypair() -> ([u8; 32], String) {
    use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
    let priv_key = crate::e2ee::random_bytes::<32>();
    let pub_key = crate::e2ee::public_of(&priv_key);
    (priv_key, BASE64.encode(pub_key))
}

impl<'a, D: Device, T: Transport> QrLoginClient<'a, D, T> {
    pub fn build_verify_certificate_with(&self, session_id: &str, cert: &str) -> Vec<u8> {
        let req = ThriftValue::Struct(vec![
            (1, ThriftValue::String(session_id.to_string())),
            (2, ThriftValue::String(cert.to_string())),
        ]);
        CompactWriter::write_request("verifyCertificate", &[(1, req)], self.device.thrift_seqid())
    }

    pub fn run_flow_and_save<FQ, FP>(
        &self,
        nonce: &str,
        tokens_path: &std::path::Path,
        e2ee_keys_path: &std::path::Path,
        saved_cert: &str,
        mut on_qr: FQ,
        mut on_pin: FP,
    ) -> LineResult<crate::token_store::SavedTokens>
    where
        FQ: FnMut(&str),
        FP: FnMut(&str),
    {
        let (priv_key, pub_b64) = generate_curve_keypair();
        let sess_raw = self.post_sqr(&self.build_create_session())?;
        let sess_val = crate::backend::parse_thrift_reply(&sess_raw)?;
        let session_id = match sess_val {
            Some(ThriftValue::Struct(fields)) => fields
                .iter()
                .find(|(id, _)| *id == 1)
                .and_then(|(_, v)| match v {
                    ThriftValue::String(s) => Some(s.clone()),
                    ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                    _ => None,
                })
                .ok_or_else(|| LineError::new("createSession missing authSessionId"))?,
            _ => return Err(LineError::new("createSession invalid reply")),
        };

        let qr_raw = self.post_sqr(&self.build_create_qr_code_for_secure(&session_id))?;
        let qr_val = crate::backend::parse_thrift_reply(&qr_raw)?;
        let callback_url = match qr_val {
            Some(ThriftValue::Struct(fields)) => fields
                .iter()
                .find(|(id, _)| *id == 1)
                .and_then(|(_, v)| match v {
                    ThriftValue::String(s) => Some(s.clone()),
                    ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                    _ => None,
                })
                .ok_or_else(|| LineError::new("createQrCodeForSecure missing callbackUrl"))?,
            _ => return Err(LineError::new("createQrCodeForSecure invalid reply")),
        };
        on_qr(&build_qr_url(&callback_url, &pub_b64));

        let _ = self.post_sqr_lp(&self.build_check_qr_verified(&session_id), &session_id)?;

        let cert_res = self
            .post_sqr(&self.build_verify_certificate_with(&session_id, saved_cert))
            .and_then(|raw| crate::backend::parse_thrift_reply(&raw));
        let needs_pin = match cert_res {
            Ok(_) => false,
            Err(e) if e.code == Some(2) => true,
            Err(e) => return Err(e),
        };
        if needs_pin {
            let pin_raw = self.post_sqr(&self.build_create_pin_code(&session_id))?;
            let pin_val = crate::backend::parse_thrift_reply(&pin_raw)?;
            let pin = match pin_val {
                Some(ThriftValue::Struct(fields)) => fields
                    .iter()
                    .find(|(id, _)| *id == 1)
                    .and_then(|(_, v)| match v {
                        ThriftValue::String(s) => Some(s.clone()),
                        ThriftValue::Binary(b) => Some(String::from_utf8_lossy(b).into_owned()),
                        _ => None,
                    })
                    .ok_or_else(|| LineError::new("createPinCode missing pinCode"))?,
                _ => return Err(LineError::new("createPinCode invalid reply")),
            };
            on_pin(&pin);
            let _ = self.post_sqr_lp(&self.build_check_pin_verified(&session_id), &session_id)?;
        }

        let login_raw = self.post_sqr(&self.build_login_v2_for_secure(&session_id, nonce))?;
        let login_val = crate::backend::parse_thrift_reply(&login_raw)?;
        let mut tokens = crate::token_store::SavedTokens::default();
        let mut meta_map: BTreeMap<String, Vec<u8>> = BTreeMap::new();
        if let Some(ThriftValue::Struct(fields)) = login_val {
            let mut fallback_access = None;
            for (fid, v) in fields {
                match (fid, v) {
                    (2, ThriftValue::String(s)) => fallback_access = Some(s),
                    (2, ThriftValue::Binary(b)) => {
                        fallback_access = Some(String::from_utf8_lossy(&b).into_owned());
                    }
                    (3, ThriftValue::Struct(v3)) => {
                        for (k, val) in v3 {
                            let s = match val {
                                ThriftValue::String(s) => Some(s),
                                ThriftValue::Binary(b) => Some(String::from_utf8_lossy(&b).into_owned()),
                                _ => None,
                            };
                            match k {
                                1 => {
                                    if let Some(tok) = s {
                                        tokens.access_token = tok;
                                    }
                                }
                                2 => tokens.refresh_token = s,
                                _ => {}
                            }
                        }
                    }
                    (4, ThriftValue::String(s)) => tokens.mid = s,
                    (4, ThriftValue::Binary(b)) => {
                        tokens.mid = String::from_utf8_lossy(&b).into_owned();
                    }
                    (10, ThriftValue::Map(_, _, entries)) => {
                        for (mk, mv) in entries {
                            let ks = match mk {
                                ThriftValue::String(s) => s,
                                ThriftValue::Binary(b) => String::from_utf8_lossy(&b).into_owned(),
                                _ => continue,
                            };
                            let vb = match mv {
                                ThriftValue::Binary(b) => b,
                                ThriftValue::String(s) => s.into_bytes(),
                                _ => continue,
                            };
                            meta_map.insert(ks, vb);
                        }
                    }
                    _ => {}
                }
            }
            if tokens.access_token.is_empty() {
                if let Some(acc) = fallback_access {
                    tokens.access_token = acc;
                }
            }
        }
        if tokens.access_token.is_empty() {
            return Err(LineError::new("qrCodeLoginV2ForSecure missing accessToken"));
        }

        if let (Some(peer_pub_b64), Some(enc_kc)) = (meta_map.get("publicKey"), meta_map.get("encryptedKeyChain")) {
            use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
            if let (Ok(peer_pub_vec), Ok(enc_vec)) = (
                BASE64.decode(peer_pub_b64),
                BASE64.decode(enc_kc),
            ) {
                if peer_pub_vec.len() == 32 {
                    let mut peer_pub = [0u8; 32];
                    peer_pub.copy_from_slice(&peer_pub_vec);
                    let shared = crate::e2ee::shared_secret(&priv_key, &peer_pub);
                    let hash_kc = meta_map
                        .get("hashKeyChain")
                        .and_then(|h| BASE64.decode(h).ok());
                    if let Ok(plain_kc) = unwrap_keychain_strict(&shared, &enc_vec, hash_kc.as_deref()) {
                        let out = serde_json::json!({
                            tokens.mid.clone(): {
                                "0": { "raw": BASE64.encode(plain_kc) }
                            }
                        });
                        if let Some(parent) = e2ee_keys_path.parent() {
                            let _ = std::fs::create_dir_all(parent);
                        }
                        let _ = std::fs::write(e2ee_keys_path, out.to_string());
                    }
                }
            }
        }

        crate::token_store::save_tokens(tokens_path, &tokens)?;
        Ok(tokens)
    }
}
