//! Generate original local audio samples. Inspect the output independently with FFprobe.
use super::{Slots, Timing, execute, mp3};
use crate::fingerprint::signature;
use serde_json::Value;
use tokio::process::Command;

async fn convert(ext: &str, codec: &str, rate: &str, channels: &str) {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join(format!("sample track.{ext}"));
    let dst = dir.path().join("output.mp3");
    let mut generator = Command::new("ffmpeg");
    generator
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=523:duration=1.25",
            "-ar",
            rate,
            "-ac",
            channels,
            "-metadata",
            "title=source-only",
            "-metadata",
            "artist=secret",
            "-c:a",
            codec,
        ])
        .arg(&src);
    execute(&mut generator, 30, 1024).await.unwrap();
    let mut timing = Timing::new();
    let duration = super::codec::duration(&src).await;
    if ext == "webm" || ext == "m4a" {
        assert!(duration.is_some_and(|s| (1.2..1.5).contains(&s)));
    }
    mp3(
        "no-external-decoder",
        &src,
        &dst,
        30,
        1024 * 1024,
        duration,
        &mut timing,
    )
    .await
    .unwrap();
    assert!(!timing.decoder_fallback);
    let mut probe = Command::new("ffprobe");
    probe
        .args([
            "-v",
            "error",
            "-of",
            "json",
            "-show_streams",
            "-show_format",
        ])
        .arg(&dst);
    let bytes = execute(&mut probe, 30, 65536).await.unwrap();
    let info: Value = serde_json::from_slice(&bytes).unwrap();
    let tracks = info["streams"].as_array().unwrap();
    assert_eq!(tracks.len(), 1);
    assert_eq!(tracks[0]["codec_name"], "mp3");
    assert_eq!(tracks[0]["codec_type"], "audio");
    assert_eq!(tracks[0]["channels"].to_string(), channels);
    assert_eq!(tracks[0]["sample_rate"], rate);
    let bitrate: u32 = tracks[0]["bit_rate"].as_str().unwrap().parse().unwrap();
    assert!((158_000..=162_000).contains(&bitrate));
    let duration = info["format"]["duration"]
        .as_str()
        .unwrap()
        .parse::<f64>()
        .unwrap();
    assert!((1.2..1.5).contains(&duration));
    assert!(!info.to_string().contains("source-only") && !info.to_string().contains("secret"));
    // A parseable container can still hold silence or play the wrong pitch.
    // Independently decode it and measure the generator's 523 Hz component.
    let mut check = Command::new("ffmpeg");
    check
        .args(["-v", "error", "-xerror", "-i"])
        .arg(&dst)
        .args(["-ar", "16000", "-ac", "1", "-f", "s16le", "pipe:1"]);
    let raw = execute(&mut check, 30, 65536).await.unwrap();
    let (pcm, rest) = raw.as_chunks::<2>();
    assert!(rest.is_empty() && (19_000..24_000).contains(&pcm.len()));
    let mut tone = (0., 0.);
    for (i, &sample) in pcm.iter().enumerate() {
        let x = f64::from(i16::from_le_bytes(sample)) / 32768.;
        let phase = std::f64::consts::TAU * 523. * i as f64 / 16000.;
        tone.0 += x * phase.cos();
        tone.1 += x * phase.sin();
    }
    assert!(tone.0.hypot(tone.1) / pcm.len() as f64 > 0.02);
}

async_cases! { convert;
    aac_in_mp4("mp4","aac","48000","2");
    m4a_voice("m4a","aac","16000","1");
    raw_pcm_wave("wav","pcm_s16le","44100","2");
    mono_24bit("wav","pcm_s24le","32000","1");
    lossless_input("flac","flac","44100","1");
    opus_in_webm("webm","libopus","48000","2");
    mp3_reencode("mp3","libmp3lame","44100","2");
    mov_soundtrack("mov","aac","22050","1");
}

