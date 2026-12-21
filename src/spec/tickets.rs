//! Inline result relay, expiry, request limits and the private download fallback.
use super::Ticket;
use crate::{
    media::{item, now},
    regressions::{app, server},
    web,
};
use axum::{Json, Router, routing::post};
use reqwest::Method;
use serde_json::{Value, json};
use std::sync::{
    Arc, Mutex,
    atomic::{AtomicUsize, Ordering},
};

const TOKEN: &str = "known";
const VIDEO: &str = "video.mp4";
const PHOTO: &str = "photo.jpg";
const COVER: &str = "thumbnail.jpg";

fn ticket(video: bool, left: usize) -> Ticket {
    let mut media = item(&json!({"display_url":"https://x.fbcdn.net/p.jpg"}), "p").unwrap();
    media.url = "https://invalid.example/no-network".into();
    media.video = video;
    media.thumb = None;
    Ticket {
        item: media,
        left: Arc::new(AtomicUsize::new(left)),
    }
}

async fn fetch(video: bool, method: Method, name: &str, status: u16) {
    let a = app();
    let base = server(web::router(a.clone())).await;
    let t = ticket(video, 1);
    a.tickets.put(TOKEN.into(), t.clone(), 60);
    let head = method == Method::HEAD;
    let res = a
        .http
        .request(method, format!("{base}/inline/media/{TOKEN}/{name}"))
        .send()
        .await
        .unwrap();
    assert_eq!(res.status().as_u16(), status);
    if status == 200 {
        assert_eq!(
            res.headers()["content-type"],
            if name == VIDEO {
                "video/mp4"
            } else {
                "image/jpeg"
            }
        );
        assert_eq!(res.headers()["cache-control"], "private, no-store");
        assert_eq!(res.headers()["x-content-type-options"], "nosniff");
        let b = res.bytes().await.unwrap();
        if head {
            assert!(b.is_empty());
        } else {
            assert!(b.starts_with(&[255, 216]) && b.ends_with(&[255, 217]));
        }
    }
    let consumed = matches!(status, 200 | 502) && !head;
    assert_eq!(t.left.load(Ordering::Relaxed), usize::from(!consumed));
}
async_cases! {fetch;
    head_movie(true,Method::HEAD,VIDEO,200);
    head_photo(false,Method::HEAD,PHOTO,200);
    head_video_preview(true,Method::HEAD,COVER,200);
    head_photo_preview(false,Method::HEAD,COVER,200);
    head_wrong_media(true,Method::HEAD,PHOTO,404);
    preview_fallback_jpeg(true,Method::GET,COVER,200);
    fallback_photo_preview(false,Method::GET,COVER,200);
    photo_ticket_for_video(false,Method::GET,VIDEO,404);
    movie_ticket_for_picture(true,Method::GET,PHOTO,404);
    wrong_extension(true,Method::GET,"video.webm",404);
    mixed_case(false,Method::GET,"Photo.jpg",404);
    misplaced_path(true,Method::GET,"nested/video.mp4",404);
    encoded_separator(true,Method::GET,"video%2F.mp4",404);
    html_filename(false,Method::GET,"index.html",404);
    no_directory_listing(false,Method::GET,"",404);
    reject_put(true,Method::PUT,VIDEO,405);
    reject_delete(false,Method::DELETE,PHOTO,405);
    invalid_movie_origin(true,Method::GET,VIDEO,502);
    invalid_image_origin(false,Method::GET,PHOTO,502);
}

