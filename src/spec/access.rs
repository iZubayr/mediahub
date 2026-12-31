//! Failure reports must distinguish access restrictions without echoing diagnostics.
use crate::{
    extract::cookies,
    media::{
        Problem::{self, *},
        cdn, classify,
    },
    regressions::app,
};

fn report(raw: &str, expected: Problem) {
    let outcome = classify(raw);
    assert_eq!(outcome, expected);
    let public = outcome.to_string();
    assert!(!public.is_empty() && !public.contains("secret") && !public.contains("http"));
}

cases! { report;
    login_for_private("Please log in. This account is private.", Private);
    followers_only("Only people who follow this account can see it", Private);
    login_challenge("challenge_required: secret", Login);
    login_checkpoint("checkpoint_required", Login);
    requires_account("You need to log in to access this content", Login);
    logged_out("You are not logged in", Login);
    sign_in_wall("Sign in for more from Instagram", Login);
    redirected_to_login("Unable to extract video: redirected to login page", Login);
    instagram_redirect_infers_no_throttle("The webpage request was redirected to the login page. You have exceeded the rate-limit for accessing posts anonymously", Login);
    throttle_before_redirect("HTTP Error 429. The webpage request was redirected to the login page. You have exceeded the rate-limit for accessing posts anonymously", Limited);
    throttle_before_empty_advice("HTTP Error 429. Instagram sent an empty media response. Check if this post is accessible", Limited);
    explicit_login_required("Login required to view the video", Login);
    age_gate_over_login("LOGIN_REQUIRED: age_gate", Age);
    age_prompt("Please verify your age to see this post", Age);
    minimum_age("We cannot verify the minimum age of this account", Age);
    age_threshold("You must be 18 to watch", Age);
    age_flag("age_restricted: true", Age);
    restricted_video("Restricted video. Please log in", Age);
    age_limit("age_limit=18", Age);
    age_restriction("This video has an age restriction", Age);
    explicit_age_in_years("You must be 21 years old", Age);
    general_audience("This content isn't available to everyone", Audience);
    limited_audience_login("It can't be seen by certain audiences. Sign in", Audience);
    http_rate_limit("HTTP Error 429: Forbidden. Login required", Limited);
    json_status("status code 429", Limited);
    raw_status(" 429\n", Limited);
    feedback_block("feedback_required: secret", Limited);
    throttled_request("Too many requests for this account", Limited);
    instagram_wait("Please wait a few minutes before you try again", Limited);
    explicit_rate_limit("Rate limit exceeded for endpoint", Limited);
    ambiguous_extractor("ERROR: requested content is not available, rate-limit reached or login required", Unavailable);
    extractor_timeout("socket TIMEOUT https://example.org/?secret", Timeout);
    connection_timed_out("The read operation timed out", Timeout);
    extractor_empty("Empty media response for secret", Missing);
    missing_resource("HTTP Error 404: https://example.org/secret", Missing);
    deleted_item("This post does not exist", Missing);
    no_formats("Unable to extract: no video formats found", Missing);
    no_diagnostics("", Unavailable);
    unrecognized_failure("Upstream connection reset /home/secret", Unavailable);
}

fn media_origin(url: &str, accepted: bool) {
    assert_eq!(cdn(url), accepted, "{url}");
}
cases! { media_origin;
    instagram_edge("https://scontent.fabc1-1.cdninstagram.com/v/t?sig=x", true);
    facebook_edge("https://video.xx.fbcdn.net/media.mp4", true);
    upper_case_cdn("https://EDGE.CDNINSTAGRAM.COM/A", true);
    primary_instagram("https://cdninstagram.com/video", true);
    primary_facebook("https://fbcdn.net/video", true);
    provider_storysaver("https://cdn.storysaver.org/path", true);
    provider_insnoop("https://p-w.insnoop.com/path", true);
    embedded_query_host("https://x.fbcdn.net/a?url=https://example.com", true);
    no_protocol("//cdninstagram.com/a", false);
    non_https_provider("http://cdn.storysaver.org/p", false);
    invalid_syntax("https://[cdninstagram.com/x", false);
    foreign_host("https://www.instagram.com/reel/a", false);
    different_tld("https://cdninstagram.net/a", false);
    external_query("https://example.org/?from=https://x.fbcdn.net", false);
    wrong_subdomain("https://img.insnoop.com/i", false);
    fake_provider("https://other.cdn.storysaver.org/i", false);
    fake_facebook_suffix("https://notfbcdn.net/v", false);
    wrong_facebook_port("https://video.xx.fbcdn.net:81/v", false);
    username_on_provider("https://viewer@p-w.insnoop.com/a", false);
    password_on_origin("https://:secret@x.cdninstagram.com/a", false);
    invalid_credentials("https://x.fbcdn.net@localhost/a", false);
    non_media_scheme("file:///cdninstagram.com/video", false);
    address_literal("https://127.0.0.1/xyz", false);
    url_over_budget(&format!("https://x.fbcdn.net/{}", "a".repeat(16384)), false);
}

