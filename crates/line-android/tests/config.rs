use line_android::call::session::user_agent;
use line_android::config::{self, AndroidConfig, AndroidTabletDevice};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/android_config.json")).unwrap()
}

#[test]
fn device_matches_python() {
    let fx = fixture();
    let d = &fx["defaults"];
    let dev = AndroidTabletDevice::default();
    let s = |k: &str| d[k].as_str().unwrap().to_string();

    assert_eq!(AndroidTabletDevice::NAME, s("name"));
    assert_eq!(config::DEVICE_TYPE, s("device_type"));
    assert_eq!(dev.host(), s("host"));
    assert_eq!(dev.config.app_version, s("app_version"));
    assert_eq!(dev.config.os_version, s("os_version"));
    assert_eq!(dev.config.model, s("model"));
    assert_eq!(dev.config.build_id, s("build_id"));
    for (key, value) in [
        ("talk_path", config::TALK_PATH),
        ("relation_path", config::RELATION_PATH),
        ("channel_path", config::CHANNEL_PATH),
        ("square_path", config::SQUARE_PATH),
        ("shop_path", config::SHOP_PATH),
        ("user_setting_path", config::USER_SETTING_PATH),
        ("auth_path", config::AUTH_PATH),
        ("token_refresh_path", config::TOKEN_REFRESH_PATH),
        ("sqr_path", config::SQR_PATH),
        ("sqr_lp_path", config::SQR_LP_PATH),
    ] {
        assert_eq!(value, s(key), "{key}");
    }
    assert_eq!(
        i64::from(AndroidTabletDevice::THRIFT_SEQID),
        d["thrift_seqid"]
    );
    assert_eq!(
        AndroidTabletDevice::SEND_SAVED_CERTIFICATE,
        d["send_saved_certificate"]
    );
    assert_eq!(
        AndroidTabletDevice::AUTO_LOGIN_REQUIRED,
        d["auto_login_required"]
    );
    assert_eq!(
        AndroidTabletDevice::HONOR_RETRY_AFTER,
        d["honor_retry_after"]
    );
    assert_eq!(AndroidTabletDevice::HONOR_X_LC, d["honor_x_lc"]);
    assert_eq!(
        AndroidTabletDevice::HONOR_NEXT_ACCESS,
        d["honor_next_access"]
    );
    assert_eq!(
        AndroidTabletDevice::HONOR_REFRESH_REQUIRED,
        d["honor_refresh_required"]
    );
    assert_eq!(AndroidTabletDevice::KEYCHAIN_STRICT, d["keychain_strict"]);
    assert_eq!(AndroidTabletDevice::PIN_POLL_TIMEOUT, d["pin_poll_timeout"]);
    assert_eq!(dev.app_name(), s("app_name"));
    assert_eq!(dev.user_agent(), s("user_agent"));
    assert_eq!(dev.label(), s("label"));

    let expected: Vec<(String, String)> = d["headers"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_string()))
        .collect();
    let actual: Vec<(String, String)> = dev
        .headers()
        .into_iter()
        .map(|(k, v)| (k.to_string(), v))
        .collect();
    assert_eq!(actual, expected);
}

#[test]
fn locale_helpers_match_python() {
    let cfg = AndroidConfig::default();
    for case in fixture()["locale_cases"].as_array().unwrap() {
        let locale = case["locale"].as_str();
        assert_eq!(cfg.lal(locale), case["lal"], "{locale:?}");
        assert_eq!(
            cfg.locale_country(locale),
            case["locale_country"],
            "{locale:?}"
        );
        assert_eq!(
            cfg.shop_language(locale),
            case["shop_language"],
            "{locale:?}"
        );
        assert_eq!(
            cfg.note_user_agent(locale),
            case["note_user_agent"],
            "{locale:?}"
        );
    }
}

#[test]
fn calls_report_the_configured_device() {
    let config = AndroidConfig {
        model: "SM-X810".into(),
        ..AndroidConfig::default()
    };
    let ua = user_agent(&config);
    assert_eq!(ua.device_name, "SM-X810");
    assert_eq!(ua.os_version, "34");
    assert_eq!(ua.manufacturer.as_deref(), Some("samsung"));
    assert_eq!(ua.app_release_info, Some(config.app_name()));
}

#[test]
fn model_follows_the_android_id() {
    for (i, model) in config::MODELS.into_iter().enumerate() {
        assert_eq!(config::model_for(&format!("a1b2c3d4e5f6070{i}")), model);
    }
}
