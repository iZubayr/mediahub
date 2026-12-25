//! The mock endpoint receives real requests. No Instagram session or real URL is used.
use super::{api, can_retry, instagram_story, native_post};
use crate::{
    media::{
        Problem::{self, *},
        Source, now,
    },
    regressions::server,
    state::client,
};
use axum::{
    Json, Router,
    http::{HeaderMap, StatusCode},
    routing::get,
};
use serde_json::{Value, json};

const COOKIE: &str = "sessionid=fixture";

async fn request(status: u16, data: Value, logged_in: bool, expected: Option<Problem>) {
    let base = server(Router::new().route(
        "/media",
        get(move |headers: HeaderMap| async move {
            assert_eq!(
                headers.get("cookie").map(|v| v.to_str().unwrap()),
                logged_in.then_some(COOKIE)
            );
            assert_eq!(headers["x-requested-with"], "XMLHttpRequest");
            assert_eq!(headers["referer"], "https://www.instagram.com/");
            (StatusCode::from_u16(status).unwrap(), Json(data))
        }),
    ))
    .await;
    let result = api(
        &client().unwrap(),
        &base,
        "media",
        logged_in.then_some(COOKIE),
    )
    .await;
    if let Some(reason) = expected {
        assert_eq!(result, Err(reason));
    } else {
        assert_eq!(result.unwrap()["id"], "entry");
    }
}

async_cases! { request;
    public_request_without_credentials(200,json!({"id":"entry"}),false,None);
    authenticated_request_scoped_to_api(200,json!({"id":"entry"}),true,None);
    anonymous_redirect(302,Value::Null,false,Some(Login));
    authenticated_redirect(302,Value::Null,true,Some(Session));
    unauthorized_anonymous(401,json!({"message":"unauthorized"}),false,Some(Login));
    unauthorized_with_cookie(401,json!({"message":"login_required"}),true,Some(Session));
    forbidden_anonymous(403,json!({}),false,Some(Login));
    forbidden_with_cookie(403,json!({}),true,Some(Session));
    forbidden_age_prompt(403,json!({"message":"verify your age"}),false,Some(Age));
    forbidden_rate_limit_is_not_a_login(403,json!({"error_type":"feedback_required"}),false,Some(Limited));
    throttle_does_not_invalidate_cookie_on_403(403,json!({"message":"please wait a few minutes"}),true,Some(Limited));
    explicit_private_response_overrides_generic_forbidden(403,json!({"message":"private account"}),false,Some(Private));
    authenticated_audience_restriction(403,json!({"message":"isn't available to everyone"}),true,Some(Audience));
    missing_post(404,json!({"message":"login required"}),false,Some(Missing));
    missing_does_not_invalidate_session(404,json!({}),true,Some(Missing));
    throttle_over_login(429,json!({"message":"login_required"}),false,Some(Limited));
    throttle_does_not_invalidate_session(429,Value::Null,true,Some(Limited));
    malformed_ok(200,Value::Null,false,Some(Unavailable));
    fail_embedded_login(200,json!({"status":"fail","message":"login_required"}),false,Some(Login));
    failed_authentication(200,json!({"status":"fail","message":"login_required"}),true,Some(Session));
    fail_embedded_throttle(200,json!({"status":"fail","error_type":"feedback_required"}),false,Some(Limited));
    fail_embedded_private(200,json!({"status":"fail","message":"private account"}),true,Some(Private));
    fail_embedded_age_challenge(200,json!({"status":"fail","challenge":"age_gate"}),true,Some(Age));
    fail_unknown_message(200,json!({"status":"fail","message":"unknown response"}),false,Some(Unavailable));
    bad_request_not_session_expired(400,json!({"message":"unknown"}),true,Some(Unavailable));
    gateway_timeout(504,json!({"message":"upstream timed out"}),false,Some(Timeout));
    upstream_unavailable(503,json!({"status":"fail"}),false,Some(Unavailable));
}

