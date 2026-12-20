//! Launch the actual binary from empty directories with synthetic credentials.
//! No live commands are executed: deployment cases use the offline check only.
use std::process::Command;
const TOKEN: &str = "321:fixture-secret-do-not-log";
const DEPLOY: &str = "deployment-placeholder";
const SECRET: &str = "test-only-1234567890";

fn cli(args: &[&str], vars: &[(&str, &str)], expected: Option<&str>) {
    let dir = tempfile::tempdir().unwrap();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_mediahub"));
    cmd.current_dir(dir.path()).env_clear();
    for key in ["SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATH"] {
        if let Some(value) = std::env::var_os(key) {
            cmd.env(key, value);
        }
    }
    cmd.envs(vars.iter().copied());
    let result = cmd.args(args).output().unwrap();
    let out = format!(
        "{}{}",
        String::from_utf8_lossy(&result.stdout),
        String::from_utf8_lossy(&result.stderr)
    );
    for private in [TOKEN, DEPLOY, SECRET, "sensitive-query", "private-pass"] {
        assert!(!out.contains(private), "private entry printed");
    }
    if let Some(reason) = expected {
        assert_eq!(result.status.code(), Some(1), "{out}");
        assert!(out.contains(reason), "{out}");
    } else {
        assert!(result.status.success(), "{out}");
    }
    assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 0);
}

macro_rules! cases {
    ($check:ident; $($name:ident($($args:expr),*);)+) => {
        $(#[test] fn $name(){ $check($($args),*); })+
    };
}

fn deploy(account: &str, token: &str, site: &str, service: &str, error: Option<&str>) {
    cli(
        &["check-deploy"],
        &[
            ("ALWAYSDATA_ACCOUNT", account),
            ("ALWAYSDATA_API_TOKEN", token),
            ("ALWAYSDATA_SITE_ID", site),
            ("ALWAYSDATA_SERVICE_ID", service),
        ],
        error,
    );
}
cases! {deploy;
    site_alone("user",DEPLOY,"123","",None);
    service_alone("user",DEPLOY,"","45",None);
    site_over_service("user",DEPLOY,"123","invalid",None);
    invalid_site_no_fallback("user",DEPLOY,"invalid","123",Some("invalid AlwaysData target"));
    missing_account("",DEPLOY,"123","",Some("credentials"));
    path_in_account("some/path",DEPLOY,"123","",Some("credentials"));
    empty_token("user","","123","",Some("credentials"));
    spaces_token("user","  ","","123",Some("credentials"));
    missing_target("user",DEPLOY,"","",Some("invalid AlwaysData target"));
    zero_site("user",DEPLOY,"0","",Some("invalid target"));
    zero_service("user",DEPLOY,"","0",Some("invalid target"));
    signed_service("user",DEPLOY,"","-1",Some("invalid AlwaysData target"));
    site_not_integer("user",DEPLOY,"1.23","",Some("invalid AlwaysData target"));
    service_id_overflow("user",DEPLOY,"","18446744073709551616",Some("invalid AlwaysData target"));
}

fn offline(args: &[&str], reason: &str) {
    cli(args, &[], Some(reason));
}
cases! {offline;
    probe_requires_url(&["probe"],"provide Instagram URL");
    bench_requires_url(&["probe-bench"],"provide Instagram URL");
    invalid_probe_without_token(&["probe","not-a-url"],"Instagram");
    invalid_benchmark_without_token(&["probe-bench","https://example.com/a"],"Instagram");
    download_stops_before_creation(&["download","https://example.org/private?sensitive-query","file"],"Instagram");
    check_requires_token(&["check"],"TELEGRAM_BOT_TOKEN");
    verify_checks_configuration_first(&["verify"],"TELEGRAM_BOT_TOKEN");
    server_requires_configuration(&["serve"],"TELEGRAM_BOT_TOKEN");
}
fn preflight(mode: &str, key: &str, value: &str, reason: &str) {
    cli(
        &[mode],
        &[
            ("TELEGRAM_BOT_TOKEN", TOKEN),
            ("TELEGRAM_WEBHOOK_SECRET", SECRET),
            ("PUBLIC_BASE_URL", "https://bot.example"),
            ("DATABASE_URL", "postgres://localhost/unused"),
            (key, value),
        ],
        Some(reason),
    );
}
cases! {preflight;
    standalone_is_retired("standalone","ADMIN_IDS","6","expected serve");
    polling_is_retired("polling","ADMIN_IDS","6","expected serve");
    separate_worker_is_retired("worker","ADMIN_IDS","6","expected serve");
    command_typo_cannot_start_service("serv","ADMIN_IDS","6","expected serve");
    reject_insecure_public_webhook("check","PUBLIC_BASE_URL","https://me:private-pass@bot.example","PUBLIC_BASE_URL");
    refuse_missing_database("check","DATABASE_URL","","DATABASE_URL");
    refuse_invalid_secret("check","TELEGRAM_WEBHOOK_SECRET","too-short","TELEGRAM_WEBHOOK_SECRET");
    fail_before_network_if_downloader_missing("check","YT_DLP_BINARY","./no-such-file","yt-dlp executable");
}
