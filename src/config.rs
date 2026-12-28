use anyhow::{Context, Result, ensure};
use std::{
    collections::{HashMap, HashSet},
    env,
    path::PathBuf,
    time::Duration,
};
use url::Url;

#[cfg(test)]
#[path = "spec/settings.rs"]
mod settings;

pub struct Config {
    pub token: String,
    pub telegram_base: String,
    pub bot: i64,
    pub secret: String,
    pub database: String,
    pub base: String,
    pub path: String,
    pub host: String,
    pub port: u16,
    pub connections: u32,
    pub updates: usize,
    pub workers: usize,
    pub pending: i64,
    pub body: usize,
    pub pool_max: u32,
    pub pool_min: u32,
    pub slow_ms: u64,
    pub wait_ms: u64,
    pub log_sql: bool,
    pub admins: HashSet<i64>,
    pub alerts: Option<i64>,
    pub defaults: HashMap<String, i32>,
    pub cookie: PathBuf,
    pub story_session: bool,
    pub restricted: bool,
    pub provider: String,
    pub recovery: bool,
    pub story_ttl: u64,
    pub stream_first: bool,
    pub resolve_ttl: u64,
    pub file_ttl: u64,
    pub progress_delay: Duration,
    pub poll: Duration,
    pub stuck: i64,
    pub music: bool,
    pub full: bool,
    pub music_library: String,
    pub verify: bool,
    pub music_ttl: u64,
    pub full_ttl: u64,
    pub music_timeout: u64,
    pub full_timeout: u64,
    pub duration: u64,
    pub song_size: u64,
    pub temp: PathBuf,
    pub ram_temp: bool,
    pub audio_ram_bytes: u64,
    pub ffmpeg: String,
    pub probe: String,
    pub ytdlp: String,
    pub public_python: String,
    pub public_workers: usize,
    pub warm_session: bool,
    pub size: u64,
    pub download: u64,
    pub upload: u64,
    pub process: u64,
    pub retries: u32,
}
pub const CLOUD_BOT_API: &str = "https://api.telegram.org";

fn bot_api_base(raw: &str) -> Result<String> {
    const ERROR: &str =
        "TELEGRAM_BOT_API_BASE must be Telegram or a loopback HTTP origin with a port";
    let raw = raw.strip_suffix('/').unwrap_or(raw);
    if raw == CLOUD_BOT_API {
        return Ok(raw.to_string());
    }
    // A bot token is part of every request URL. Only a local, literal
    // destination is allowed for self-hosting, without DNS or redirects.
    let (host, port) = raw.rsplit_once(':').context(ERROR)?;
    let host = match host {
        "http://127.0.0.1" | "http://localhost" => "http://127.0.0.1",
        "http://[::1]" => "http://[::1]",
        _ => anyhow::bail!(ERROR),
    };
    ensure!(
        !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()),
        ERROR
    );
    let port = port.parse::<u16>().context(ERROR)?;
    ensure!(port != 0, ERROR);
    Ok(format!("{host}:{port}"))
}