fn retry(story: bool, reason: Problem, permitted: bool) {
    assert!(!can_retry(story, false, reason));
    assert_eq!(can_retry(story, true, reason), permitted);
}
cases! {retry;
    post_login_opt_in(false,Login,true);
    post_age_opt_in(false,Age,true);
    post_audience_opt_in(false,Audience,true);
    post_private_never_retried(false,Private,false);
    post_throttle_not_retried(false,Limited,false);
    post_unavailable_stays_anonymous(false,Unavailable,false);
    post_missing_stays_anonymous(false,Missing,false);
    post_timeout_stays_anonymous(false,Timeout,false);
    post_internal_error_not_auth(false,Tool,false);
    post_limit_is_final(false,Size,false);
    story_login_opt_in(true,Login,true);
    story_provider_fallback(true,StoryProvider,true);
    story_unavailable_opt_in(true,Unavailable,true);
    story_missing_opt_in(true,Missing,true);
    story_expired_opt_in(true,Expired,true);
    story_private_is_final(true,Private,false);
    story_session_not_retried(true,Session,false);
    story_throttle_not_retried(true,Limited,false);
    story_invalid_not_retried(true,Invalid,false);
}

async fn post_lookup(patch: Value, session: bool, expected: Option<Problem>) {
    let mut data = json!({"pk":123,"code":"B7","video_url":"https://v.fbcdn.net/v.mp4"});
    data.as_object_mut()
        .unwrap()
        .extend(patch.as_object().unwrap().clone());
    let base = server(Router::new().route(
        "/media/123/info/",
        get(async move || Json(json!({"items":[data]}))),
    ))
    .await;
    let src = Source::post("reel", "B7").unwrap();
    let result = native_post(&client().unwrap(), &base, &src, session.then_some(COOKIE)).await;
    if let Some(reason) = expected {
        assert_eq!(result.err(), Some(reason));
    } else {
        let items = result.unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].identity, "123");
        assert!(items[0].video);
    }
}
async_cases! { post_lookup;
    anonymous_native_post(json!({}),false,None);
    public_session_result(json!({"user":{"is_private":false}}),true,None);
    anonymous_wrong_item(json!({"pk":124}),false,Some(Missing));
    authenticated_wrong_item(json!({"pk":"124_55","user":{"is_private":false}}),true,Some(Missing));
    authenticated_missing_visibility(json!({}),true,Some(Private));
    authenticated_missing_user_flag(json!({"user":{"username":"author"}}),true,Some(Private));
    authenticated_non_boolean_visibility(json!({"user":{"is_private":"false"}}),true,Some(Private));
    denied_private_user(json!({"user":{"is_private":true}}),false,Some(Private));
    mismatched_name(json!({"code":"C8"}),false,Some(Missing));
    empty_native_media(json!({"video_url":null}),false,Some(Missing));
}

async fn stories(profile: Value, reel: Value, session: bool, expected: Option<Problem>) {
    let base = server(
        Router::new()
            .route(
                "/users/web_profile_info/",
                get(async move || Json(json!({"data":{"user":profile}}))),
            )
            .route(
                "/feed/reels_media/",
                get(async move || Json(json!({"reels":{"55":reel}}))),
            ),
    )
    .await;
    let src = Source::parse("https://instagram.com/stories/owner/").unwrap();
    let result = instagram_story(&client().unwrap(), &base, &src, session.then_some(COOKIE)).await;
    if let Some(reason) = expected {
        assert_eq!(result.err(), Some(reason));
    } else {
        let items = result.unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].identity, "42");
    }
}

fn public() -> Value {
    json!({"username":"owner","is_private":false,"pk":55})
}
fn slides() -> Value {
    json!([{"pk":"42_55","taken_at":now(),"display_url":"https://x.fbcdn.net/i.jpg"}])
}

async_cases! { stories;
    absent_account(Value::Null,Value::Null,false,Some(Missing));
    username_mismatch(json!({"username":"other","is_private":false,"pk":55}),Value::Null,false,Some(Missing));
    unknown_visibility(json!({"username":"owner","pk":55}),Value::Null,false,Some(Private));
    private_account_even_for_admin(json!({"username":"owner","is_private":true,"pk":55}),Value::Null,true,Some(Private));
    invalid_owner_id(json!({"username":"owner","is_private":false,"pk":"invalid"}),Value::Null,false,Some(Missing));
    anonymous_feed_unavailable(public(),Value::Null,false,Some(Login));
    authenticated_no_story(public(),Value::Null,true,Some(Expired));
    empty_feed(public(),json!({"items":[]}),false,Some(Expired));
    fill_missing_user_from_profile(public(),json!({"items":slides()}),false,None);
    profile_provides_known_visibility(public(),json!({"user":{"username":"Owner"},"items":slides()}),false,None);
    mismatched_reel_author(public(),json!({"user":{"username":"unknown"},"items":slides()}),false,Some(Missing));
    feed_now_private(public(),json!({"user":{"username":"owner","is_private":true},"items":slides()}),true,Some(Private));
}
