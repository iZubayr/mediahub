//! Delivery decisions and API responses. Use synthetic HTTP messages, not a bot token.
use super::{Rejected, answer, can_send_url, escape, id_of};
use crate::media::{Source, item};
use axum::http::Response;
use serde_json::{Value, json};

fn extract(kind: &str, message: Value, want: Option<&str>) {
    assert_eq!(id_of(&message, kind).as_deref(), want);
}
cases! {extract;
    telegram_video("video",json!({"video":{"file_id":"video1","file_unique_id":"unique"}}),Some("video1"));
    largest_photo("photo",json!({"photo":[{"file_id":"thumb"},{"file_id":"original"}]}),Some("original"));
    telegram_audio("audio",json!({"audio":{"file_id":"song"}}),Some("song"));
    telegram_document("document",json!({"document":{"file_id":"doc"}}),Some("doc"));
    single_photo("photo",json!({"photo":[{"file_id":"p"}]}),Some("p"));
    empty_photo_list("photo",json!({"photo":[]}),None);
    malformed_photo("photo",json!({"photo":{"file_id":"wrong"}}),None);
    no_confirmed_full_size("photo",json!({"photo":[{"file_id":"thumb"},{}]}),None);
    unavailable_audio("audio",json!({"video":{"file_id":"clip"}}),None);
    no_file("video",json!({"message_id":1}),None);
    unique_id_not_reusable("video",json!({"video":{"file_unique_id":"u"}}),None);
    numeric_id("audio",json!({"audio":{"file_id":41}}),None);
    blank_id("document",json!({"document":{"file_id":""}}),None);
    space_id("video",json!({"video":{"file_id":"  "}}),None);
    failed_call("video",Value::Null,None);
}

fn safe_html(text: &str, want: &str) {
    assert_eq!(escape(text), want);
}
cases! {safe_html;
    keep_unicode("🎵 O‘zbekiston","🎵 O‘zbekiston");
    angle_brackets("<b>hi</b>","&lt;b&gt;hi&lt;/b&gt;");
    ampersand("R&B","R&amp;B");
    attribute_quotes("\"name\"","&quot;name&quot;");
    literal_entities("&lt;","&amp;lt;");
    link_in_recording("<a href=\"x&y\">","&lt;a href=&quot;x&amp;y&quot;&gt;");
    caption_blank_line("A\n\nB","A\n\nB");
}

const ORIGIN: &str = "https://video.fbcdn.net/v.mp4";
fn url_choice(origin: &str, kind: &str, bytes: Option<u64>, limit: u64, accepted: bool) {
    let s = Source::post(kind, "clip").unwrap();
    let mut it = item(&json!({"video_url":ORIGIN}), kind).unwrap();
    it.url = origin.into();
    it.mp4_bytes = bytes;
    it.dimensions = Some((720, 1280));
    assert_eq!(can_send_url(&it, &s, false, limit), accepted);
    assert!(!can_send_url(&it, &s, true, limit));
}
cases! {url_choice;
    direct_small_tv(ORIGIN,"tv",Some(1000),1000,true);
    decimal_twenty_mb(ORIGIN,"p",Some(20_000_000),50<<20,true);
    decimal_not_binary(ORIGIN,"reel",Some(20<<20),50<<20,false);
    over_chat_limit(ORIGIN,"tv",Some(1001),1000,false);
    empty_file(ORIGIN,"p",Some(0),50<<20,false);
    unverified_length(ORIGIN,"p",None,50<<20,false);
    untrusted_origin("https://example.org/v","p",Some(555),999,false);
    no_http("http://x.fbcdn.net/v","p",Some(555),999,false);
    storysaver_is_relay_only("https://cdn.storysaver.org/x","reel",Some(777),900,false);
    insnoop_is_relay_only("https://p-w.insnoop.com/x","reel",Some(777),900,false);
    mixed_case_storysaver("https://CDN.STORYSAVER.ORG/x","reel",Some(777),900,false);
    mixed_case_insnoop("https://P-W.InSnoop.com/x","p",Some(777),900,false);
    explicit_port_insnoop("https://p-w.insnoop.com:443/x","p",Some(777),900,false);
    instagram_cdn("https://edge.cdninstagram.com/v","reel",Some(123),999,true);
}

async fn accepted(body: Value, result: Value) {
    let r = Response::new(body.to_string());
    assert_eq!(answer(r.into()).await.unwrap(), result);
}
async_cases! { accepted;
    return_message(json!({"ok":true,"result":{"message_id":123}}),json!({"message_id":123}));
    return_confirmation(json!({"ok":true,"result":true}),json!(true));
    return_member(json!({"ok":true,"result":{"status":"member"}}),json!({"status":"member"}));
    return_photo_list(json!({"ok":true,"result":[]}),json!([]));
}

async fn rejected(status: u16, body: &str, want: Option<(u16, u64)>) {
    let r = Response::builder()
        .status(status)
        .body(body.to_owned())
        .unwrap();
    let err = answer(r.into()).await.unwrap_err();
    assert!(!format!("{err:#}").contains("secret"));
    assert_eq!(err.downcast_ref::<Rejected>().map(|e| (e.0, e.1)), want);
}
async_cases! { rejected;
    invalid_file_id(400,r#"{"ok":false,"error_code":400,"description":"secret"}"#,Some((400,1)));
    forbidden(403,r#"{"ok":false}"#,Some((403,1)));
    throttled(429,r#"{"ok":false,"parameters":{"retry_after":18}}"#,Some((429,18)));
    invalid_delayed_retry(429,r#"{"ok":false,"parameters":{"retry_after":"bad"}}"#,Some((429,1)));
    retry_after_zero(429,r#"{"ok":false,"parameters":{"retry_after":0}}"#,Some((429,0)));
    transient_gateway(502,r#"{"ok":false}"#,Some((502,1)));
    error_with_http_success(200,r#"{"ok":false,"error_code":403}"#,Some((403,1)));
    oversized_code_cannot_trigger_resend(500,r#"{"ok":false,"error_code":65936}"#,Some((500,1)));
    empty_response(200,"",None);
    truncated_reply(200,r#"{"ok":true,"result":"#,None);
    proxy_html(502,"<html>secret</html>",None);
    missing_confirmation(400,r#"{"description":"secret"}"#,None);
    misleading_confirmation(400,r#"{"ok":"false","error_code":400}"#,None);
    missing_result(200,r#"{"ok":true}"#,None);
    null_result(200,r#"{"ok":true,"result":null}"#,None);
    false_success_on_error(500,r#"{"ok":true,"result":true}"#,None);
}
