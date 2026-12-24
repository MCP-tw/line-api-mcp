use std::env;

pub const DEFAULT_MODEL: &str = "SM-X710";
pub const MODELS: [&str; 8] = [
    DEFAULT_MODEL,
    "SM-X810",
    "SM-X910",
    "SM-X510",
    "SM-X610",
    "SM-X700",
    "SM-X900",
    "SM-X210",
];
pub const DEVICE_TYPE: &str = "ANDROIDSECONDARY";
pub const TALK_PATH: &str = "/S4";
pub const RELATION_PATH: &str = "/RE4";
pub const CHANNEL_PATH: &str = "/CH4";
pub const SQUARE_PATH: &str = "/SQ1";
pub const SHOP_PATH: &str = "/TSHOP4";
pub const USER_SETTING_PATH: &str = "/US4";
pub const AUTH_PATH: &str = "/RS4";
pub const TOKEN_REFRESH_PATH: &str = "/EXT/auth/tokenrefresh/v1";
pub const SQR_PATH: &str = "/acct/lgn/sq/v1";
pub const SQR_LP_PATH: &str = "/acct/lp/lgn/sq/v1";
pub const TALK_SERVICE_PATH: &str = "/api/v3/TalkService.do";
pub const REGISTRATION_PATH: &str = "/api/v4p/rs";
pub const E2EE_LOGIN_PATH: &str = "/LF1";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LegyService {
    Note,
    MyHome,
    SquareNote,
    Timeline,
    Album,
}

impl LegyService {
    pub fn for_home(home_id: &str) -> Self {
        if home_id.starts_with('s') {
            Self::SquareNote
        } else {
            Self::MyHome
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Note => "note",
            Self::MyHome => "myhome",
            Self::SquareNote => "square note",
            Self::Timeline => "timeline",
            Self::Album => "album",
        }
    }

    pub fn prefix(self) -> &'static str {
        match self {
            Self::Note | Self::Timeline => "/ext/note/nt",
            Self::MyHome => "/mh",
            Self::SquareNote => "/sn",
            Self::Album => "/ext/album",
        }
    }

    pub fn channel_id(self) -> &'static str {
        match self {
            Self::Note => "1655599932",
            Self::MyHome | Self::SquareNote | Self::Timeline => "1341209850",
            Self::Album => "1375220249",
        }
    }
}

pub fn model_for(android_id: &str) -> &'static str {
    let id = u64::from_str_radix(android_id, 16).unwrap_or_default();
    MODELS[(id % MODELS.len() as u64) as usize]
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AndroidConfig {
    pub host: String,
    pub app_version: String,
    pub os_version: String,
    pub brand: String,
    pub model: String,
    pub build_id: String,
    pub locale: String,
    pub app_override: Option<String>,
    pub ua_override: Option<String>,
    pub fcm: bool,
}

impl Default for AndroidConfig {
    fn default() -> Self {
        Self {
            host: "https://legy.line-apps.com".into(),
            app_version: "26.20.0".into(),
            os_version: "14".into(),
            brand: "samsung".into(),
            model: DEFAULT_MODEL.into(),
            build_id: "UP1A.231005.007".into(),
            locale: "zh_TW".into(),
            app_override: None,
            ua_override: None,
            fcm: true,
        }
    }
}

fn split_locale(locale: &str) -> (String, String) {
    let normalized = locale.replace('-', "_");
    let (lang, country) = normalized.split_once('_').unwrap_or((&normalized, ""));
    (lang.to_string(), country.to_string())
}

impl AndroidConfig {
    pub fn from_env(model: &str) -> Self {
        let d = Self::default();
        let var = |name: &str, default: String| env::var(name).unwrap_or(default);
        let non_empty = |name: &str| env::var(name).ok().filter(|v| !v.is_empty());
        Self {
            host: var("LINE_ANDROID_HOST", d.host),
            app_version: var("LINE_ANDROID_VERSION", d.app_version),
            os_version: var("LINE_ANDROID_OS", d.os_version),
            brand: var("LINE_ANDROID_BRAND", d.brand),
            model: var("LINE_ANDROID_MODEL", model.into()),
            build_id: var("LINE_ANDROID_BUILD_ID", d.build_id),
            locale: var("LINE_LOCALE", d.locale),
            app_override: non_empty("LINE_ANDROID_APP"),
            ua_override: non_empty("LINE_ANDROID_UA"),
            fcm: var("LINE_ANDROID_FCM", "1".into()) != "0",
        }
    }

    pub fn sdk_version(&self) -> String {
        match self
            .os_version
            .split('.')
            .next()
            .unwrap_or_default()
            .parse()
        {
            Ok(12) => "31".into(),
            Ok(major @ 13..) => (major + 20u32).to_string(),
            _ => self.os_version.clone(),
        }
    }

