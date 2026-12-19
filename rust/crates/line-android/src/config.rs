//! Identity of LINE for Android 26.19.0 in tablet mode (`ANDROIDSECONDARY`).
//!
//! Mirrors `src/android/config.py`.

use line_core::Device;
use std::collections::BTreeMap;

pub const DEFAULT_HOST: &str = "https://legy.line-apps.com";
pub const DEFAULT_APP_VERSION: &str = "26.19.0";
pub const DEFAULT_OS_VERSION: &str = "14";
pub const DEFAULT_MODEL: &str = "SM-X710";
pub const DEFAULT_BUILD_ID: &str = "UP1A.231005.007";
pub const DEFAULT_LOCALE: &str = "zh_TW";
pub const DEVICE_TYPE: &str = "ANDROIDSECONDARY";

pub const TALK_PATH: &str = "/S4";
pub const RELATION_PATH: &str = "/RE4";
pub const CHANNEL_PATH: &str = "/CH4";
pub const SQUARE_PATH: &str = "/SQ1";
pub const SHOP_PATH: &str = "/TSHOP4";
pub const USER_SETTING_PATH: &str = "/US4";
pub const AUTH_PATH: &str = "/RS4";
pub const SYNC_PATH: &str = "/SYNC4";
pub const TOKEN_REFRESH_PATH: &str = "/EXT/auth/tokenrefresh/v1";
pub const SQR_PATH: &str = "/acct/lgn/sq/v1";
pub const SQR_LP_PATH: &str = "/acct/lp/lgn/sq/v1";

pub const NOTE_CHANNEL_ID: &str = "1655599932";
pub const NOTE_PREFIX: &str = "/ext/note/nt";

#[derive(Debug, Clone)]
pub struct AndroidConfig {
    pub host: String,
    pub app_version: String,
    pub os_version: String,
    pub model: String,
    pub build_id: String,
    pub locale: String,
    pub app_override: Option<String>,
    pub ua_override: Option<String>,
}

impl Default for AndroidConfig {
    fn default() -> Self {
        Self {
            host: DEFAULT_HOST.to_string(),
            app_version: DEFAULT_APP_VERSION.to_string(),
            os_version: DEFAULT_OS_VERSION.to_string(),
            model: DEFAULT_MODEL.to_string(),
            build_id: DEFAULT_BUILD_ID.to_string(),
            locale: DEFAULT_LOCALE.to_string(),
            app_override: None,
            ua_override: None,
        }
    }
}

impl AndroidConfig {
    pub fn from_env() -> Self {
        Self {
            host: std::env::var("LINE_ANDROID_HOST").unwrap_or_else(|_| DEFAULT_HOST.to_string()),
            app_version: std::env::var("LINE_ANDROID_VERSION")
                .unwrap_or_else(|_| DEFAULT_APP_VERSION.to_string()),
            os_version: std::env::var("LINE_ANDROID_OS")
                .unwrap_or_else(|_| DEFAULT_OS_VERSION.to_string()),
            model: std::env::var("LINE_ANDROID_MODEL")
                .unwrap_or_else(|_| DEFAULT_MODEL.to_string()),
            build_id: std::env::var("LINE_ANDROID_BUILD_ID")
                .unwrap_or_else(|_| DEFAULT_BUILD_ID.to_string()),
            locale: std::env::var("LINE_LOCALE").unwrap_or_else(|_| DEFAULT_LOCALE.to_string()),
            app_override: std::env::var("LINE_ANDROID_APP").ok(),
            ua_override: std::env::var("LINE_ANDROID_UA").ok(),
        }
    }

    pub fn locale_country(&self, locale: &str) -> String {
        let normalized = locale.replace('-', "_");
        let (_, country) = normalized.split_once('_').unwrap_or((&normalized, ""));
        if country.is_empty() {
            String::new()
        } else {
            country.split('_').next_back().unwrap_or("").to_uppercase()
        }
    }

    pub fn note_user_agent(&self, locale: &str) -> String {
        let normalized = locale.replace('-', "_");
        let (lang_raw, country_raw) = normalized.split_once('_').unwrap_or((&normalized, ""));
        let lang = if lang_raw.is_empty() {
            "en".to_string()
        } else {
            lang_raw.to_lowercase()
        };
        let country = if country_raw.is_empty() {
            String::new()
        } else {
            country_raw
                .split('_')
                .next_back()
                .unwrap_or("")
                .to_uppercase()
        };
        format!(
            "androidapp.line/{} (Linux; U; Android {}; {}-{}; {} Build/{})",
            self.app_version, self.os_version, lang, country, self.model, self.build_id
        )
    }

