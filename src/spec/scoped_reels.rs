use super::*;
use serde_json::json;
const CODE: &str = "DbA_XYZ9876";
const VIDEO: &str = "https://x.cdninstagram.com/reel.mp4";
fn extended() -> Source {
    Source::post("reel", &format!("{CODE}{}", "x".repeat(28))).unwrap()
}

#[test]
fn video_shortcode_preserves_embedded_underscores() {
    assert_eq!(media_id(&json!({"id":CODE})), CODE);
    assert_eq!(media_id(&json!({"id":"987654321_1234"})), "987654321");
}
#[test]
fn matching_numeric_shortcode_with_an_underscore_is_not_a_native_id() {
    let code = "12345_67890";
    let raw = json!({"id":code, "video_url":VIDEO});
    let public = Source::post("reel", code).unwrap();
    assert_eq!(post_items(&raw, &public).unwrap()[0].identity, code);
    let source = Source::post("reel", &format!("{code}{}", "x".repeat(28))).unwrap();
    let confirmed = json!({"id":code, "video_url":VIDEO, "mediahub_share":true});
    assert_eq!(
        parse_public(&serde_json::to_vec(&confirmed).unwrap(), &source).unwrap()[0].identity,
        code
    );
}
#[test]
fn a_checked_share_only_permits_one_instagram_video() {
    for mut raw in [
        json!({"display_url":VIDEO}),
        json!({"video_url":"https://example.org/unrelated.mp4"}),
        json!({"entries":[{"id":CODE,"video_url":VIDEO},{"id":CODE,"video_url":VIDEO}]}),
    ] {
        raw["id"] = json!(CODE);
        raw["mediahub_share"] = json!(true);
        assert!(parse_public(&serde_json::to_vec(&raw).unwrap(), &extended()).is_err());
    }
}
#[test]
fn extended_token_is_never_substituted_for_public_short_code() {
    let src = extended();
    assert!(src.pk().is_none());
    let raw = json!({"id": CODE,"video_url":VIDEO});
    assert!(parse_public(&serde_json::to_vec(&raw).unwrap(), &src).is_err());
}
#[test]
fn another_video_cannot_be_reused_for_the_given_share() {
    let src = extended();
    for bad in ["DbA", "DbAXXYZ9876", "", "123"] {
        let raw = json!({"id":bad,"video_url":VIDEO,"mediahub_share":true});
        assert!(parse_public(&serde_json::to_vec(&raw).unwrap(), &src).is_err());
    }
}
#[test]
fn only_verified_matching_share_is_accepted() {
    let src = extended();
    let raw = json!({"id":CODE,"video_url":VIDEO,"mediahub_share":true});
    let rows = parse_public(&serde_json::to_vec(&raw).unwrap(), &src).unwrap();
    assert_eq!(rows[0].identity, CODE);
    assert!(rows[0].video);
}
#[test]
fn a_scoped_link_cannot_be_reinterpreted_as_public() {
    let raw = json!({"id":CODE,"video_url":VIDEO,"mediahub_share":true});
    let src = Source::post("reel", CODE).unwrap();
    assert!(parse_public(&serde_json::to_vec(&raw).unwrap(), &src).is_err());
}
#[test]
fn explicitly_restricted_results_are_denied_even_with_valid_signature() {
    for mut raw in [
        json!({"availability":"private"}),
        json!({"owner":{"is_private":true}}),
        json!({"age_limit":18}),
        json!({"availability":"needs_auth"}),
    ] {
        raw["id"] = json!(CODE);
        raw["video_url"] = json!(VIDEO);
        raw["mediahub_share"] = json!(true);
        assert!(parse_public(&serde_json::to_vec(&raw).unwrap(), &extended()).is_err());
    }
}
#[test]
fn empty_media_and_login_are_distinct_causes() {
    let absent = classify(
        "Instagram sent an empty media response. Check if this post is accessible in your browser without being logged-in.",
    );
    assert_ne!(absent, Problem::Login);
    assert_ne!(absent, Problem::Missing);
    assert_ne!(absent, Problem::Private);
}
#[tokio::test]
async fn signed_links_cannot_use_stale_metadata() {
    let app = crate::regressions::app();
    let src = extended();
    let entry = item(&json!({"id":CODE,"video_url":VIDEO}), "reel").unwrap();
    app.metadata.put(src.link(), vec![entry], 30);
    assert!(app.resolve(&src, false).await.is_err());
}
