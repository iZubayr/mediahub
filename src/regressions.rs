use crate::{
    App,
    config::Config,
    extract::bounded,
    media::*,
    state::client,
    telegram::{escape, stream},
    web,
};
use axum::{
    Json, Router,
    body::Bytes,
    routing::{get, post},
};
use futures_util::TryStreamExt;
use serde_json::json;

pub(crate) async fn server(router: Router) -> String {
    let socket = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", socket.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(socket, router).await.unwrap() });
    base
}
pub(crate) fn app() -> App {
    let pool = sqlx::postgres::PgPoolOptions::new()
        .connect_lazy("postgres://localhost/unused")
        .unwrap();
    App::new(
        Config::read().unwrap(),
        pool,
        client().unwrap(),
        "http://localhost:0".into(),
        "bot".into(),
    )
}

#[test]
fn extractor_versions_match_the_installed_worker() {
    let [year, month, day] = crate::MIN_YT_DLP;
    let version = format!("{year}.{month:02}.{day:02}");
    let manifest = include_str!("../requirements-worker.txt");
    let package = manifest.lines().find(|s| s.starts_with("yt-dlp[")).unwrap();
    assert_eq!(package.split_once("==").unwrap().1, version);
}

#[test]
fn cli_requires_a_complete_compatible_release_date() {
    let supported = |s| crate::yt_dlp_release(s).is_some_and(|v| v >= crate::MIN_YT_DLP);
    for s in [
        "",
        "2027",
        "2026.12",
        "2027.bad.12",
        "2026.08.19",
        "2026.12.11",
    ] {
        assert!(!supported(s), "{s}");
    }
    for s in ["2026.12.12", "2026.12.12.123456", "2027.01.01"] {
        assert!(supported(s), "{s}");
    }
}

#[test]
fn multiple_links_preserve_order_and_deduplicate_normalized_posts() {
    let found = links(
        "First https://www.instagram.com/reels/Ab12/?utm_source=test, then https://instagram.com/reel/Ab12/ and https://instagram.com/p/Xy_9/.",
    );
    assert_eq!(found.len(), 2);
    assert_eq!(
        found[0].as_ref().unwrap().link(),
        "https://www.instagram.com/reel/Ab12/"
    );
    assert_eq!(
        found[1].as_ref().unwrap().link(),
        "https://www.instagram.com/p/Xy_9/"
    );
}

#[test]
fn invalid_links_do_not_hide_valid_links_in_the_same_message() {
    let found =
        links("https://instagram.com.evil.test/reel/Ab12/ https://instagram.com/reel/Good1/");
    assert_eq!(found.len(), 2);
    assert!(matches!(found[0], Err(Problem::Invalid)));
    assert_eq!(found[1].as_ref().unwrap().code, "Good1");
}

#[test]
fn update_routing_keeps_chat_order_and_separates_inline_users() {
    use crate::db::route;
    assert_eq!(
        route(&json!({"message":{"chat":{"id":-123}}})),
        Some(("chat:-123".into(), Some(-123)))
    );
    assert_eq!(
        route(&json!({"callback_query":{"from":{"id":42},"message":{"chat":{"id":-123}}}})),
        Some(("chat:-123".into(), Some(-123)))
    );
    assert_eq!(
        route(&json!({"inline_query":{"from":{"id":42}}})),
        Some(("user:42".into(), None))
    );
    assert_eq!(route(&json!({"message":{"chat":{"id":"42"}}})), None);
}
#[test]
fn provider_rejects_wrong_profile_closed_and_expired() {
    let s = Source::parse("https://instagram.com/stories/Alex/12/").unwrap();
    let mut data = json!({"user_info":{"username":"alex","is_private":false},"stories":[
        {"id":"12_99","media_type":"video","source":"https://cdn.storysaver.org/test.mp4","taken_at_raw":"1700000000"},
        {"id":"12_99","media_type":"image","source":"https://cdn.storysaver.org/other.jpg","taken_at_raw":"1700000000"}]});
    let items = story_items(&data, &s, 1700000050).unwrap();
    assert_eq!(items.len(), 1);
    assert!(items[0].video);
    assert_eq!(items[0].expires, Some(1700086400));
    assert!(matches!(
        story_items(&data, &s, 1700086400),
        Err(Problem::Expired)
    ));
    data["user_info"]["is_private"] = json!(true);
    assert!(matches!(
        story_items(&data, &s, 1700000050),
        Err(Problem::Private)
    ));
    data["user_info"] = json!({"username":"alex2","is_private":false});
    assert!(story_items(&data, &s, 1700000050).is_err())
}

