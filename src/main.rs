mod audio;
mod config;
mod db;
mod deploy;
mod extract;
mod fingerprint;
mod inline;
mod media;
mod mp4;
#[cfg(test)]
mod regressions;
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
async fn check(c: &Config) -> Result<()> {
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
            let parts: Vec<u32> = v
                .split('.')
                .take(3)
                .filter_map(|n| n.parse().ok())
                .collect();
            ensure!(
                parts.as_slice() >= [2026, 8, 19].as_slice(),
                "yt-dlp 2026.08.19 or newer required"
            );
        }
        println!("{v}");
    }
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
    Ok(())
}
async fn main_task() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let mode = args.get(1).map(String::as_str).unwrap_or("serve");
    if matches!(mode, "check-deploy" | "restart") {
        return deploy::restart(mode == "check-deploy").await;
    }
    let c = Config::read()?;
    if mode == "check" {
        return check(&c).await;
    }
    let http = state::client()?;
    let telegram = format!("https://api.telegram.org/bot{}", c.token);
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
        let info = telegram::call(&http, &telegram, "getWebhookInfo", json!({})).await?;
        ensure!(
            info["url"] == format!("{}{}", c.base, c.path),
            "webhook mismatch"
        );
        return Ok(());
    }
    if matches!(mode, "probe" | "probe-bench") {
        let src = media::Source::parse(args.get(2).context("provide Instagram URL")?)?;
        let repeats = if mode == "probe-bench" { 3 } else { 1 };
        let pool =
            sqlx::postgres::PgPoolOptions::new().connect_lazy("postgres://localhost/unused")?;
        let app = App::new(c, pool, http, telegram, String::new());
        let src = app.canonical_source(&src).await?;
        for run in 0..repeats {
            let started = std::time::Instant::now();
            let resolved = app.resolve(&src, false).await?;
            let resolve_ms = started.elapsed().as_millis();
            let count = resolved.items.len();
            for (index, item) in resolved.items.into_iter().enumerate() {
                let now = std::time::Instant::now();
                let mut response = app.cdn_response(&item.url, Some("bytes=0-255")).await?;
                let status = response.status().as_u16();
                let bytes = response
                    .chunk()
                    .await?
                    .map_or(0, |chunk| chunk.len().min(256));
                if mode == "probe-bench" {
                    println!(
                        "{}",
                        json!({
                            "run":run+1,"cache":if run==0 {"cold"} else {"repeat"},
                            "resolve_ms":resolve_ms,"cdn_first_bytes_ms":now.elapsed().as_millis(),
                            "item":index+1,"total":count,"kind":item.kind(),"audio":item.audible,
                            "dimensions":item.dimensions,"status":status,"read_bytes":bytes
                        })
                    );
                } else {
                    println!("{} HTTP {} audio={:?}", item.kind(), status, item.audible);
                }
            }
        }
        return Ok(());
    }
    ensure!(
        mode == "serve",
        "expected serve, check, probe, probe-bench or verify"
    );
    check(&c).await?;
    let user = telegram::call(&http, &telegram, "getMe", json!({})).await?;
    ensure!(user["id"] == c.bot, "bot id mismatch");
    let name = user["username"]
        .as_str()
        .context("bot username")?
        .to_owned();
    let listener = tokio::net::TcpListener::bind((c.host.as_str(), c.port)).await?;
    let pool = db::connect(&c).await?;
    let app = App::new(c, pool, http, telegram, name);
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
#[tokio::main(worker_threads = 2)]
async fn main() {
    tracing_subscriber::fmt().with_target(false).init();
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
