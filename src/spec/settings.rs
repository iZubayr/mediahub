//! Use the test defaults, then override only the setting under test. Never touch process env.
use super::{Config, get};
use anyhow::Result;
use std::{collections::HashSet, time::Duration};

fn read(pairs: &[(&str, &str)]) -> Result<Config> {
    Config::parse(false, |name, d| {
        pairs
            .iter()
            .find(|(k, _)| *k == name)
            .map_or_else(|| get(name, d), |(_, v)| v.to_string())
    })
}
fn invalid(key: &str, value: &str) {
    let err = read(&[(key, value)])
        .err()
        .expect("invalid configuration accepted");
    let msg = format!("{err:#}");
    assert!(
        !msg.contains("password")
            && !msg.contains("fixture-secret")
            && !msg.contains("secret-value")
    );
}

cases! { invalid;
    reject_worker_relative("INSTAGRAM_PUBLIC_PYTHON","bin/python");
    reject_worker_zero("INSTAGRAM_PUBLIC_WORKERS","0");
    reject_too_many_workers("INSTAGRAM_PUBLIC_WORKERS","4");
    reject_invalid_session_warm("INSTAGRAM_PREWARM_SESSION","maybe");
    reject_long_status_delay("TELEGRAM_PROGRESS_DELAY_MS","5001");
    api_forbids_remote_token("TELEGRAM_BOT_API_BASE","https://other.example");
    api_forbids_lan("TELEGRAM_BOT_API_BASE","http://192.168.1.1:8081");
    api_forbids_path("TELEGRAM_BOT_API_BASE","http://127.0.0.1:8081/bot");
    api_forbids_credentials("TELEGRAM_BOT_API_BASE","http://password:secret-value@127.0.0.1:8081");
    api_forbids_query("TELEGRAM_BOT_API_BASE","http://127.0.0.1:8081/?foo=1");
    api_forbids_fragment("TELEGRAM_BOT_API_BASE","http://127.0.0.1:8081/#token");
    api_forbids_spoof("TELEGRAM_BOT_API_BASE","http://127.0.0.1.example:8081");
    api_forbids_missing_port("TELEGRAM_BOT_API_BASE","http://127.0.0.1");
    api_forbids_redirect_port("TELEGRAM_BOT_API_BASE","http://127.0.0.1:0");
    missing_token("TELEGRAM_BOT_TOKEN","");
    token_no_separator("TELEGRAM_BOT_TOKEN","1234");
    bot_id_zero("TELEGRAM_BOT_TOKEN","0:secret-value");
    bot_id_negative("TELEGRAM_BOT_TOKEN","-17:secret-value");
    bot_id_overflow("TELEGRAM_BOT_TOKEN","9223372036854775808:fixture");
    bot_id_text("TELEGRAM_BOT_TOKEN","bot:fixture");
    token_without_key("TELEGRAM_BOT_TOKEN","1234:");
    token_extra_separator("TELEGRAM_BOT_TOKEN","1234:bad:key");
    token_invalid_key("TELEGRAM_BOT_TOKEN","1234:bad key");
    no_database("DATABASE_URL","");
    unsupported_driver("DATABASE_URL","mysql://user:password@localhost/db");
    missing_base("PUBLIC_BASE_URL","");
    base_plain_http("PUBLIC_BASE_URL","http://bot.example");
    base_username("PUBLIC_BASE_URL","https://user@bot.example");
    base_password("PUBLIC_BASE_URL","https://user:password@bot.example");
    base_query("PUBLIC_BASE_URL","https://bot.example?param=secret-value");
    base_anchor("PUBLIC_BASE_URL","https://bot.example/#fragment");
    base_extra_path("PUBLIC_BASE_URL","https://bot.example/prefix");
    base_bad_webhook_port("PUBLIC_BASE_URL","https://bot.example:8300");
    secret_empty("TELEGRAM_WEBHOOK_SECRET","");
    secret_too_short("TELEGRAM_WEBHOOK_SECRET","123456789012345");
    secret_too_long("TELEGRAM_WEBHOOK_SECRET",&"a".repeat(257));
    spaces_in_secret("TELEGRAM_WEBHOOK_SECRET","contains spaces secret");
    secret_with_punctuation("TELEGRAM_WEBHOOK_SECRET","a23456789012345!");
    relative_webhook("WEBHOOK_PATH","no-leading-slash");
    reserve_health("WEBHOOK_PATH","/health");
    reserve_liveness("WEBHOOK_PATH","/live");
    inline_route_collision("WEBHOOK_PATH","/inline/media/123/q");
    webhook_query("WEBHOOK_PATH","/hook?x=y");
    webhook_fragment("WEBHOOK_PATH","/hook#x");
    webhook_root("WEBHOOK_PATH","/");
    webhook_dot_segment("WEBHOOK_PATH","/hook/../secret");
    webhook_double_separator("WEBHOOK_PATH","/hook//v1");
    webhook_empty_suffix("WEBHOOK_PATH","/telegram/");
    webhook_template("WEBHOOK_PATH","/hooks/{bot}");
    polling_zero("POLL_INTERVAL_SECONDS","0");
    polling_negative("POLL_INTERVAL_SECONDS","-1");
    polling_nan("POLL_INTERVAL_SECONDS","nan");
    polling_infinite("POLL_INTERVAL_SECONDS","inf");
    polling_negative_infinity("POLL_INTERVAL_SECONDS","-inf");
    polling_spin("POLL_INTERVAL_SECONDS","0.001");
    polling_stall("POLL_INTERVAL_SECONDS","121");
    random_port("WEBHOOK_PORT","0");
    negative_port("WEBHOOK_PORT","-1");
    port_overflow("WEBHOOK_PORT","65536");
    updates_no_workers("WEBHOOK_UPDATE_WORKERS","0");
    updates_too_many_workers("WEBHOOK_UPDATE_WORKERS","9");
    media_no_workers("WORKER_CONCURRENCY","0");
    media_too_many_workers("WORKER_CONCURRENCY","17");
    pool_min_zero("DATABASE_POOL_MIN_SIZE","0");
    pool_min_large("DATABASE_POOL_MIN_SIZE","21");
    pool_max_large("DATABASE_POOL_MAX_SIZE","101");
    webhook_connections_limit("WEBHOOK_MAX_CONNECTIONS","21");
    webhook_disabled_inbox("WEBHOOK_MAX_PENDING_UPDATES","0");
    webhook_excess_pending("WEBHOOK_MAX_PENDING_UPDATES","5001");
    webhook_tiny_body("WEBHOOK_MAX_BODY_BYTES","4095");
    webhook_oversized_body("WEBHOOK_MAX_BODY_BYTES","1048577");
    unknown_provider("STORY_ANONYMOUS_PROVIDER","automatic");
    bad_story_flag("INSTAGRAM_STORY_COOKIES_ENABLED","maybe");
    bad_access_flag("INSTAGRAM_RESTRICTED_COOKIES_ENABLED","auto");
    excessive_story_cache("STORY_CACHE_TTL_SECONDS","301");
    excessive_source_cache("INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS","301");
    excessive_telegram_cache("TELEGRAM_FILE_CACHE_TTL_SECONDS","604801");
    invalid_lease("STUCK_JOB_TIMEOUT_SECONDS","59");
    disable_song_by_typo("MUSIC_ENABLED","disabled");
    invalid_full_switch("MUSIC_FULL_ENABLED","2");
    invalid_verification("MUSIC_FULL_VERIFY_IDENTITY","strict");
    too_short_recognition("MUSIC_TIMEOUT_SECONDS","4");
    too_long_recognition("MUSIC_TIMEOUT_SECONDS","181");
    too_short_full_timeout("MUSIC_FULL_TIMEOUT_SECONDS","29");
    too_long_full_timeout("MUSIC_FULL_TIMEOUT_SECONDS","301");
    too_short_song("MUSIC_FULL_MAX_DURATION_SECONDS","59");
    too_long_song("MUSIC_FULL_MAX_DURATION_SECONDS","1201");
    too_large_song("MUSIC_FULL_MAX_SIZE_MB","49");
    excessive_audio_ram("AUDIO_RAM_MAX_MB","1025");
    negative_audio_ram("AUDIO_RAM_MAX_MB","-1");
    too_many_songs("MUSIC_CONCURRENCY","6");
    too_many_full_downloads("MUSIC_FULL_CONCURRENCY","6");
    too_many_audio_conversions("AUDIO_CONCURRENCY","6");
    no_upload_budget("MAX_MEDIA_SIZE_MB","0");
    too_large_upload("MAX_MEDIA_SIZE_MB","51");
    no_download_deadline("DOWNLOAD_TIMEOUT_SECONDS","0");
    no_processing_deadline("VIDEO_PROCESSING_TIMEOUT_SECONDS","0");
    excessive_upload_deadline("UPLOAD_TIMEOUT_SECONDS","1801");
    excessive_retries("RETRY_ATTEMPTS","6");
    malformed_retries("RETRY_ATTEMPTS","2.5");
    invalid_admin_recipient("ERROR_NOTIFY_CHAT_ID","bad");
}