async fn corrupt(input: &[u8]) {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("source.mp4");
    let dst = dir.path().join("song.mp3");
    std::fs::write(&src, input).unwrap();
    assert!(
        mp3("ffmpeg", &src, &dst, 20, 65536, None, &mut Timing::new())
            .await
            .is_err()
    );
    assert!(!dst.exists());
}
async_cases! { corrupt;
    empty_source(b"");
    truncated_movie(b"\0\0\0\x14ftypisom");
    html_instead_of_media(b"<!DOCTYPE html><title>login</title>");
    malformed_wav(b"RIFF\xff\xff\xff\xffWAVEfmt ");
}

#[tokio::test]
async fn encoding_must_not_succeed_with_a_truncated_track() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("large.wav");
    let mut generator = Command::new("ffmpeg");
    generator
        .args(["-v", "error", "-f", "lavfi", "-i", "sine=duration=3"])
        .arg(&src);
    execute(&mut generator, 30, 1024).await.unwrap();
    assert!(
        mp3(
            "ffmpeg",
            &src,
            &dir.path().join("track.mp3"),
            20,
            4096,
            None,
            &mut Timing::new()
        )
        .await
        .is_err()
    );
    assert!(!dir.path().join("track.mp3").exists());
    assert!(
        mp3(
            "unused",
            &src,
            &dir.path().join("track.mp3"),
            20,
            1 << 20,
            Some(60.),
            &mut Timing::new()
        )
        .await
        .is_err()
    );
    assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
}

#[tokio::test]
async fn unsupported_rate_only_uses_ffmpeg_for_pcm() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("hi.wav");
    let dst = dir.path().join("out.mp3");
    let mut generator = Command::new("ffmpeg");
    generator
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=96000:duration=1.25",
            "-ac",
            "2",
        ])
        .arg(&src);
    execute(&mut generator, 30, 1024).await.unwrap();
    let mut timing = Timing::new();
    mp3("ffmpeg", &src, &dst, 30, 1 << 20, Some(1.25), &mut timing)
        .await
        .unwrap();
    assert!(timing.decoder_fallback);
    let mut decode = Command::new("ffmpeg");
    decode
        .args(["-v", "error", "-xerror", "-i"])
        .arg(&dst)
        .args(["-f", "null", "-"]);
    execute(&mut decode, 30, 1024).await.unwrap();
}

fn no_fingerprint(n: usize, val: u8) {
    assert!(signature(&vec![val; n]).is_none());
}
cases! { no_fingerprint;
    no_sample(0,0);
    short_sample(31999,107);
    over_twelve_seconds(384002,128);
    silence_one_second(32000,0);
    silence_full_length(384000,0);
}

async fn permits(count: i32) {
    let slots = Slots::default();
    let mut active = Vec::new();
    for _ in 0..count {
        active.push(slots.take(count).await);
    }
    let mut pending = Box::pin(slots.take(count));
    assert!(futures_util::poll!(&mut pending).is_pending());
    drop(pending);
    active.pop();
    let _p = tokio::time::timeout(std::time::Duration::from_secs(2), slots.take(count))
        .await
        .unwrap();
}
async_cases! { permits;
    cancelled_waiter_single_slot(1);
    cancelled_waiter_two_slots(2);
    cancelled_waiter_maximum_slots(5);
}

#[tokio::test]
async fn reducing_a_busy_limit_counts_every_unfinished_song() {
    let slots = Slots::default();
    let mut active = Vec::new();
    for _ in 0..5 {
        active.push(slots.take(5).await);
    }
    drop(active.remove(0));
    let next = slots.take(1);
    tokio::pin!(next);
    while !active.is_empty() {
        assert!(futures_util::poll!(&mut next).is_pending());
        active.pop();
    }
    let _permit = tokio::time::timeout(std::time::Duration::from_secs(2), next)
        .await
        .unwrap();
}

