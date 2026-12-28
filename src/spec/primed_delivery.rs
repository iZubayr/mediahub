use super::*;
use axum::{Json, Router, body::Bytes, http::HeaderMap, routing::post};
use std::sync::Mutex;

async fn delivery_attempts(code: u16, stream_first: bool, expect: &[&str]) {
    let calls = Arc::new(Mutex::new(Vec::new()));
    let capture = calls.clone();
    let base = crate::regressions::server(Router::new().route(
        "/bot7878:fixture/sendVideo",
        post(move |headers: HeaderMap, data: Bytes| async move {
            let is_form = headers["content-type"]
                .to_str()
                .unwrap()
                .starts_with("multipart/");
            let mut calls = capture.lock().unwrap();
            if is_form {
                assert_eq!(
                    String::from_utf8_lossy(&data)
                        .matches("fixture-mp4-bytes")
                        .count(),
                    1
                );
                calls.push("multipart");
            } else {
                let body: Value = serde_json::from_slice(&data).unwrap();
                assert_eq!(body["video"], "https://edge.cdninstagram.com/video.mp4");
                calls.push("url");
                if code == 0 {
                    return Json(json!({"ok": true}));
                }
                if code != 200 {
                    return Json(json!({"ok":false,"error_code":code}));
                }
            }
            Json(json!({"ok":true,"result":{"video":{"file_id":"saved"}}}))
        }),
    ))
    .await;
    let mut app = crate::regressions::app();
    let inner = Arc::get_mut(&mut app.0).unwrap();
    inner.cfg.file_ttl = 0;
    inner.cfg.stream_first = stream_first;
    inner.cfg.telegram_base = base;
    inner.telegram = format!("{}/bot{}", inner.cfg.telegram_base, inner.cfg.token);
    inner.telegram_http = crate::state::bot_client(&inner.cfg).unwrap();
    let source = Source::post("reel", "B7").unwrap();
    let mut clip = item(
        &json!({"video_url":"https://edge.cdninstagram.com/video.mp4","id":"B7"}),
        "reel",
    )
    .unwrap();
    clip.dimensions = Some((720, 1280));
    clip.mp4_bytes = Some(17);
    let media = Resolved {
        items: vec![clip],
        session: false,
        metadata_hit: false,
    };
    let delivery = Delivery {
        source: &source,
        media: &media,
        caption: "",
        started: Instant::now(),
        received: None,
        ready: Duration::ZERO,
    };
    let job = Job {
        id: uuid::Uuid::new_v4(),
        chat: 42,
        user: 42,
        status: 0,
        source: source.link(),
        audio: false,
        interrupted: false,
        claim: None,
    };
    for _ in 0..2 {
        let result = app
            .upload(
                &job,
                &delivery,
                0,
                Some(Transfer::Stream(Box::new(crate::mp4::Primed::fixture()))),
            )
            .await;
        assert_eq!(result.is_ok(), matches!(code, 200 | 400));
    }
    assert_eq!(*calls.lock().unwrap(), expect);
}

async_cases! { delivery_attempts;
    stream_first_reuses_each_open_body_once(200, true, &["multipart", "multipart"]);
    url_first_when_stream_first_is_disabled(200, false, &["url", "url"]);
    explicit_rejection_replays_bytes_and_remembers_exact_url(400, false, &["url","multipart","multipart"]);
    ambiguous_result_never_uploads_again(0, false, &["url", "url"]);
    no_fallback_after_server_error(502, false, &["url", "url"]);
    no_fallback_after_rate_limit(429, false, &["url", "url"]);
    no_fallback_after_forbidden(403, false, &["url", "url"]);
}