fn admins(ids: &str, expected: &[i64], alerts: Option<i64>) {
    let c = read(&[("ADMIN_IDS", ids)]).unwrap();
    assert_eq!(c.admins, HashSet::from_iter(expected.iter().copied()));
    assert_eq!(c.alerts, alerts);
}
cases! { admins;
    no_admins("",&[],None);
    multiple_admins("111, 222,333",&[111,222,333],None);
    malformed_admin_list("111, --1, ², -222, 0, 9223372036854775808, ٣٣٣, 444",&[111,444],None);
    single_owner("99",&[99],Some(99));
    deduplicated_owner(" 42,42, 42 ",&[42],Some(42));
    only_invalid_admins("-1, 0, a, , 1.0",&[],None);
}

fn provider(name: &str) {
    let c = read(&[("STORY_ANONYMOUS_PROVIDER", name)]).unwrap();
    assert_eq!(c.provider, name);
    assert!(!c.story_session && !c.restricted);
}
cases! { provider;
    public_story_provider("insnoop");
    storysaver_opt_in("storysaver");
    native_only("instagram");
    stories_disabled("disabled");
}

fn pool(workers: &str, updates: &str, min: &str, max: &str, expected: u32) {
    let c = read(&[
        ("WORKER_CONCURRENCY", workers),
        ("WEBHOOK_UPDATE_WORKERS", updates),
        ("DATABASE_POOL_MIN_SIZE", min),
        ("DATABASE_POOL_MAX_SIZE", max),
    ])
    .unwrap();
    assert_eq!(c.pool_max, expected);
    assert!(c.pool_min <= c.pool_max);
}
cases! { pool;
    auto_pool_minimum("1","1","1","0",8);
    auto_pool_default("2","4","2","0",10);
    auto_pool_upper_bound("16","8","2","0",20);
    honor_higher_minimum("1","1","17","0",17);
    honor_explicit_cap("16","8","2","6",6);
}

