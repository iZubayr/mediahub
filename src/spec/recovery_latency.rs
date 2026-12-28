use super::*;
use axum::{
    Router,
    http::{HeaderMap, StatusCode},
    routing::get,
};
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};
use std::time::Instant;

const CDN: &str = "https://edge.cdninstagram.com/video.mp4";
async fn endpoint(
    first_delay: u64,
    first: StatusCode,
    second: StatusCode,
    second_url: &'static str,
) -> (String, Arc<AtomicUsize>) {
    let calls = Arc::new(AtomicUsize::new(0));
    let count = calls.clone();
    let site = crate::regressions::server(Router::new().route(
        "/video",
        get(move |headers: HeaderMap| {
            let index = count.fetch_add(1, Ordering::SeqCst);
            async move {
                assert_eq!(headers["range"], "bytes=0-0");
                assert!(!headers.contains_key("authorization") && !headers.contains_key("cookie"));
                if index == 0 {
                    tokio::time::sleep(Duration::from_millis(first_delay)).await;
                    (first, [("location", CDN)])
                } else {
                    (second, [("location", second_url)])
                }
            }
        }),
    ))
    .await;
    (format!("{site}/video"), calls)
}

#[tokio::test]
async fn slow_redirect_uses_one_bounded_parallel_read() {
    let a = crate::regressions::app();
    let (url, calls) = endpoint(5568, StatusCode::FOUND, StatusCode::FOUND, CDN).await;
    let start = Instant::now();
    let result = tokio::time::timeout(
        Duration::from_secs(3),
        a.recovery_location(&url, RECOVERY_DELAY),
    )
    .await
    .expect("did not recover from the slow response");
    eprintln!(
        "slow primary 5568ms, resolved in {}ms",
        start.elapsed().as_millis()
    );
    assert_eq!(result.as_deref(), Some(CDN));
    assert_eq!(calls.load(Ordering::SeqCst), 2);
    assert!(!a.reserve_recovery_read());
}

#[tokio::test]
async fn quick_redirect_and_rate_limit_never_start_a_second_read() {
    let a = crate::regressions::app();
    for code in [
        StatusCode::FOUND,
        StatusCode::FORBIDDEN,
        StatusCode::TOO_MANY_REQUESTS,
        StatusCode::BAD_GATEWAY,
        StatusCode::OK,
    ] {
        let (url, calls) = endpoint(0, code, StatusCode::FOUND, CDN).await;
        let result = a.recovery_location(&url, Duration::from_secs(2)).await;
        assert_eq!(result.is_some(), code == StatusCode::FOUND);
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }
    assert!(a.reserve_recovery_read());
}

#[tokio::test]
async fn a_bad_alternate_location_never_replaces_a_valid_primary() {
    let a = crate::regressions::app();
    let (url, calls) = endpoint(
        180,
        StatusCode::FOUND,
        StatusCode::FOUND,
        "https://not-cdn.example.org/data",
    )
    .await;
    assert_eq!(
        a.recovery_location(&url, Duration::from_millis(15))
            .await
            .as_deref(),
        Some(CDN)
    );
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn simultaneous_slow_probes_share_one_extra_read() {
    let a = crate::regressions::app();
    let (left, l) = endpoint(200, StatusCode::FOUND, StatusCode::FOUND, CDN).await;
    let (right, r) = endpoint(200, StatusCode::FOUND, StatusCode::FOUND, CDN).await;
    let delay = Duration::from_millis(20);
    let (one, two) = tokio::join!(
        a.recovery_location(&left, delay),
        a.recovery_location(&right, delay)
    );
    assert_eq!(one.as_deref(), Some(CDN));
    assert_eq!(two.as_deref(), Some(CDN));
    assert_eq!(l.load(Ordering::SeqCst) + r.load(Ordering::SeqCst), 3);
}

#[tokio::test]
async fn both_redirects_must_target_an_official_cdn() {
    let a = crate::regressions::app();
    let (url, calls) = endpoint(
        180,
        StatusCode::TOO_MANY_REQUESTS,
        StatusCode::FOUND,
        "http://127.0.0.1:9999/",
    )
    .await;
    assert!(
        a.recovery_location(&url, Duration::from_millis(10))
            .await
            .is_none()
    );
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}

fn candidate(audio: bool) -> Tracks {
    Tracks {
        audio,
        dimensions: Some((720, 1280)),
        mp4_bytes: Some(8192),
    }
}

#[tokio::test]
async fn a_later_higher_resolution_with_audio_wins_even_if_first_finishes_early() {
    let urls = ["small".into(), "hd".into(), "large-silent".into()];
    let best = audible_variant(&urls, true, |url| async move {
        let mut meta = candidate(url != "large-silent");
        meta.dimensions = Some(match url.as_str() {
            "small" => (360, 478),
            "hd" => (1080, 1440),
            _ => (2160, 2880),
        });
        Some(meta)
    })
    .await
    .unwrap();
    assert_eq!(best.0, "hd");
    let mut video = crate::media::item(
        &serde_json::json!({"video_url":"https://edge.cdninstagram.com/v.mp4"}),
        "reel",
    )
    .unwrap();
    candidate(true).apply(&mut video);
    assert!(best.1.improves(&video, 9000));
    assert!(!best.1.improves(&video, 5000));
    assert!(!candidate(false).improves(&video, 9000));
    assert!(!candidate(true).improves(&video, 9000));
}

#[tokio::test]
async fn variants_overlap_without_preferring_low_quality() {
    use tokio::sync::Notify;
    let second_started = Notify::new();
    let urls = ["best".into(), "small".into(), "muted".into()];
    let selection = audible_variant(&urls, true, |url| {
        let notify = &second_started;
        async move {
            match url.as_str() {
                "best" => {
                    notify.notified().await;
                    Some(candidate(true))
                }
                "small" => {
                    notify.notify_one();
                    Some(candidate(true))
                }
                _ => None,
            }
        }
    });
    let (url, _) = tokio::time::timeout(Duration::from_secs(2), selection)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(url, "best");
}

#[tokio::test]
async fn album_does_not_multiply_concurrent_header_requests() {
    let calls = AtomicUsize::new(0);
    let urls = ["muted".into(), "ok".into(), "unused".into()];
    let result = audible_variant(&urls, false, |url| {
        calls.fetch_add(1, Ordering::SeqCst);
        async move { Some(candidate(url == "ok")) }
    })
    .await;
    assert_eq!(result.unwrap().0, "ok");
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn unverified_or_silent_variants_cannot_replace_audio() {
    let urls = [
        "muted".into(),
        "bad".into(),
        "muted2".into(),
        "outside-budget".into(),
    ];
    let result = audible_variant(&urls, true, |url| async move {
        match url.as_str() {
            "bad" => None,
            "outside-budget" => Some(candidate(true)),
            _ => Some(candidate(false)),
        }
    })
    .await;
    assert!(result.is_none());
}
