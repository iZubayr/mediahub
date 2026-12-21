//! Generate original local audio samples. Inspect the output independently with FFprobe.
use super::{Slots, execute, mp3};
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
    mp3("ffmpeg", &src, &dst, 30, 1024 * 1024).await.unwrap();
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
    let duration = info["format"]["duration"]
        .as_str()
        .unwrap()
        .parse::<f64>()
        .unwrap();
    assert!((1.2..1.5).contains(&duration));
    assert!(!info.to_string().contains("source-only") && !info.to_string().contains("secret"));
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
    assert!(mp3("ffmpeg", &src, &dst, 20, 65536).await.is_err());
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
        mp3("ffmpeg", &src, &dir.path().join("track.mp3"), 20, 4096)
            .await
            .is_err()
    );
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
    cancelled_waiter_maximum_slots(4);
}