#[test]
fn insnoop_public_stories_require_matching_account_and_valid_expiry() {
    let s = Source::parse("https://instagram.com/stories/Alex/12/").unwrap();
    let info = json!({"username":"alex","is_private":false});
    let stories = json!([
        {"id":"12","media_type":1,"image_url":"https://p-w.insnoop.com/test","taken_at":1700000000000_i64},
        {"id":"13","media_type":2,"video_url":"https://x.fbcdn.net/test","taken_at":1700000000000_i64}
    ]);
    let result = insnoop_items(&info, &stories, &s, 1700000010).unwrap();
    assert_eq!(result.len(), 1);
    assert_eq!(result[0].identity, "12");
    assert!(matches!(
        insnoop_items(&info, &stories, &s, 1700086400),
        Err(Problem::Expired)
    ));
    assert!(
        insnoop_items(
            &json!({"username":"other","is_private":false}),
            &stories,
            &s,
            1700000010
        )
        .is_err()
    );
    assert!(
        insnoop_items(
            &json!({"username":"alex","is_private":true}),
            &stories,
            &s,
            1700000010
        )
        .is_err()
    );
    let bad = json!([{"id":"12","media_type":1,"image_url":"https://p-w.insnoop.com.evil.test/test","taken_at":1700000000000_i64}]);
    assert!(insnoop_items(&info, &bad, &s, 1700000010).is_err());
}
#[test]
fn story_explicit_expiry_is_stricter_than_24_hours() {
    let s = Source::parse("https://instagram.com/stories/alex/").unwrap();
    let data = json!({"user":{"username":"alex","is_private":false},"items":[
        {"id":1,"taken_at":1700000000,"expiring_at":1700000001,"display_url":"https://x.cdninstagram.com/a"},
        {"id":2,"taken_at":1700000000,"audience":"besties","display_url":"https://x.cdninstagram.com/b"},
        {"id":3,"taken_at":1700000000,"display_url":"https://x.cdninstagram.com/c"}]});
    let items = story_items(&data, &s, 1700000002).unwrap();
    assert_eq!(items.len(), 1);
    assert_eq!(items[0].identity, "3")
}
#[test]
fn unsafe_hosts_and_session_injection_are_refused() {
    for value in [
        "https://instagram.com@127.0.0.1/",
        "http://x.fbcdn.net/img",
        "https://x.fbcdn.net:8443/img",
        "https://evil-cdninstagram.com",
        "https://cdninstagram.com.evil.net/v.mp4",
        "https://evil@cdninstagram.com/",
    ] {
        assert!(!cdn(value))
    }
    for value in [
        "# ignored",
        "other.net\tTRUE\t/\tTRUE\t0\tsessionid\tvalue",
        ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tvalue;malformed",
    ] {
        assert!(crate::extract::cookies(value, 123).is_err())
    }
}
#[test]
fn mixed_album_preserves_order_and_never_uses_video_cover() {
    let s = Source::parse("https://instagram.com/p/A/").unwrap();
    let mut data = json!({"entries":[
        {"id":"AA","thumbnail":"https://x.fbcdn.net/a.jpg","formats":[]},
        {"id":"BB","thumbnail":"https://x.fbcdn.net/b.jpg","duration":10,"formats":[{"ext":"mp4","url":"https://x.fbcdn.net/b.mp4"}]}]});
    let items = post_items(&data, &s).unwrap();
    assert_eq!(items[0].kind(), "photo");
    assert_eq!(items[1].kind(), "video");
    data["entries"][1]["formats"] = json!([]);
    assert!(post_items(&data, &s).is_err())
}
#[test]
fn known_reel_id_and_user_prefix() {
    let s = Source::parse("https://www.instagram.com/person/reel/B7/?igsh=xyz").unwrap();
    assert_eq!(s.pk(), Some(123));
    assert_eq!(s.link(), "https://www.instagram.com/reel/B7/");
    assert_ne!(s.pk(), Source::post("reel", "b7").unwrap().pk());
}