    fn locale_or_default<'a>(&'a self, locale: Option<&'a str>) -> &'a str {
        locale.filter(|l| !l.is_empty()).unwrap_or(&self.locale)
    }

    pub fn locale_country(&self, locale: Option<&str>) -> String {
        let (_, country) = split_locale(self.locale_or_default(locale));
        country
            .rsplit('_')
            .next()
            .unwrap_or_default()
            .to_uppercase()
    }

    pub fn dalvik_user_agent(&self) -> String {
        format!(
            "Dalvik/2.1.0 (Linux; U; Android {}; {} Build/{})",
            self.os_version, self.model, self.build_id
        )
    }

    pub fn note_user_agent(&self, locale: Option<&str>) -> String {
        let (lang, country) = split_locale(self.locale_or_default(locale));
        let lang = if lang.is_empty() {
            "en".to_string()
        } else {
            lang.to_lowercase()
        };
        let country = country
            .rsplit('_')
            .next()
            .unwrap_or_default()
            .to_uppercase();
        format!(
            "androidapp.line/{} (Linux; U; Android {}; {lang}-{country}; {} Build/{})",
            self.app_version, self.os_version, self.model, self.build_id
        )
    }

    pub fn shop_language(&self, locale: Option<&str>) -> String {
        let (lang, country) = split_locale(self.locale_or_default(locale));
        let (lang, country) = (lang.to_lowercase(), country.to_uppercase());
        match (lang.as_str(), country.as_str()) {
            (_, "TW") => "zh_TW".into(),
            (_, "CN") => "zh_CN".into(),
            ("zh", "HK") => "zh_HK".into(),
            ("pt", "") => lang,
            ("pt", _) | ("es", "ES") => format!("{lang}_{country}"),
            _ => lang,
        }
    }

    pub fn lal(&self, locale: Option<&str>) -> String {
        let (lang, country) = split_locale(self.locale_or_default(locale));
        let (mut lang, country) = (lang.to_lowercase(), country.to_uppercase());
        if lang == "zh" {
            lang = match country.as_str() {
                "CN" => "zh-Hans".into(),
                "TW" => "zh-Hant".into(),
                _ => "zh".into(),
            };
        } else if lang == "in" {
            lang = "id".into();
        }
        if country.is_empty() {
            lang
        } else {
            format!("{lang}_{country}")
        }
    }

    pub fn app_name(&self) -> String {
        self.app_override.clone().unwrap_or_else(|| {
            format!(
                "{DEVICE_TYPE}\t{}\tAndroid OS\t{}",
                self.app_version,
                self.os_version.replace('\t', "")
            )
        })
    }

    pub fn user_agent(&self) -> String {
        self.ua_override
            .clone()
            .unwrap_or_else(|| format!("Line/{}", self.app_version))
    }
}

#[derive(Debug, Clone, Default)]
pub struct AndroidTabletDevice {
    pub config: AndroidConfig,
}

impl AndroidTabletDevice {
    pub const NAME: &'static str = "android";
    pub const THRIFT_SEQID: i32 = 1;
    pub const SEND_SAVED_CERTIFICATE: bool = false;
    pub const AUTO_LOGIN_REQUIRED: bool = true;
    pub const HONOR_RETRY_AFTER: bool = true;
    pub const HONOR_X_LC: bool = true;
    pub const HONOR_NEXT_ACCESS: bool = false;
    pub const HONOR_REFRESH_REQUIRED: bool = true;
    pub const KEYCHAIN_STRICT: bool = true;
    pub const PIN_POLL_TIMEOUT: u64 = 120;

    pub fn new(config: AndroidConfig) -> Self {
        Self { config }
    }

    pub fn label(&self) -> String {
        format!("LINE for Android {} (tablet)", self.config.app_version)
    }

    pub fn host(&self) -> &str {
        &self.config.host
    }

    pub fn app_name(&self) -> String {
        self.config.app_name()
    }

    pub fn user_agent(&self) -> String {
        self.config.user_agent()
    }

    pub fn headers(&self) -> Vec<(&'static str, String)> {
        vec![
            ("accept-encoding", "gzip".into()),
            ("content-type", "application/x-thrift".into()),
            ("user-agent", self.user_agent()),
            ("x-line-application", self.app_name()),
            ("x-lal", self.config.lal(None)),
            ("x-lpv", "1".into()),
        ]
    }

    pub fn system_name(&self) -> &str {
        &self.config.model
    }

    pub fn model_name(&self) -> &str {
        &self.config.model
    }
}
