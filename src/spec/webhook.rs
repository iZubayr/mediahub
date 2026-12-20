//! Requests rejected here must never reach PostgreSQL.
use crate::{
    db::route,
    regressions::{app, server},
    web,
};
use reqwest::Method;
use serde_json::{Value, json};
use std::sync::Arc;

const SECRET: &str = "x-telegram-bot-api-secret-token";
const HOOK: &str = "/telegram/webhook";
const BODY: &str = r#"{"update_id":1,"message":{"chat":{"id":42}}}"#;

async fn request(method: Method, path: &str, token: Option<&str>, body: &str, expected: u16) {
    let mut a = app();
    Arc::get_mut(&mut a.0).unwrap().cfg.body = 4096;
    a.db.close().await;
    let base = server(web::router(a.clone())).await;
    let mut req = a
        .http
        .request(method, format!("{base}{path}"))
        .body(body.to_owned());
    if let Some(value) = token {
        req = req.header(
            SECRET,
            if value == "valid" {
                &a.cfg.secret
            } else {
                value
            },
        );
    }
    let r = req.send().await.unwrap();
    assert_eq!(r.status().as_u16(), expected);
    let text = r.text().await.unwrap();
    assert!(!text.contains(&a.cfg.secret));
    assert!(!text.contains("postgres://"));
}

async fn bad(body: &str) {
    request(Method::POST, HOOK, Some("valid"), body, 400).await;
}
async_cases! { bad;
    no_body("");
    incomplete_json("{");
    extra_json(r#"{"update_id":1}{}"#);
    non_json("update_id=2");
    array_payload(r#"[{"update_id":1}]"#);
    null_payload("null");
    missing_update_id(r#"{"message":{"chat":{"id":42}}}"#);
    negative_id(r#"{"update_id":-1,"message":{"chat":{"id":42}}}"#);
    id_overflow(r#"{"update_id":9223372036854775808,"message":{"chat":{"id":42}}}"#);
    string_id(r#"{"update_id":"1","message":{"chat":{"id":42}}}"#);
    float_id(r#"{"update_id":1.5,"message":{"chat":{"id":42}}}"#);
    bool_id(r#"{"update_id":true,"message":{"chat":{"id":42}}}"#);
    chat_id_as_string(r#"{"update_id":2,"message":{"chat":{"id":"42"}}}"#);
    invalid_message(r#"{"update_id":2,"message":"hello"}"#);
    chat_object_missing(r#"{"update_id":2,"message":{"from":{"id":42}}}"#);
    anonymous_inline(r#"{"update_id":2,"inline_query":{"id":4}}"#);
    unrouteable_callback(r#"{"update_id":1,"callback_query":{"data":"admin:stats"}}"#);
    unsupported_update(r#"{"update_id":1,"edited_message":{"chat":{"id":1}}}"#);
    exactly_at_limit(&"x".repeat(4096));
}
async_cases! { request;
    no_header(Method::POST,HOOK,None,BODY,403);
    empty_header(Method::POST,HOOK,Some(""),BODY,403);
    wrong_secret(Method::POST,HOOK,Some("fixture-secret-12346"),BODY,403);
    truncated_secret(Method::POST,HOOK,Some("fixture-secret"),BODY,403);
    secret_case_sensitive(Method::POST,HOOK,Some("Fixture-secret-12345"),BODY,403);
    reject_before_json_decoding(Method::POST,HOOK,None,"{",403);
    secret_in_query_not_header(Method::POST,"/telegram/webhook?secret_token=fixture-secret-12345",None,BODY,403);
    over_limit(Method::POST,HOOK,Some("valid"),&" ".repeat(4097),413);
    rejects_get(Method::GET,HOOK,Some("valid"),"",405);
    rejects_put(Method::PUT,HOOK,Some("valid"),BODY,405);
    no_trailing_slash(Method::POST,"/telegram/webhook/",Some("valid"),BODY,404);
    database_outage_requests_redelivery(Method::POST,HOOK,Some("valid"),BODY,503);
    liveness_independent_of_database(Method::GET,"/live",None,"",200);
    readiness_includes_database(Method::GET,"/health",None,"",503);
    health_cannot_receive_update(Method::POST,"/health",Some("valid"),BODY,405);
    inline_cannot_receive_update(Method::POST,"/inline/media/abc/photo.jpg",Some("valid"),BODY,405);
    old_polling_route_removed(Method::GET,"/getUpdates",None,"",404);
}

fn ordering(data: Value, key: &str, chat: Option<i64>) {
    assert_eq!(route(&data), Some((key.to_owned(), chat)));
}
cases! { ordering;
    private_message(json!({"message":{"from":{"id":42},"chat":{"id":42}}}),"chat:42",Some(42));
    supergroup_message(json!({"message":{"from":{"id":42},"chat":{"id":-1001234567890_i64}}}),"chat:-1001234567890",Some(-1001234567890));
    callback_before_message(json!({"callback_query":{"from":{"id":1},"message":{"chat":{"id":-99}}}}),"chat:-99",Some(-99));
    inaccessible_callback(json!({"callback_query":{"from":{"id":2},"message":{"date":0,"chat":{"id":9}}}}),"chat:9",Some(9));
    callback_without_chat(json!({"callback_query":{"from":{"id":22},"inline_message_id":"a"}}),"user:22",None);
    inline_query_not_query_id(json!({"inline_query":{"id":"44","from":{"id":32}}}),"user:32",None);
    membership_event(json!({"my_chat_member":{"from":{"id":86},"chat":{"id":-99}}}),"user:86",None);
    media_caption(json!({"message":{"caption":"hi","photo":[],"chat":{"id":44}}}),"chat:44",Some(44));
    link_preview(json!({"message":{"link_preview_options":{"is_disabled":true},"chat":{"id":9}}}),"chat:9",Some(9));
}
