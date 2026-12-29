use super::*;
use crate::config::Config;
use std::{io::Write, time::Instant};

// Single non-musical signal. The checks exercise the same 60 s minimum as delivery.
fn signal(file: &Path) -> Result<()> {
    let n = 48000u32 * 61;
    let mut wav = std::io::BufWriter::new(std::fs::File::create_new(file)?);
    wav.write_all(b"RIFF")?;
    wav.write_all(&(36 + 2 * n).to_le_bytes())?;
    wav.write_all(b"WAVEfmt ")?;
    wav.write_all(&16u32.to_le_bytes())?;
    wav.write_all(&[1, 0, 1, 0])?;
    wav.write_all(&48000u32.to_le_bytes())?;
    wav.write_all(&96000u32.to_le_bytes())?;
    wav.write_all(&[2, 0, 16, 0])?;
    wav.write_all(b"data")?;
    wav.write_all(&(2 * n).to_le_bytes())?;
    for i in 0..n {
        let s = (i % (48000 * 15)) as f32 / 48000.0;
        let v = if (0.12..0.49).contains(&s) {
            let env = ((s - 0.12) * 40.0).min((0.49 - s) * 40.0).min(1.0);
            ((s * std::f32::consts::TAU * 530.).sin() * env * 420.) as i16
        } else {
            0
        };
        wav.write_all(&v.to_le_bytes())?;
    }
    wav.flush()?;
    Ok(())
}

#[tokio::test]
#[ignore]
async fn measured_upload() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let input = dir.path().join("signal.wav");
    let mp = dir.path().join("test.mp3");
    signal(&input)?;
    let mut t = Timing::new();
    let encode = Instant::now();
    mp3(
        "no-external-decoder",
        &input,
        &mp,
        90,
        2 << 20,
        Some(61.),
        &mut t,
    )
    .await?;
    let conversion_ms = encode.elapsed().as_millis();
    let bytes = std::fs::read(&mp)?;
    let digest = hash(&bytes);
    ensure!(
        digest == "36ea02364b175285550a0462fc03be77622d32c11aaf27b3cbde746af2e53981"
            && bytes.len() == 1_221_120
    );
    ensure!(!t.decoder_fallback && codec::library_duration(&mp, 120).await.is_some());
    eprintln!(
        "CHECK validated_signal bytes={} conversion_ms={} encoding_ms={}",
        bytes.len(),
        conversion_ms,
        t.encoder_time.as_millis()
    );
    if std::env::var("MEDIAHUB_QA_ONCE").ok().as_deref()
        != Some("206c9d26713fa08e2224544619b744f204711ae7")
    {
        return Ok(());
    }
    let root = std::env::current_dir()?;
    ensure!(root == Path::new("/home/zubayr/mediahub") && !root.join(".runtime").is_symlink());
    let conf: HashMap<_, _> = dotenvy::from_path_iter(".env")
        .ok()
        .context("configuration")?
        .collect::<std::result::Result<_, _>>()
        .ok()
        .context("configuration")?;
    let base = conf
        .get("PUBLIC_BASE_URL")
        .context("base")?
        .trim_end_matches('/');
    ensure!(base == "https://zubayr.alwaysdata.net");
    let chat = conf
        .get("ADMIN_IDS")
        .context("missing admin")?
        .trim()
        .parse::<i64>()?;
    ensure!(chat > 0);
    let token = conf.get("TELEGRAM_BOT_TOKEN").context("no bot token")?;
    let (n, s) = token.split_once(':').context("token")?;
    ensure!(identifier(s) && s.len() >= 20);
    let mut cfg = Config::read()?;
    cfg.bot = n.parse::<i64>()?;
    let http = crate::state::bot_client(&cfg)?;
    let current = http
        .get(format!("{base}/health"))
        .query(&[("probe", Uuid::new_v4().to_string())])
        .send()
        .await?
        .error_for_status()?
        .json::<Value>()
        .await?;
    ensure!(
        current["revision"] == "206c9d26713fa08e2224544619b744f204711ae7"
            && current["status"] == "ok"
            && current["database"] == "ok"
    );
    ensure!(current["music_slots"]["active"] == 0 && current["music_slots"]["waiting"] == 0);
    let api = format!("https://api.telegram.org/bot{token}");
    let me = crate::telegram::call(&http, &api, "getMe", json!({})).await?;
    ensure!(me["id"] == cfg.bot && me["is_bot"] == true);
    let name = me["username"].as_str().context("name")?.to_owned();
    let webhook = crate::telegram::call(&http, &api, "getWebhookInfo", json!({})).await?;
    let hook = conf
        .get("WEBHOOK_PATH")
        .map(String::as_str)
        .unwrap_or("/telegram/webhook");
    ensure!(webhook["url"] == format!("{base}{hook}"));
    let admin = crate::telegram::call(&http, &api, "getChat", json!({"chat_id":chat})).await?;
    ensure!(admin["id"] == chat && admin["type"] == "private");
    eprintln!("CHECK health and private destination verified");
    let pool =
        sqlx::postgres::PgPoolOptions::new().connect_lazy("postgres://127.0.0.1:1/unused")?;
    let app = App::new(cfg, pool, http.clone(), api, name);
    // Never resend on timeout or an ambiguous response.
    std::fs::File::create_new(root.join(".runtime/qa-206c9d2-signal.once"))?;
    let fields = json!({"chat_id":chat,"disable_notification":true,"protect_content":true,
        "title":"MediaHub • AlwaysData tezlik sinovi","performer":"MediaHub",
        "caption":"AlwaysData tezlik sinovi. 61 soniyalik past ovozli signal."});
    let upload = Instant::now();
    let id = app.send_audio(&mp, &fields, "MediaHub-sinov.mp3").await?;
    let sent = upload.elapsed().as_millis();
    eprintln!(
        "CHECK Rust sendAudio confirmed upload_ms={sent} bytes={}",
        bytes.len()
    );
    let info = app.tg("getFile", json!({"file_id":id})).await?;
    let name = info["file_path"].as_str().context("file path")?;
    ensure!(
        name.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/-_.".contains(&b))
            && !name.contains("..")
    );
    let start = Instant::now();
    let response = http
        .get(format!("https://api.telegram.org/file/bot{token}/{name}"))
        .send()
        .await
        .map_err(|e| e.without_url())?;
    ensure!(response.status().is_success());
    ensure!(bounded(response, 2 << 20).await? == bytes);
    eprintln!(
        "CHECK Telegram roundtrip exact read_ms={}",
        start.elapsed().as_millis()
    );
    Ok(())
}
