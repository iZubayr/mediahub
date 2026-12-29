#[cfg(test)]
#[macro_use]
mod spec;

mod audio;
mod config;
mod db;
mod deploy;
mod extract;
mod fingerprint;
mod inline;
mod media;
mod mp4;
mod public_worker;
#[cfg(test)]
mod regressions;
mod scratch;
mod state;
mod telegram;
mod ui;
mod web;
use anyhow::{Context, Result, ensure};
use config::Config;
use serde_json::json;
use state::App;
use tokio::{process::Command, task::JoinSet};

const REVISION: &str = match option_env!("MEDIAHUB_REVISION") {
    Some(s) => s,
    None => "local",
};

const MIN_YT_DLP: [u32; 3] = [2026, 12, 12];

// The external CLI accepts newer releases. The embedded Instagram adapter
// calls private Python APIs and requires the exact tested version instead.
fn yt_dlp_release(version: &str) -> Option<[u32; 3]> {
    let mut parts = version.trim().split('.');
    Some([
        parts.next()?.parse().ok()?,
        parts.next()?.parse().ok()?,
        parts.next()?.parse().ok()?,
    ])
}

async fn public_pool(c: &Config, serve: bool) -> Result<public_worker::Pool> {
    if c.public_python == "off" {
        return Ok(public_worker::Pool::default());
    }
    let auto = matches!(c.public_python.as_str(), "" | "auto");
    let python = if auto {
        let candidates = if cfg!(windows) {
            [
                ".runtime/instagram-worker/Scripts/python.exe",
                ".venv/Scripts/python.exe",
            ]
        } else {
            [".runtime/instagram-worker/bin/python", ".venv/bin/python"]
        };
        candidates
            .into_iter()
            .find(|p| std::path::Path::new(p).is_file())
            .unwrap_or(if cfg!(windows) {
                "python.exe"
            } else {
                "python3"
            })
    } else {
        c.public_python.as_str()
    };
    let count = if serve {
        c.public_workers.min(c.workers)
    } else {
        1
    };
    match public_worker::Pool::checked(
        python,
        &extract::public_command(&c.ytdlp),
        count,
        serve && c.warm_session,
    )
    .await
    {
        Ok(pool) => Ok(pool),
        Err(_) if auto => {
            tracing::warn!(
                "resident extractor unavailable, using CLI. Install the pinned worker dependencies or set INSTAGRAM_PUBLIC_PYTHON"
            );
            Ok(public_worker::Pool::default())
        }
        Err(e) => Err(e).context("anonymous yt-dlp worker failed to start"),
    }
}
async fn check(c: &Config, serve: bool) -> Result<public_worker::Pool> {
    for (bin, flag, name) in [
        (&c.ytdlp, "--version", "yt-dlp"),
        (&c.ffmpeg, "-version", "ffmpeg"),
        (&c.probe, "-version", "ffprobe"),
    ] {
        let out = extract::execute(Command::new(bin).arg(flag), 30, 65536)
            .await
            .with_context(|| format!("{name} executable"))?;
        let version = String::from_utf8_lossy(&out);
        let v = version.lines().next().unwrap_or_default();
        if name == "yt-dlp" {
            let [year, month, day] = MIN_YT_DLP;
            ensure!(
                yt_dlp_release(v).is_some_and(|release| release >= MIN_YT_DLP),
                "yt-dlp {year}.{month:02}.{day:02} or newer required"
            );
        }
        println!("{v}");
    }
    let worker = public_pool(c, serve).await?;
    if c.restricted || c.story_session {
        ensure!(
            !c.admins.is_empty(),
            "ADMIN_IDS required for session access"
        );
        let raw = tokio::fs::read_to_string(&c.cookie)
            .await
            .context("INSTAGRAM_COOKIES_FILE")?;
        extract::cookies(&raw, media::now())?;
    }
    tokio::fs::create_dir_all(&c.temp).await?;
    tempfile::tempdir_in(&c.temp)?;
    Ok(worker)
}
async fn main_task() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let mode = args.get(1).map(String::as_str).unwrap_or("serve");
    if mode == "revision" {
        println!("{REVISION}");
        return Ok(());
    }
    if matches!(mode, "check-deploy" | "restart") {
        return deploy::restart(mode == "check-deploy").await;
    }
    let media_only = matches!(mode, "probe" | "probe-bench" | "probe-cold" | "download");
    let mut c = if media_only {
        Config::for_media()?
    } else {
        Config::read()?
    };
    if mode == "check" {
        return check(&c, false).await.map(drop);
    }
    let http = state::client()?;
    if media_only {
        let mut input = String::new();
        let interactive = mode == "download" && args.get(2).is_none();
        let link = if interactive {
            println!("Instagram havolasini kiriting va Enter tugmasini bosing.");
            std::io::stdin().read_line(&mut input)?;
            input.trim()
        } else {
            args.get(2).context("provide Instagram URL")?.as_str()
        };
        let src = media::Source::parse(link)?;
        let pool =
            sqlx::postgres::PgPoolOptions::new().connect_lazy("postgres://localhost/unused")?;
        if mode == "probe-cold" {
            // Keep the same HTTP client and extraction process, never item metadata.
            c.resolve_ttl = 0;
            let sources = args[2..]
                .iter()
                .map(|url| media::Source::parse(url))
                .collect::<media::Fetch<Vec<_>>>()?;
            ensure!(
                sources
                    .iter()
                    .all(|s| matches!(s.kind.as_str(), "p" | "reel" | "tv")),
                "expected public post URLs"
            );
            let worker = public_pool(&c, false).await?;
            let app = App::with_worker(
                c,
                pool,
                http.clone(),
                http,
                String::new(),
                String::new(),
                worker,
            );
            for (index, source) in sources.iter().enumerate() {
                let start = std::time::Instant::now();
                let result = app.resolve(source, false).await?;
                ensure!(
                    !result.metadata_hit && !result.session,
                    "expected anonymous miss"
                );
                println!(
                    "{}",
                    json!({"sample": index + 1, "resolve_ms": start.elapsed().as_millis(),
                    "items": result.items.iter().map(|it| json!({"kind":it.kind(), "audio":it.audible,
                    "dimensions":it.dimensions, "mp4_bytes":it.mp4_bytes})).collect::<Vec<_>>() })
                );
            }
            return Ok(());
        }
        let worker = if src.story() {
            public_worker::Pool::default()
        } else {
            public_pool(&c, false).await?
        };
        let app = App::with_worker(
            c,
            pool,
            http.clone(),
            http,
            String::new(),
            String::new(),
            worker,
        );
        let src = app.canonical_source(&src).await?;
        if mode == "download" {
            let dir = if interactive {
                println!("Video tekshirilyapti. Tayyor fayl Videolar papkasiga saqlanadi.");
                "Videolar"
            } else {
                args.get(3).map_or(".", String::as_str)
            };
            return app.download_videos(&src, std::path::Path::new(dir)).await;
        }
        return probe(&app, &src, mode == "probe-bench").await;
    }
    let telegram = format!("{}/bot{}", c.telegram_base, c.token);
    let bot_http = state::bot_client(&c)?;
    if mode == "verify" {
        let r = http
            .get(format!("{}/health", c.base))
            .send()
            .await?
            .json::<serde_json::Value>()
            .await?;
        ensure!(
            r["database"] == "ok" && r["revision"] == REVISION && r["runtime"] == "rust",
            "health check failed"
        );
        let info = telegram::call(&bot_http, &telegram, "getWebhookInfo", json!({})).await?;
        ensure!(
            info["url"] == format!("{}{}", c.base, c.path),
            "webhook mismatch"
        );
        return Ok(());
    }
    ensure!(
        mode == "serve",
        "expected serve, check, download, probe, probe-bench, probe-cold or verify"
    );
    let checked_worker = check(&c, true).await?;
    let user = telegram::call(&bot_http, &telegram, "getMe", json!({})).await?;
    ensure!(user["id"] == c.bot, "bot id mismatch");
    let name = user["username"]
        .as_str()
        .context("bot username")?
        .to_owned();
    let listener = tokio::net::TcpListener::bind((c.host.as_str(), c.port)).await?;
    let pool = db::connect(&c).await?;
    let app = App::with_worker(c, pool, http, bot_http, telegram, name, checked_worker);
    web::configure(&app).await?;
    let mut workers = JoinSet::new();
    for _ in 0..app.cfg.updates {
        workers.spawn(app.clone().worker(false));
    }
    for _ in 0..app.cfg.workers {
        workers.spawn(app.clone().worker(true));
    }
    workers.spawn(app.clone().maintain());
    tracing::info!(revision = REVISION, "MediaHub ready");
    tokio::select! {
        r=axum::serve(listener,web::router(app)).into_future()=>r?,
        _=workers.join_next()=>anyhow::bail!("worker stopped"),
        _=tokio::signal::ctrl_c()=>{}
    }
    Ok(())
}