    pub fn shop_language(&self, locale: &str) -> String {
        let normalized = locale.replace('-', "_");
        let (lang_raw, country_raw) = normalized.split_once('_').unwrap_or((&normalized, ""));
        let lang = lang_raw.to_lowercase();
        let country = country_raw.to_uppercase();
        if country == "TW" {
            return "zh_TW".to_string();
        }
        if country == "CN" {
            return "zh_CN".to_string();
        }
        if country == "HK" && lang == "zh" {
            return "zh_HK".to_string();
        }
        if lang == "pt" || (lang == "es" && country == "ES") {
            return if country.is_empty() {
                lang
            } else {
                format!("{lang}_{country}")
            };
        }
        lang
    }

    pub fn lal(&self, locale: &str) -> String {
        let normalized = locale.replace('-', "_");
        let (lang_raw, country_raw) = normalized.split_once('_').unwrap_or((&normalized, ""));
        let mut lang = lang_raw.to_lowercase();
        let country = country_raw.to_uppercase();
        if lang == "zh" {
            lang = match country.as_str() {
                "CN" => "zh-Hans".to_string(),
                "TW" => "zh-Hant".to_string(),
                _ => "zh".to_string(),
            };
        } else if lang == "in" {
            lang = "id".to_string();
        }
        if country.is_empty() {
            lang
        } else {
            format!("{lang}_{country}")
        }
    }
}

/// Device implementation for LINE for Android 26.19.0 tablet mode (`ANDROIDSECONDARY`).
#[derive(Debug, Clone, Default)]
pub struct AndroidTabletDevice {
    pub config: AndroidConfig,
}

impl AndroidTabletDevice {
    pub fn new(config: AndroidConfig) -> Self {
        Self { config }
    }
}

impl Device for AndroidTabletDevice {
    fn name(&self) -> &str {
        "android"
    }

    fn label(&self) -> String {
        format!("LINE for Android {} (tablet)", self.config.app_version)
    }

    fn device_type(&self) -> &str {
        DEVICE_TYPE
    }

    fn host(&self) -> String {
        self.config.host.clone()
    }

    fn talk_path(&self) -> &str {
        TALK_PATH
    }

    fn auth_path(&self) -> &str {
        AUTH_PATH
    }

    fn sync_path(&self) -> &str {
        SYNC_PATH
    }

    fn token_refresh_path(&self) -> &str {
        TOKEN_REFRESH_PATH
    }

    fn sqr_path(&self) -> &str {
        SQR_PATH
    }

    fn sqr_lp_path(&self) -> &str {
        SQR_LP_PATH
    }

    fn thrift_seqid(&self) -> i32 {
        1
    }

    fn send_saved_certificate(&self) -> bool {
        false
    }

    fn auto_login_required(&self) -> Option<bool> {
        Some(true)
    }

    fn honor_retry_after(&self) -> bool {
        true
    }

    fn honor_x_lc(&self) -> bool {
        true
    }

    fn honor_next_access(&self) -> bool {
        false
    }

    fn honor_refresh_required(&self) -> bool {
        true
    }

    fn keychain_strict(&self) -> bool {
        true
    }

    fn pin_poll_timeout_secs(&self) -> Option<u64> {
        Some(120)
    }

    fn app_name(&self) -> String {
        if let Some(ref ov) = self.config.app_override {
            return ov.clone();
        }
        format!(
            "{}\t{}\tAndroid OS\t{}",
            DEVICE_TYPE,
            self.config.app_version,
            self.config.os_version.replace('\t', "")
        )
    }

    fn user_agent(&self) -> String {
        if let Some(ref ov) = self.config.ua_override {
            return ov.clone();
        }
        format!("Line/{}", self.config.app_version)
    }

    fn headers(&self) -> BTreeMap<String, String> {
        let mut h = BTreeMap::new();
        h.insert("accept-encoding".to_string(), "gzip".to_string());
        h.insert("content-type".to_string(), "application/x-thrift".to_string());
        h.insert("user-agent".to_string(), self.user_agent());
        h.insert("x-line-application".to_string(), self.app_name());
        h.insert("x-lal".to_string(), self.config.lal(&self.config.locale));
        h.insert("x-lpv".to_string(), "1".to_string());
        h
    }

    fn system_name(&self) -> String {
        self.config.model.clone()
    }

    fn model_name(&self) -> String {
        self.config.model.clone()
    }
}
