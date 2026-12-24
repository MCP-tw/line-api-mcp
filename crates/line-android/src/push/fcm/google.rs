use std::io::{self, Write};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use flate2::write::GzEncoder;
use flate2::Compression;
use serde_json::{json, Value};

use super::{failure, Device, Installation, Receiver};
use crate::call::planet::proto::{decode, Pb};
use crate::config::AndroidConfig;
use crate::push::Result;
use crate::talk::legy::urlencode;
use crate::transport::Response;

const CHECKIN_URL: &str = "https://android.clients.google.com/checkin";
const REGISTER_URL: &str = "https://android.clients.google.com/c2dm/register3";
const INSTALLATIONS_URL: &str =
    "https://firebaseinstallations.googleapis.com/v1/projects/jp-naver-line/installations";
const PACKAGE: &str = "jp.naver.line.android";
const CERTIFICATE: &str = "89396dc419292473972813922867e6973d6f5c50";
const SENDER: &str = "4586549225";
const APP_ID: &str = "1:4586549225:android:9581cf5057737b34";
const APP_VERSION_CODE: &str = "262000117";
const TARGET_SDK: &str = "36";
const FIREBASE_VERSION: &str = "fcm-26.0.1";
const INSTALLATIONS_VERSION: &str = "a:20.0.0";
const PLAY_SERVICES_VERSION: &str = "254730035";
const APP_NAME_HASH: &str = "R1dAH9Ui7M-ynoznwBdw01tLxhI";
const NO_HEARTBEATS: &str = r#"{"heartbeats":[],"version":"2"}"#;