fn get(key: &str, default: &str) -> String {
    #[cfg(test)]
    return match key {
        "TELEGRAM_BOT_TOKEN" => "7878:fixture",
        "TELEGRAM_WEBHOOK_SECRET" => "fixture-secret-12345",
        "DATABASE_URL" => "postgres://localhost/unused",
        "ADMIN_IDS" => "43",
        "PUBLIC_BASE_URL" => "https://mediahub.example",
        _ => default,
    }
    .to_owned();
    #[cfg(not(test))]
    env::var(key)
        .unwrap_or_else(|_| default.to_owned())
        .trim()
        .to_string()
}
pub fn identifier(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

impl Config {
    pub fn audio_ram_budget(&self) -> u64 {
        if cfg!(target_os = "linux") && self.ram_temp {
            self.audio_ram_bytes
        } else {
            0
        }
    }

    pub fn read() -> Result<Self> {
        Self::load(false)
    }
    pub fn for_media() -> Result<Self> {
        Self::load(true)
    }
    fn load(media_only: bool) -> Result<Self> {
        #[cfg(not(test))]
        if std::path::Path::new(".env").exists() {
            dotenvy::from_path(".env").map_err(|_| anyhow::anyhow!("invalid .env"))?;
        }
        Self::parse(media_only, get)
    }
    fn parse(media_only: bool, get: impl Fn(&str, &str) -> String) -> Result<Self> {
        let number = |key: &str, d: u64, min: u64, max: u64| -> Result<u64> {
            let n = get(key, &d.to_string())
                .parse()
                .with_context(|| key.to_owned())?;
            ensure!((min..=max).contains(&n), "{key} must be in {min}..={max}");
            Ok(n)
        };
        let flag = |k: &str, d: bool| -> Result<bool> {
            match get(k, if d { "true" } else { "false" })
                .to_lowercase()
                .as_str()
            {
                "true" | "yes" | "1" | "on" => Ok(true),
                "false" | "no" | "0" | "off" => Ok(false),
                _ => anyhow::bail!("invalid {k}"),
            }
        };
        let public_python = get("INSTAGRAM_PUBLIC_PYTHON", "auto");
        ensure!(
            matches!(public_python.as_str(), "" | "auto" | "off")
                || std::path::Path::new(&public_python).is_absolute(),
            "INSTAGRAM_PUBLIC_PYTHON must be auto, off or an absolute path"
        );
        let token = get("TELEGRAM_BOT_TOKEN", "");
        let database = get("DATABASE_URL", "");
        let secret = get("TELEGRAM_WEBHOOK_SECRET", "");
        let base = get("PUBLIC_BASE_URL", "").trim_end_matches('/').to_string();
        let bot = if media_only {
            0
        } else {
            let (id, key) = token.split_once(':').context("TELEGRAM_BOT_TOKEN")?;
            let bot = id.parse::<i64>().context("bot id")?;
            ensure!(bot > 0 && identifier(key), "invalid bot token");
            ensure!(
                database.starts_with("postgresql://") || database.starts_with("postgres://"),
                "DATABASE_URL"
            );
            ensure!(
                identifier(&secret) && (16..=256).contains(&secret.len()) && secret != key,
                "TELEGRAM_WEBHOOK_SECRET"
            );
            let u = Url::parse(&base).context("PUBLIC_BASE_URL")?;
            ensure!(
                u.scheme() == "https"
                    && u.username().is_empty()
                    && u.password().is_none()
                    && u.path() == "/"
                    && matches!(u.port(), None | Some(80 | 88 | 443 | 8443))
                    && u.query().is_none()
                    && u.fragment().is_none(),
                "PUBLIC_BASE_URL"
            );
            bot
        };
        let path = get("WEBHOOK_PATH", "/telegram/webhook");
        ensure!(
            path.starts_with('/')
                && path[1..].split('/').all(identifier)
                && !matches!(path.as_str(), "/live" | "/health")
                && !path.starts_with("/inline/"),
            "WEBHOOK_PATH"
        );
        let admins: HashSet<i64> = get("ADMIN_IDS", "")
            .split(',')
            .filter_map(|s| s.trim().parse().ok())
            .filter(|x| *x > 0)
            .collect();
        let alerts = match get("ERROR_NOTIFY_CHAT_ID", "").as_str() {
            "" if admins.len() == 1 => admins.iter().next().copied(),
            "" => None,
            v => Some(v.parse()?),
        };
        let updates = number("WEBHOOK_UPDATE_WORKERS", 8, 1, 8)? as usize;
        let workers = number("WORKER_CONCURRENCY", 2, 1, 16)? as usize;
        let pool_min = number("DATABASE_POOL_MIN_SIZE", 2, 1, 20)? as u32;
        let pool_max = match number("DATABASE_POOL_MAX_SIZE", 0, 0, 100)? {
            0 => ((workers + updates + 4) as u32).clamp(8, 20).max(pool_min),
            n => n as u32,
        };
        ensure!(pool_min <= pool_max, "DATABASE_POOL_MIN_SIZE exceeds max");
        let provider = get("STORY_ANONYMOUS_PROVIDER", "insnoop");
        ensure!(
            matches!(
                provider.as_str(),
                "disabled" | "instagram" | "storysaver" | "insnoop"
            ),
            "STORY_ANONYMOUS_PROVIDER"
        );
        let defaults = [
            ("requests_per_minute", 10),
            ("daily_download_limit", 100),
            ("max_queue_size", 500),
            ("music_requests_per_minute", 3),
            ("music_downloads_per_minute", 3),
            ("music_queue_size", 10),
            ("music_concurrency", 5),
            ("music_full_concurrency", 5),
            ("audio_concurrency", 5),
        ]
        .into_iter()
        .map(|(k, v)| {
            let def = crate::ui::limit(k).unwrap();
            Ok((
                k.to_string(),
                number(
                    &k.to_uppercase(),
                    v,
                    def.min_value as u64,
                    def.max_value as u64,
                )? as i32,
            ))
        })
        .collect::<Result<_>>()?;
        let poll = get("POLL_INTERVAL_SECONDS", "1.5").parse::<f64>()?;
        ensure!((0.01..=120.).contains(&poll), "POLL_INTERVAL_SECONDS");
        let ffmpeg = match get("FFMPEG_BINARY", "ffmpeg").as_str() {
            "" | "bundled" => "ffmpeg".into(),
            v => v.into(),
        };
        let temp = get("TEMP_DIR", "");
        let temp = if temp.is_empty() || (cfg!(windows) && temp == "/tmp/mediahub") {
            env::temp_dir().join("mediahub")
        } else {
            temp.into()
        };
        Ok(Self {
            token,
            telegram_base: bot_api_base(&get("TELEGRAM_BOT_API_BASE", CLOUD_BOT_API))?,
            bot,
            database,
            secret,
            base,
            path,
            admins,
            alerts,
            defaults,
            updates,
            workers,
            pool_min,
            pool_max,
            provider,
            temp,
            ram_temp: flag("USE_RAM_TEMP", true)?,
            audio_ram_bytes: number("AUDIO_RAM_MAX_MB", 192, 0, 1024)? << 20,
            ffmpeg,
            host: get("WEBHOOK_HOST", "0.0.0.0"),
            port: number("WEBHOOK_PORT", 8080, 1, 65535)? as u16,
            connections: number("WEBHOOK_MAX_CONNECTIONS", 2, 1, 20)? as u32,
            pending: number("WEBHOOK_MAX_PENDING_UPDATES", 500, 1, 5000)? as i64,
            body: number("WEBHOOK_MAX_BODY_BYTES", 262144, 4096, 1048576)? as usize,
            slow_ms: number("DATABASE_SLOW_QUERY_MS", 250, 0, 60000)?,
            wait_ms: number("DATABASE_POOL_WAIT_LOG_MS", 25, 0, 60000)?,
            log_sql: flag("DATABASE_QUERY_LOG_ALL", false)?,
            cookie: get("INSTAGRAM_COOKIES_FILE", "").into(),
            story_session: !media_only && flag("INSTAGRAM_STORY_COOKIES_ENABLED", false)?,
            restricted: !media_only && flag("INSTAGRAM_RESTRICTED_COOKIES_ENABLED", false)?,
            recovery: get("INSTAGRAM_AUDIO_RECOVERY_PROVIDER", "disabled") == "instagramfix",
            story_ttl: number("STORY_CACHE_TTL_SECONDS", 30, 0, 300)?,
            stream_first: !media_only && flag("INSTAGRAM_STREAM_FIRST", true)?,
            resolve_ttl: number("INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS", 30, 0, 300)?,
            file_ttl: number("TELEGRAM_FILE_CACHE_TTL_SECONDS", 86400, 0, 604800)?,
            progress_delay: Duration::from_millis(number(
                "TELEGRAM_PROGRESS_DELAY_MS",
                900,
                0,
                5000,
            )?),
            poll: Duration::from_secs_f64(poll),
            stuck: number("STUCK_JOB_TIMEOUT_SECONDS", 120, 60, 86400)? as i64,
            music: flag("MUSIC_ENABLED", true)?,
            full: flag("MUSIC_FULL_ENABLED", true)?,
            music_library: get("MUSIC_LIBRARY_DIR", ""),
            verify: flag("MUSIC_FULL_VERIFY_IDENTITY", false)?,
            music_ttl: number("MUSIC_CACHE_TTL_SECONDS", 86400, 0, 604800)?,
            full_ttl: number("MUSIC_FULL_CACHE_TTL_SECONDS", 86400, 0, 604800)?,
            music_timeout: number("MUSIC_TIMEOUT_SECONDS", 60, 5, 180)?,
            full_timeout: number("MUSIC_FULL_TIMEOUT_SECONDS", 180, 30, 300)?,
            duration: number("MUSIC_FULL_MAX_DURATION_SECONDS", 600, 60, 1200)?,
            song_size: number("MUSIC_FULL_MAX_SIZE_MB", 24, 1, 48)? << 20,
            probe: match get("FFPROBE_BINARY", "ffprobe") {
                v if cfg!(windows) && v.starts_with('/') => "ffprobe".into(),
                v => v,
            },
            public_python,
            public_workers: number("INSTAGRAM_PUBLIC_WORKERS", 1, 1, 3)? as usize,
            warm_session: flag("INSTAGRAM_PREWARM_SESSION", true)?,
            ytdlp: get(
                "YT_DLP_BINARY",
                if cfg!(windows) && std::path::Path::new("bin/windows/yt-dlp.exe").is_file() {
                    "bin/windows/yt-dlp.exe"
                } else if cfg!(windows) && std::path::Path::new("bin/yt-dlp.exe").is_file() {
                    "bin/yt-dlp.exe"
                } else if !cfg!(windows) && std::path::Path::new("bin/yt-dlp").is_file() {
                    "./bin/yt-dlp"
                } else {
                    let candidates = if cfg!(windows) {
                        [
                            ".runtime/instagram-worker/Scripts/yt-dlp.exe",
                            ".venv/Scripts/yt-dlp.exe",
                        ]
                    } else {
                        [".runtime/instagram-worker/bin/yt-dlp", ".venv/bin/yt-dlp"]
                    };
                    candidates
                        .into_iter()
                        .find(|path| std::path::Path::new(path).is_file())
                        .unwrap_or("yt-dlp")
                },
            ),
            size: number("MAX_MEDIA_SIZE_MB", 50, 1, 50)? << 20,
            download: number("DOWNLOAD_TIMEOUT_SECONDS", 120, 1, 1800)?,
            upload: number("UPLOAD_TIMEOUT_SECONDS", 180, 1, 1800)?,
            process: number("VIDEO_PROCESSING_TIMEOUT_SECONDS", 180, 1, 1800)?,
            retries: number("RETRY_ATTEMPTS", 2, 0, 5)? as u32,
        })
    }
    pub fn private_admin(&self, user: i64, chat: i64) -> bool {
        user == chat && self.admins.contains(&user)
    }
}