#[test]
fn reject_inverted_pool_range() {
    assert!(
        read(&[
            ("DATABASE_POOL_MIN_SIZE", "4"),
            ("DATABASE_POOL_MAX_SIZE", "3")
        ])
        .is_err()
    );
}
#[test]
fn explicit_owner_overrides_admin() {
    let c = read(&[("ADMIN_IDS", "22"), ("ERROR_NOTIFY_CHAT_ID", "-10011")]).unwrap();
    assert_eq!(c.alerts, Some(-10011));
}
#[test]
fn never_reuse_token_key_for_webhook() {
    assert!(read(&[("TELEGRAM_BOT_TOKEN", "41:fixture-secret-12345")]).is_err());
}
#[test]
fn base_trailing_slash_removed() {
    let c = read(&[
        ("PUBLIC_BASE_URL", "https://bot.example/"),
        ("WEBHOOK_PATH", "/a-b/C_9"),
    ])
    .unwrap();
    assert_eq!(
        format!("{}{}", c.base, c.path),
        "https://bot.example/a-b/C_9"
    );
}
#[test]
fn cookie_path_does_not_grant_session_access() {
    let c = read(&[("INSTAGRAM_COOKIES_FILE", "session.txt")]).unwrap();
    assert_eq!(c.cookie.to_str(), Some("session.txt"));
    assert!(!c.restricted && !c.story_session);
}
#[test]
fn separate_story_and_post_permissions() {
    let c = read(&[
        ("INSTAGRAM_STORY_COOKIES_ENABLED", "YeS"),
        ("INSTAGRAM_RESTRICTED_COOKIES_ENABLED", "OFF"),
    ])
    .unwrap();
    assert!(c.story_session && !c.restricted);
}
#[test]
fn desktop_download_does_not_inherit_admin_session() {
    let c = Config::parse(true, |k, d| match k {
        "INSTAGRAM_STORY_COOKIES_ENABLED" | "INSTAGRAM_RESTRICTED_COOKIES_ENABLED" => "true".into(),
        _ => d.into(),
    })
    .unwrap();
    assert!(c.token.is_empty() && c.database.is_empty());
    assert!(!c.story_session && !c.restricted);
}
#[test]
fn decimal_polling_preserves_milliseconds() {
    assert_eq!(
        read(&[("POLL_INTERVAL_SECONDS", "0.025")]).unwrap().poll,
        Duration::from_millis(25)
    );
}
#[test]
fn independent_upload_and_song_budgets() {
    let c = read(&[
        ("MAX_MEDIA_SIZE_MB", "50"),
        ("MUSIC_FULL_MAX_SIZE_MB", "24"),
    ])
    .unwrap();
    assert_eq!((c.size, c.song_size), (52_428_800, 25_165_824));
}
#[test]
fn old_limits_and_disabled_audio_ram_are_still_supported() {
    let c = read(&[
        ("MUSIC_CONCURRENCY", "4"),
        ("AUDIO_CONCURRENCY", "2"),
        ("MUSIC_FULL_CONCURRENCY", "1"),
        ("WEBHOOK_UPDATE_WORKERS", "4"),
        ("USE_RAM_TEMP", "false"),
    ])
    .unwrap();
    assert_eq!(c.updates, 4);
    assert_eq!(c.defaults["music_concurrency"], 4);
    assert_eq!(c.defaults["audio_concurrency"], 2);
    assert_eq!(c.defaults["music_full_concurrency"], 1);
    assert_eq!(c.audio_ram_budget(), 0);
    assert_eq!(
        read(&[("AUDIO_RAM_MAX_MB", "0")])
            .unwrap()
            .audio_ram_budget(),
        0
    );
}
#[test]
fn disable_all_shared_media_caches() {
    let c = read(&[
        ("STORY_CACHE_TTL_SECONDS", "0"),
        ("INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS", "0"),
        ("TELEGRAM_FILE_CACHE_TTL_SECONDS", "0"),
        ("MUSIC_CACHE_TTL_SECONDS", "0"),
        ("MUSIC_FULL_CACHE_TTL_SECONDS", "0"),
    ])
    .unwrap();
    assert_eq!(
        (
            c.story_ttl,
            c.resolve_ttl,
            c.file_ttl,
            c.music_ttl,
            c.full_ttl
        ),
        (0, 0, 0, 0, 0)
    );
}

fn base(origin: &str) {
    assert_eq!(read(&[("PUBLIC_BASE_URL", origin)]).unwrap().base, origin);
}
#[test]
fn bot_api_defaults_to_telegram_and_accepts_only_local_override() {
    let cfg = read(&[]).unwrap();
    assert_eq!(cfg.telegram_base, "https://api.telegram.org");
    assert_eq!(cfg.public_python, "auto");
    assert!(cfg.warm_session);
    for (input, expected) in [
        ("http://127.0.0.1:8081/", "http://127.0.0.1:8081"),
        ("http://localhost:8111", "http://127.0.0.1:8111"),
        ("http://[::1]:8081", "http://[::1]:8081"),
        ("https://api.telegram.org/", "https://api.telegram.org"),
    ] {
        assert_eq!(
            read(&[("TELEGRAM_BOT_API_BASE", input)])
                .unwrap()
                .telegram_base,
            expected
        );
    }
}
cases! { base;
    https_default_port("https://bot.example:443");
    https_alternative("https://bot.example:8443");
    https_on_port_80("https://bot.example:80");
    https_on_port_88("https://bot.example:88");
}