fn session(line: &str, expected: Option<&str>) {
    let parsed = cookies(line, 1_700_000_000);
    assert_eq!(parsed.as_deref().ok(), expected);
    if expected.is_none() {
        assert_eq!(parsed, Err(Session));
    }
}

cases! { session;
    session_cookie(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc", Some("sessionid=abc"));
    http_only("#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t1700000001\tsessionid\tuser%3A01", Some("sessionid=user%3A01"));
    uppercase_domain("INSTAGRAM.COM\tFALSE\t/\tTRUE\t0\tsessionid\tA==", Some("sessionid=A=="));
    www_session("www.instagram.com\tFALSE\t/\tTRUE\t0\tsessionid\tok", Some("sessionid=ok"));
    netscape_header_and_crlf("# Netscape HTTP Cookie File\r\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tok\r\n",Some("sessionid=ok"));
    unrelated_field_dropped(".instagram.com\tTRUE\t/\tTRUE\t0\ttracking\tunused\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ts",Some("sessionid=s"));
    csrf_allowed(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ts\n.instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\tt",Some("sessionid=s; csrftoken=t"));
    foreign_companion_ignored(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ts\n.example.com\tTRUE\t/\tTRUE\t0\tmid\tother",Some("sessionid=s"));
    expired_companion_ignored(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ts\n.instagram.com\tTRUE\t/\tTRUE\t1699999999\trur\tx",Some("sessionid=s"));
    expired_cookie(".instagram.com\tTRUE\t/\tTRUE\t1699999999\tsessionid\tok", None);
    expired_at_boundary(".instagram.com\tTRUE\t/\tTRUE\t1700000000\tsessionid\tok", None);
    negative_expiration(".instagram.com\tTRUE\t/\tTRUE\t-1\tsessionid\tok", None);
    malformed_expiration(".instagram.com\tTRUE\t/\tTRUE\tnever\tsessionid\tok", None);
    blank_cookie_file("", None);
    truncated_row(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid", None);
    extra_column(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tx\ty", None);
    missing_value(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t", None);
    subpath_cookie(".instagram.com\tTRUE\t/accounts/\tTRUE\t0\tsessionid\ts", None);
    subdomain_cookie("api.instagram.com\tFALSE\t/\tTRUE\t0\tsessionid\ts", None);
    suffix_attack("instagram.com.example.org\tTRUE\t/\tTRUE\t0\tsessionid\ts", None);
    missing_session_id(".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\ts", None);
    embedded_space(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ta b", None);
    control_in_cookie(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ta\rb", None);
    cookie_assignment_in_value(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ta;other=b", None);
}

async fn blocked_media(url: &str) {
    let response = app().cdn_response(url, Some("bytes=0-1")).await;
    assert!(matches!(response, Err(Invalid)));
}

async_cases! { blocked_media;
    local_path_never_requested("C:/Users/person/video.mp4");
    cannot_use_instagram_as_cdn("https://instagram.com/api/v1/users/");
    refuse_redirect_proxy("https://instagramfix.com/videos/x/1");
    insecure_video_not_probed("http://x.cdninstagram.com/video.mp4");
    private_host_not_probed("https://localhost:3344/video.mp4");
}