impl Receiver<'_> {
    pub(super) fn check_in(&self) -> Result<Device> {
        let c = self.config;
        let sdk = c.sdk_version().parse().unwrap_or_default();
        let build = Pb::new()
            .str(3, &c.brand)
            .str(6, "android-google")
            .uint(10, sdk)
            .str(11, &c.model)
            .str(12, &c.brand)
            .build();
        let event = Pb::new()
            .str(1, "event_log_start")
            .uint(3, (self.now_ms)() as u64)
            .build();
        let checkin = Pb::new()
            .bytes(1, &build)
            .uint(2, 0)
            .bytes(3, &event)
            .uint(9, 0)
            .build();
        let body = Pb::new()
            .uint(2, 0)
            .bytes(4, &checkin)
            .str(6, &c.locale)
            .uint(14, 3)
            .uint(20, 0)
            .build();
        let headers = [
            ("Content-Type", "application/x-protobuffer"),
            ("Content-Encoding", "gzip"),
            ("User-Agent", "Android-Checkin/2.0"),
        ];
        let res = (self.google.post)(CHECKIN_URL, &headers, &gzip(&body)?)?;
        let fields = decode(&res.content).ok().filter(|_| res.status == 200);
        let ids = fields.and_then(|f| Some((f.uint(7)?, f.uint(8)?)));
        let Some((android_id, security_token)) = ids else {
            return Err(failure(format!("Google checkin: HTTP {}", res.status)));
        };
        Ok(Device {
            android_id,
            security_token,
            installation: None,
            token: None,
            received: Vec::new(),
        })
    }

    pub(super) fn authorize(&self, known: Option<Installation>) -> Result<(Installation, String)> {
        if let Some(installation) = known {
            let url = format!(
                "{INSTALLATIONS_URL}/{}/authTokens:generate",
                installation.fid
            );
            let body = json!({"installation": {"sdkVersion": INSTALLATIONS_VERSION}});
            let auth = format!("FIS_v2 {}", installation.refresh_token);
            let res = self.installations(&url, &body, &[("Authorization", &auth)])?;
            if !matches!(res.status, 401 | 404) {
                let token = text(&reply(&res)?, "/token")?;
                return Ok((installation, token));
            }
        }
        let body = json!({
            "fid": new_fid(), "appId": APP_ID, "authVersion": "FIS_v2",
            "sdkVersion": INSTALLATIONS_VERSION,
        });
        let res = reply(&self.installations(INSTALLATIONS_URL, &body, &[])?)?;
        let installation = Installation {
            fid: text(&res, "/fid")?,
            refresh_token: text(&res, "/refreshToken")?,
        };
        Ok((installation, text(&res, "/authToken/token")?))
    }

    fn installations(&self, url: &str, body: &Value, extra: &[(&str, &str)]) -> Result<Response> {
        let agent = self.config.dalvik_user_agent();
        let certificate = CERTIFICATE.to_uppercase();
        let heartbeat = URL_SAFE_NO_PAD.encode(gzip(NO_HEARTBEATS.as_bytes())?);
        let mut headers = vec![
            ("Content-Type", "application/json"),
            ("Accept", "application/json"),
            ("Content-Encoding", "gzip"),
            ("Cache-Control", "no-cache"),
            ("X-Android-Package", PACKAGE),
            ("X-Android-Cert", &certificate),
            ("x-firebase-client", &heartbeat),
            ("x-goog-api-key", &self.google.api_key),
            ("User-Agent", &agent),
        ];
        headers.extend_from_slice(extra);
        let body = gzip(body.to_string().as_bytes())?;
        Ok((self.google.post)(url, &headers, &body)?)
    }

    pub(super) fn register(&self, device: &Device, auth: &str) -> Result<String> {
        let c = self.config;
        let fid = device.installation.as_ref().map_or("", |i| &i.fid);
        let body = urlencode(&[
            ("app", PACKAGE),
            ("cert", CERTIFICATE),
            ("app_ver", APP_VERSION_CODE),
            ("sender", SENDER),
            ("target_ver", TARGET_SDK),
            ("X-scope", "*"),
            ("X-subtype", SENDER),
            ("X-gmp_app_id", APP_ID),
            ("X-osv", &c.sdk_version()),
            ("X-app_ver", APP_VERSION_CODE),
            ("X-app_ver_name", &c.app_version),
            ("X-cliv", FIREBASE_VERSION),
            ("X-gmsv", PLAY_SERVICES_VERSION),
            ("X-appid", fid),
            ("X-Goog-Firebase-Installations-Auth", auth),
            ("X-firebase-app-name-hash", APP_NAME_HASH),
            ("device", &device.android_id.to_string()),
        ]);
        let login = format!("AidLogin {}:{}", device.android_id, device.security_token);
        let agent = format!("Android-GCM/1.5 ({} {})", codename(c), c.build_id);
        let headers = [
            ("Authorization", login.as_str()),
            ("app", PACKAGE),
            ("User-Agent", &agent),
            ("Content-Type", "application/x-www-form-urlencoded"),
        ];
        let res = (self.google.post)(REGISTER_URL, &headers, body.as_bytes())?;
        let answer = String::from_utf8_lossy(&res.content);
        match answer.trim().strip_prefix("token=") {
            Some(token) if res.status == 200 && !token.is_empty() => Ok(token.into()),
            _ => {
                let reason = answer.trim().strip_prefix("Error=").unwrap_or("no token");
                if res.status == 401 || reason == "AUTHENTICATION_FAILED" {
                    self.store.device().set_push_registration(None)?;
                }
                Err(failure(format!(
                    "FCM register: HTTP {} {reason}",
                    res.status
                )))
            }
        }
    }
}

fn reply(res: &Response) -> Result<Value> {
    if res.status != 200 {
        return Err(failure(format!(
            "Firebase installations: HTTP {}",
            res.status
        )));
    }
    Ok(serde_json::from_slice(&res.content).map_err(io::Error::other)?)
}

fn text(v: &Value, pointer: &str) -> Result<String> {
    v.pointer(pointer)
        .and_then(Value::as_str)
        .map(String::from)
        .ok_or_else(|| failure(format!("Firebase installations: no {pointer}")))
}

fn new_fid() -> String {
    let mut raw = [0u8; 17];
    getrandom::fill(&mut raw).expect("OS random source");
    raw[0] = raw[0] & 0x0f | 0x70;
    let mut fid = URL_SAFE_NO_PAD.encode(raw);
    fid.truncate(22);
    fid
}

fn gzip(data: &[u8]) -> io::Result<Vec<u8>> {
    let mut out = GzEncoder::new(Vec::new(), Compression::default());
    out.write_all(data)?;
    out.finish()
}

fn codename(config: &AndroidConfig) -> &str {
    match config.model.as_str() {
        "SM-X710" => "gts9wifi",
        "SM-X810" => "gts9pwifi",
        "SM-X910" => "gts9uwifi",
        "SM-X510" => "gts9fewifi",
        "SM-X610" => "gts9fepwifi",
        "SM-X700" => "gts8wifi",
        "SM-X900" => "gts8uwifi",
        "SM-X210" => "gta9pwifi",
        other => other,
    }
}