async fn expiry(token: &str, life: u64, remaining: usize, story_end: Option<u64>, status: u16) {
    let a = app();
    let base = server(web::router(a.clone())).await;
    let mut t = ticket(true, remaining);
    t.item.expires = story_end;
    a.tickets.put(TOKEN.into(), t, life);
    let url = format!("{base}/inline/media/{token}/{COVER}");
    assert_eq!(
        a.http.get(url).send().await.unwrap().status().as_u16(),
        status
    );
}
async_cases! {expiry;
    expired_relay(TOKEN,0,10,None,404);
    expired_story(TOKEN,30,10,Some(now()-1),404);
    story_at_expiry(TOKEN,30,10,Some(now()),404);
    active_story(TOKEN,30,1,Some(now()+60),200);
    budget_exhausted(TOKEN,30,0,None,410);
    expired_over_exhausted(TOKEN,0,0,None,404);
    wrong_token("kn0wn",30,20,None,404);
    token_is_case_sensitive("KNOWN",30,20,None,404);
}

#[tokio::test]
async fn previews_share_one_budget_across_requests() {
    let a = app();
    let base = server(web::router(a.clone())).await;
    a.tickets.put(TOKEN.into(), ticket(true, 2), 60);
    let url = format!("{base}/inline/media/{TOKEN}/{COVER}");
    for expected in [200, 200, 410] {
        assert_eq!(a.http.get(&url).send().await.unwrap().status(), expected);
    }
    assert_eq!(a.relays.available_permits(), 2);
}

#[tokio::test]
async fn a_busy_relay_does_not_charge_the_retry() {
    let a = app();
    let base = server(web::router(a.clone())).await;
    a.tickets.put(TOKEN.into(), ticket(false, 1), 60);
    let url = format!("{base}/inline/media/{TOKEN}/{COVER}");
    let permits = a.relays.acquire_many(2).await.unwrap();
    assert_eq!(a.http.get(&url).send().await.unwrap().status(), 503);
    drop(permits);
    assert_eq!(a.http.get(&url).send().await.unwrap().status(), 200);
}

async fn fallback(query: &str, offset: &str, source: Option<&str>) {
    let mut a = app();
    a.db.close().await;
    let calls = Arc::new(Mutex::new(Vec::new()));
    let sent = calls.clone();
    let tg = server(Router::new().route(
        "/answerInlineQuery",
        post(move |Json(v): Json<Value>| async move {
            sent.lock().unwrap().push(v);
            Json(json!({"ok":true,"result":true}))
        }),
    ))
    .await;
    Arc::get_mut(&mut a.0).unwrap().telegram = tg;
    a.inline_query(&json!({"from":{"id":7},"query":query,"offset":offset,"id":"abc"}))
        .await
        .unwrap();
    let calls = calls.lock().unwrap();
    assert_eq!(calls.len(), 1);
    let answer = &calls[0];
    assert_eq!(answer["inline_query_id"], "abc");
    assert_eq!(answer["results"], json!([]));
    assert_eq!(answer["is_personal"], true);
    assert_eq!(answer["cache_time"], 0);
    let token = answer["button"]["start_parameter"].as_str().unwrap();
    if let Some(expected) = source {
        assert_ne!(token, "inline_help");
        assert_eq!(
            a.pending.get(&format!("7:{token}")).as_deref(),
            Some(expected)
        );
        assert!(a.pending.get(&format!("8:{token}")).is_none());
        assert!(!answer.to_string().contains("igsh"));
    } else {
        assert_eq!(token, "inline_help");
    }
}
async_cases! {fallback;
    empty_query("","",None);
    incomplete_query("https://instagram.com/reel/","",None);
    plain_text("Instagram","",None);
    unrelated_link("https://example.org/p/1","",None);
    unsupported_pagination("https://instagram.com/p/X","next",None);
    multiple_selections("https://instagram.com/p/A https://instagram.com/p/B","",None);
    mixed_links("https://example.org/ https://instagram.com/p/B","",None);
    normalized_private_link("https://m.instagram.com/reels/X/?igsh=abc","",Some("https://www.instagram.com/reel/X/"));
    story_private_link("https://instagram.com/stories/Me/5","",Some("https://www.instagram.com/stories/me/5/"));
    one_unique_item("https://instagram.com/p/X https://www.instagram.com/p/X","",Some("https://www.instagram.com/p/X/"));
}