#[test]
fn share_link_is_accepted_only_on_instagram() {
    let s = Source::parse("https://www.instagram.com/share/DzqXxpuAx").unwrap();
    assert_eq!(s.kind, "share");
    assert_eq!(s.code, "DzqXxpuAx");
    assert!(Source::parse("https://instagram.com.evil.test/share/DzqXxpuAx").is_err());
    assert!(Source::parse("https://www.instagram.com/share/DzqXxpuAx/extra").is_err());
}
#[test]
fn access_errors_are_distinct() {
    for (text, expected) in [
        ("This account is private", Problem::Private),
        ("Sign in to confirm your age", Problem::Age),
        ("HTTP 429", Problem::Limited),
        (
            "Requested content is not available, rate-limit reached or login required.",
            Problem::Unavailable,
        ),
        (
            "HTTP Error 429: Too Many Requests. Requested content is not available, rate-limit reached or login required.",
            Problem::Limited,
        ),
        (
            "This content isn't available to everyone: It can't be seen by certain audiences.",
            Problem::Audience,
        ),
        ("No video formats found", Problem::Missing),
        ("connection timed out", Problem::Timeout),
        ("login_required", Problem::Login),
    ] {
        assert_eq!(classify(text), expected)
    }
}
#[tokio::test]
async fn silent_video_remains_available_when_audio_recovery_fails() {
    let mut app = app();
    std::sync::Arc::get_mut(&mut app.0).unwrap().cfg.recovery = false;
    let source = Source::post("reel", "B7").unwrap();
    let mut items = post_items(
        &json!({"video_url":"https://a.cdninstagram.com/video.mp4","has_audio":false}),
        &source,
    )
    .unwrap();
    // Skip the network probe so this test uses only the extractor's available metadata.
    items[0].url = "offline".into();
    app.inspect_post_videos(&source, &mut items).await;
    assert!(items[0].video);
    assert_eq!(items[0].audible, Some(false));
}
#[test]
fn callback_scope_and_caption_escaping() {
    let s = Source::parse("https://instagram.com/stories/user/123/").unwrap();
    assert!(crate::audio::buttons(&s, 0, true).is_null());
    assert_eq!(escape("A&B <name>"), "A&amp;B &lt;name&gt;");
    let cfg = Config::read().unwrap();
    assert!(cfg.private_admin(43, 43));
    assert!(!cfg.private_admin(43, -100000));
    assert!(!cfg.private_admin(42, 42));
    assert!(!cfg.restricted && !cfg.story_session)
}
#[tokio::test]
async fn malformed_webhooks_never_hit_database() {
    let a = app();
    let base = server(web::router(a.clone())).await;
    let post = || {
        a.http
            .post(format!("{base}/telegram/webhook"))
            .header("x-telegram-bot-api-secret-token", &a.cfg.secret)
    };
    assert_eq!(post().body("{").send().await.unwrap().status(), 400);
    assert_eq!(
        post()
            .json(&json!({"update_id":1}))
            .send()
            .await
            .unwrap()
            .status(),
        400
    );
    assert_eq!(
        post()
            .body(vec![0; a.cfg.body + 1])
            .send()
            .await
            .unwrap()
            .status(),
        413
    );
    assert_eq!(
        a.http
            .get(format!("{base}/inline/media/forged/video.mp4"))
            .send()
            .await
            .unwrap()
            .status(),
        404
    );
    assert_eq!(
        a.http
            .get(format!("{base}/live"))
            .send()
            .await
            .unwrap()
            .status(),
        200
    );
}
#[tokio::test]
async fn streaming_cap_applies_even_without_metadata() {
    let origin = server(Router::new().route("/", get(async || "abcdefgh"))).await;
    let c = client().unwrap();
    let res = || c.get(&origin).send();
    assert!(matches!(
        bounded(res().await.unwrap(), 7).await,
        Err(Problem::Size)
    ));
    assert!(
        stream(res().await.unwrap(), 7)
            .try_collect::<Vec<_>>()
            .await
            .is_err()
    );
    let b = stream(res().await.unwrap(), 8)
        .try_collect::<Vec<_>>()
        .await
        .unwrap();
    assert_eq!(b.concat(), b"abcdefgh");
}
#[tokio::test]
async fn multipart_relay_delivers_bytes_and_metadata() {
    use reqwest::{Body, multipart::Part};
    let origin = server(Router::new().route("/", get(async || "MEDIA-CONTENT"))).await;
    let telegram = server(Router::new().route(
        "/sendVideo",
        post(async |body: Bytes| {
            let raw = String::from_utf8_lossy(&body);
            assert!(
                raw.contains("MEDIA-CONTENT")
                    && raw.contains("name=\"video\"")
                    && raw.contains("name=\"chat_id\"")
            );
            Json(json!({"ok":true,"result":{"video":{"file_id":"received"}}}))
        }),
    ))
    .await;
    let mut a = app();
    std::sync::Arc::get_mut(&mut a.0).unwrap().telegram = telegram;
    let response = a.http.get(&origin).send().await.unwrap();
    let part = Part::stream(Body::wrap_stream(stream(response, 128))).file_name("video.mp4");
    let v = a
        .multipart("sendVideo", "video", part, &json!({"chat_id":42}))
        .await
        .unwrap();
    assert_eq!(v["video"]["file_id"], "received");
}

#[test]
fn startup_does_not_print_unknown_database_url_values() {
    use std::io::{Read, Seek};
    use tracing_subscriber::prelude::*;
    let mut output = tempfile::tempfile().unwrap();
    let logs = tracing_subscriber::registry()
        .with(crate::log_targets())
        .with(
            tracing_subscriber::fmt::layer()
                .with_writer(std::sync::Mutex::new(output.try_clone().unwrap())),
        );
    tracing::subscriber::with_default(logs, || {
        // Parse only. No connection, real host, credentials or environment input.
        let parsed = "postgres://fixture:fixture@127.0.0.1/fixture?unused_option=sentinel_value"
            .parse::<sqlx::postgres::PgConnectOptions>();
        assert!(parsed.is_ok());
        tracing::info!("startup-marker");
    });
    output.rewind().unwrap();
    let mut text = String::new();
    output.read_to_string(&mut text).unwrap();
    assert!(text.contains("startup-marker"));
    assert!(!text.contains("sentinel_value"));
}
