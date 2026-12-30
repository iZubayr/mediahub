//! Isolated comparison on the single non-music "Me at the zoo" speech control.
use anyhow::{Context, Result, ensure};
use rustypipe::{
    client::RustyPipe,
    error::{Error, ExtractionError},
    model::VideoItem,
};
use serde_json::json;
use std::{
    fs::OpenOptions,
    io::Write,
    path::Path,
    time::{Duration, Instant},
};
const ID: &str = "jNQXAC9IVRw";
const TITLE: &str = "Me at the zoo";
const MAX: u64 = 2 << 20;

mod media {
    #[derive(Debug)]
    pub enum Problem {
        Audio,
        Size,
        Timeout,
    }
    impl std::fmt::Display for Problem {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            write!(f, "{:?}", self)
        }
    }
    impl std::error::Error for Problem {}
}
mod music_timing {
    use std::time::Duration;
    #[derive(Default)]
    pub struct Timing {
        pub decoder_fallback: bool,
        pub encoder_time: Duration,
        pub decode_time: Duration,
        pub parallel: bool,
    }
    pub enum Stage {
        Encode,
        Validate,
    }
    impl Timing {
        pub fn enter(&mut self, _: Stage) {}
    }
}
mod extract {
    use std::process::Stdio;
    use tokio::process::Command;
    pub fn isolated_child(cmd: &mut Command) -> &mut Command {
        cmd.env_clear()
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .kill_on_drop(true)
    }
}
fn ffmpeg(binary: &str, src: &Path) -> tokio::process::Command {
    let mut cmd = tokio::process::Command::new(binary);
    cmd.args([
        "-nostdin",
        "-v",
        "error",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
    ])
    .arg(src)
    .args(["-map", "0:a:0", "-vn", "-sn", "-dn"]);
    cmd
}
#[allow(dead_code)]
mod mp3;

async fn verify() -> Result<()> {
    let now = Instant::now();
    let src = Path::new("control.bin");
    let dest = Path::new("control.mp3");
    let meta = src.symlink_metadata()?;
    ensure!(meta.is_file() && (1..=MAX).contains(&meta.len()) && !dest.exists());
    let duration_ms = std::env::var("CONTROL_MS")?.parse::<u32>()?;
    ensure!((18000..=20500).contains(&duration_ms) || duration_ms == 65000);
    let expected = f64::from(duration_ms) / 1000.0;
    let mut timing = music_timing::Timing::default();
    mp3::mp3(
        &std::env::var("CONTROL_FFMPEG")?,
        src,
        dest,
        18,
        MAX,
        Some(expected),
        &mut timing,
    )
    .await?;
    // Full-track library validation only applies above the 60 second minimum.
    // All outputs already passed the production MP3 packet validation.
    if expected >= 60. {
        let measured = mp3::library_duration(dest, 66)
            .await
            .context("mp3 invalid")?;
        ensure!((measured - expected).abs() < 0.25);
    }
    println!(
        "ZOO {}",
        json!({"stage":"mp3","status":"ok",
      "bytes":dest.metadata()?.len(),"ms":now.elapsed().as_millis(),"decoder_fallback":timing.decoder_fallback})
    );
    Ok(())
}

fn reason(e: &Error) -> &'static str {
    let msg = e.to_string().to_ascii_lowercase();
    if msg.contains("not a bot") || msg.contains("captcha") {
        return "bot_check";
    }
    if msg.contains("sign in") || msg.contains("login") {
        return "login_required";
    }
    if msg.contains("timed out") || msg.contains("timeout") {
        return "timeout";
    }
    match e {
        Error::HttpStatus(403, _) => "forbidden",
        Error::HttpStatus(429, _) => "rate_limit",
        Error::HttpStatus(_, _) => "http_error",
        Error::Http(_) => "network",
        Error::Auth(_) => "login_required",
        Error::Extraction(ExtractionError::Unavailable { .. }) => "unavailable",
        Error::Extraction(ExtractionError::InvalidData(_)) => "unexpected_response",
        Error::Extraction(ExtractionError::BadRequest(_)) => "bad_request",
        Error::Extraction(ExtractionError::NotFound { .. }) => "missing",
        Error::Extraction(ExtractionError::Deobfuscation(_)) => "player_error",
        Error::Extraction(ExtractionError::Botguard(_)) => "client_requirement",
        _ => "client_error",
    }
}
fn failure(stage: &str, now: Instant, e: &Error) {
    let mut obj = json!({"stage":stage,"status":reason(e),"ms":now.elapsed().as_millis()});
    if let Error::HttpStatus(status, _) = e {
        obj["http"] = json!(*status);
    }
    if let Error::Extraction(ExtractionError::Unavailable { reason, .. }) = e {
        obj["library_reason"] = json!(reason.to_string());
    }
    println!("ZOO {obj}");
}