#[tokio::test]
async fn raised_limit_wakes_an_already_queued_song() {
    let slots = Slots::default();
    slots.resize(1);
    let first = slots.take(5).await;
    let next = slots.take(1);
    tokio::pin!(next);
    assert!(futures_util::poll!(&mut next).is_pending());
    slots.resize(2);
    let second = tokio::time::timeout(std::time::Duration::from_secs(2), next)
        .await
        .unwrap();
    assert_eq!(slots.running(), 2);
    slots.resize(1);
    drop(first);
    let next = slots.take(5);
    tokio::pin!(next);
    assert!(futures_util::poll!(&mut next).is_pending());
    drop(second);
    let _last = tokio::time::timeout(std::time::Duration::from_secs(2), next)
        .await
        .unwrap();
}

#[tokio::test]
async fn twelve_seconds_are_available_before_the_video_finishes() {
    use crate::media::item;
    let app = crate::regressions::app();
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("fast.mp4");
    let mut generator = Command::new("ffmpeg");
    generator
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=40:size=240x160:rate=12",
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=color=pink:duration=40:seed=777",
            "-threads",
            "1",
            "-c:v",
            "mpeg4",
            "-q:v",
            "4",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
        ])
        .arg(&src);
    execute(&mut generator, 30, 1024).await.unwrap();
    let data = std::fs::read(&src).unwrap();
    let mut it = item(&serde_json::json!({"video_url":"https://edge.cdninstagram.com/music.mp4","has_audio":true}),"reel").unwrap();
    it.mp4_bytes = Some(data.len() as u64);
    let data = axum::body::Bytes::from(data);
    let payload = data.clone();
    let base = crate::regressions::server(axum::Router::new().route(
        "/clip",
        axum::routing::get(move || async move { ([("content-type", "video/mp4")], payload) }),
    ))
    .await;
    let response = reqwest::get(format!("{base}/clip")).await.unwrap();
    let out = dir.path().join("prefix.mp4");
    let mut timing = Timing::new();
    let expected = app.sample(&src, 0, &mut timing).await.unwrap();
    let (actual, pending) = app
        .first_sample(&it, response, &out, true, &mut timing)
        .await
        .unwrap();
    assert_eq!(actual.len(), 384000);
    assert_eq!(actual, expected);
    assert!(std::fs::metadata(&out).unwrap().len() < data.len() as u64);
    pending.unwrap().finish().await.unwrap();
    assert_eq!(std::fs::read(&out).unwrap(), data);

    // Sessions must always finish the transfer, even on a fast-start file.
    let response = reqwest::get(format!("{base}/clip")).await.unwrap();
    let (session, pending) = app
        .first_sample(&it, response, &out, false, &mut timing)
        .await
        .unwrap();
    assert_eq!(session, expected);
    assert!(pending.is_none());
    assert_eq!(std::fs::read(&out).unwrap(), data);

    // Simulate an overoptimistic estimate. FFmpeg may succeed but return
    // fewer than 384000 bytes. Resume this response and redo the sample.
    let mut skewed = data.to_vec();
    let mvhd = skewed.windows(4).position(|b| b == b"mvhd").unwrap() + 4;
    assert_eq!(skewed[mvhd], 0);
    let scale = u32::from_be_bytes(skewed[mvhd + 12..mvhd + 16].try_into().unwrap());
    skewed[mvhd + 16..mvhd + 20].copy_from_slice(&(scale * 600).to_be_bytes());
    let payload = axum::body::Bytes::from(skewed);
    let base = crate::regressions::server(axum::Router::new().route(
        "/clip",
        axum::routing::get(move || async move { ([("content-type", "video/mp4")], payload) }),
    ))
    .await;
    let response = reqwest::get(format!("{base}/clip")).await.unwrap();
    let mut timing = Timing::new();
    let (actual, pending) = app
        .first_sample(&it, response, &out, true, &mut timing)
        .await
        .unwrap();
    assert_eq!(actual, expected);
    assert_eq!(timing.samples, 2);
    assert!(pending.is_none());
    assert_eq!(timing.video_bytes, data.len() as u64);
}