async fn probe(app: &App, src: &media::Source, bench: bool) -> Result<()> {
    let repeats = if bench { 3 } else { 1 };
    for run in 0..repeats {
        let started = std::time::Instant::now();
        let resolved = app.resolve(src, false).await?;
        let resolve_ms = started.elapsed().as_millis();
        let count = resolved.items.len();
        for (index, item) in resolved.items.into_iter().enumerate() {
            let now = std::time::Instant::now();
            let mut response = app.media_response(&item, Some("bytes=0-255")).await?;
            let status = response.status().as_u16();
            let bytes = response
                .chunk()
                .await?
                .map_or(0, |chunk| chunk.len().min(256));
            if bench {
                println!(
                    "{}",
                    json!({
                        "run":run+1,"cache":if run==0 {"cold"} else {"repeat"},
                        "resolve_ms":resolve_ms,"cdn_first_bytes_ms":now.elapsed().as_millis(),
                        "item":index+1,"total":count,"kind":item.kind(),"audio":item.audible,
                        "dimensions":item.dimensions,"status":status,"read_bytes":bytes,
                        "mp4_bytes":item.mp4_bytes
                    })
                );
            } else {
                println!("{} HTTP {} audio={:?}", item.kind(), status, item.audible);
            }
        }
    }
    Ok(())
}
fn log_targets() -> tracing_subscriber::filter::Targets {
    use tracing_subscriber::filter::{LevelFilter, Targets};
    // SQLx 0.8 logs both the name and the value of unknown URL options.
    Targets::new()
        .with_default(LevelFilter::INFO)
        .with_target("symphonia", LevelFilter::OFF)
        .with_target("sqlx_postgres::options::parse", LevelFilter::OFF)
}

#[tokio::main(worker_threads = 2)]
async fn main() {
    use tracing_subscriber::prelude::*;
    // Keep machine-readable probe output free of operational tracing.
    let filter = if matches!(
        std::env::args().nth(1).as_deref(),
        Some("probe" | "probe-bench" | "download")
    ) {
        log_targets().with_default(tracing_subscriber::filter::LevelFilter::WARN)
    } else {
        log_targets()
    };
    tracing_subscriber::registry()
        .with(filter)
        .with(tracing_subscriber::fmt::layer().with_target(false))
        .init();
    if let Err(e) = main_task().await {
        if e.downcast_ref::<sqlx::Error>().is_some() {
            eprintln!("Database error. Check connection and schema permissions.")
        } else if e.downcast_ref::<reqwest::Error>().is_some() {
            eprintln!("Network request failed")
        } else {
            eprintln!("{e}")
        }
        std::process::exit(1)
    }
}