async fn rustypipe_control() -> Result<()> {
    let mut now = Instant::now();
    let client = RustyPipe::builder()
        .no_storage()
        .no_reporter()
        .no_botguard()
        .unauthenticated()
        .timeout(Duration::from_secs(12))
        .n_http_retries(1)
        .build()?;
    let q = client.query();
    println!(
        "ZOO {}",
        json!({"stage":"bootstrap","status":"ok","ms":now.elapsed().as_millis()})
    );
    now = Instant::now();
    if std::env::args().nth(1).as_deref() == Some("search") {
        match q.search::<VideoItem, _>(TITLE).await {
            Ok(page) => {
                let ok = page.items.items.iter().any(|x| x.id == ID);
                println!(
                    "ZOO {}",
                    json!({"stage":"search","status":if ok {"matched"} else {"no_exact_match"},
                "count":page.items.items.len(),"ms":now.elapsed().as_millis()})
                );
            }
            Err(e) => {
                failure("search", now, &e);
                if matches!(
                    reason(&e),
                    "bot_check" | "login_required" | "forbidden" | "rate_limit"
                ) {
                    return Ok(());
                }
            }
        }
        return Ok(());
    }
    now = Instant::now();
    let p = match q.player(ID).await {
        Ok(p) => p,
        Err(e) => {
            failure("player", now, &e);
            return Ok(());
        }
    };
    let meta = p.details.id == ID
        && p.details.name.as_deref() == Some(TITLE)
        && (18..=20).contains(&p.details.duration);
    println!(
        "ZOO {}",
        json!({"stage":"player","status":if meta {"ok"} else {"identity_mismatch"},
        "metadata":meta,"formats":p.audio_streams.len(),"duration":p.details.duration,"ms":now.elapsed().as_millis()})
    );
    if !meta {
        return Ok(());
    }
    now = Instant::now();
    let Some(s) = p
        .audio_streams
        .iter()
        .filter(|s| s.size <= MAX)
        .max_by_key(|s| s.bitrate)
    else {
        println!("ZOO {}", json!({"stage":"audio","status":"no_audio"}));
        return Ok(());
    };
    let url = reqwest::Url::parse(&s.url).context("bad source")?;
    ensure!(
        url.scheme() == "https"
            && url
                .host_str()
                .is_some_and(|h| h.ends_with(".googlevideo.com"))
            && url.username().is_empty()
            && url.password().is_none()
            && url.port().is_none(),
        "bad source"
    );
    let mut reply = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(25))
        .build()?
        .get(url)
        .send()
        .await?;
    if reply.status().as_u16() != 200 {
        println!(
            "ZOO {}",
            json!({"stage":"audio","status":"http_error","http":reply.status().as_u16(),"ms":now.elapsed().as_millis()})
        );
        return Ok(());
    }
    let kind = reply
        .headers()
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    // reqwest's size hint becomes zero once the response body has been drained.
    let expected = reply.content_length();
    println!(
        "ZOO {}",
        json!({"stage":"headers","status":"ok","http":200,"itag":s.itag,
        "media_bytes":s.size,"header_bytes":expected,"ms":now.elapsed().as_millis()})
    );
    ensure!(
        kind.starts_with("audio/webm") || kind.starts_with("audio/mp4"),
        "not audio"
    );
    ensure!(expected.is_none_or(|size| size <= MAX), "oversize");
    let transfer = Instant::now();
    let mut buf = Vec::new();
    while let Some(chunk) = reply.chunk().await? {
        ensure!(buf.len() + chunk.len() <= MAX as usize, "oversize");
        buf.extend_from_slice(&chunk);
    }
    let count = buf.len() as u64;
    ensure!(
        count > 0 && (s.size == 0 || s.size == count) && expected.is_none_or(|n| n == count),
        "length mismatch"
    );
    OpenOptions::new()
        .create_new(true)
        .write(true)
        .open("control.bin")?
        .write_all(&buf)?;
    println!(
        "ZOO {}",
        json!({"stage":"audio","status":"ok","bytes":count,"itag":s.itag,
        "duration_ms":s.duration_ms,"ms":now.elapsed().as_millis(),"body_ms":transfer.elapsed().as_millis()})
    );
    Ok(())
}
#[tokio::main(flavor = "current_thread")]
async fn main() {
    let verify_only = matches!(std::env::args().nth(1).as_deref(), Some("verify"));
    let result = if verify_only {
        verify().await
    } else {
        rustypipe_control().await
    };
    if let Err(err) = result {
        let message = err.to_string();
        let status = if let Some(network) = err.downcast_ref::<reqwest::Error>() {
            if network.is_timeout() {
                "timeout"
            } else if network.is_connect() {
                "connect_error"
            } else if network.is_body() {
                "body_error"
            } else {
                "request_error"
            }
        } else {
            match message.as_str() {
                "length mismatch" => "length_mismatch",
                "bad source" => "unexpected_source",
                "not audio" => "not_audio",
                "oversize" => "oversize",
                "mp3 invalid" => "decoder_validation",
                "incomplete audio" => "incomplete",
                "duration" => "duration",
                "Audio" => "invalid",
                "Timeout" => "timeout",
                _ => "validation_error",
            }
        };
        println!(
            "ZOO {}",
            json!({"stage": if verify_only {"mp3"} else {"client"},"status":status})
        );
        std::process::exit(2);
    }
}
