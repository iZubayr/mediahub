//! Python: test_validation, test_multi_link, test_stories, test_instaloader_fallback.
use crate::media::{Problem, Source, links};

fn canonical(raw: &str, path: &str) {
    let value = Source::parse(raw).unwrap();
    assert_eq!(value.link(), format!("https://www.instagram.com/{path}/"));
    assert_eq!(Source::parse(&value.link()).unwrap(), value);
}

cases! { canonical;
    post_bare_domain("https://instagram.com/p/ABC123/", "p/ABC123");
    reel_with_share_metadata("https://www.instagram.com/reel/ABC123/?igsh=abc", "reel/ABC123");
    reel_with_cnvx("https://www.instagram.com/reel/DbA_XYZ9876/?cnvx=c2FtcGxlMQ==", "reel/DbA_XYZ9876");
    reel_with_dmpr("https://www.instagram.com/reel/DbA_XYZ9876/?dmpr=c2FtcGxlMg==", "reel/DbA_XYZ9876");
    plural_reels_normalizes("https://instagram.com/reels/X-y_z", "reel/X-y_z");
    tv_fragment("https://instagram.com/tv/Video#fragment", "tv/Video");
    short_host("https://instagr.am/p/Photo", "p/Photo");
    www_short_host("http://www.instagr.am/reel/A/", "reel/A");
    mobile_post("https://m.instagram.com/p/AbC?img_index=3", "p/AbC");
    upper_case_authority("HTTPS://WWW.INSTAGRAM.COM/reel/MixedCase/", "reel/MixedCase");
    fqdn_dot("https://instagram.com./p/ABCDE/", "p/ABCDE");
    wrapped_in_whitespace(" \nhttps://instagram.com/p/AA/\t", "p/AA");
    user_prefixed_reel("https://instagram.com/user.1/reel/AA0/", "reel/AA0");
    user_prefixed_photo("https://www.instagram.com/_author/p/a_b/", "p/a_b");
    user_prefixed_tv("https://instagram.com/person/tv/Id/", "tv/Id");
    plural_under_profile("https://instagram.com/Author/reels/Mix/", "reel/Mix");
    story_exact("https://instagram.com/stories/Someone/123456/", "stories/someone/123456");
    story_profile("https://m.instagram.com/stories/TeSt_0/?igsh=1", "stories/test_0");
    story_leading_zero("https://www.instagram.com/stories/Tea.Time/0001", "stories/tea.time/0001");
    story_large_id("https://instagram.com/stories/u/184467440737095516161234/", "stories/u/184467440737095516161234");
    longest_profile("https://instagram.com/stories/abcdefghijklmnopqrstuvwxyz1234/", "stories/abcdefghijklmnopqrstuvwxyz1234");
    share_token("https://instagram.com/share/A_b-c?utm_content=a#b", "share/A_b-c");
    code_at_limit("https://instagram.com/p/1234567890123456789012345678901234567890/", "p/1234567890123456789012345678901234567890");
    query_contains_other_link("https://instagram.com/p/B?url=https://example.org/p/A", "p/B");
}

fn invalid(raw: &str) {
    assert_eq!(Source::parse(raw), Err(Problem::Invalid), "{raw}");
}

cases! { invalid;
    no_url("not-a-url");
    no_authority("https:///p/ABC/");
    no_scheme("instagram.com/p/ABC/");
    protocol_relative("//instagram.com/p/ABC/");
    unsupported_scheme("ftp://instagram.com/p/ABC/");
    unrelated_host("https://example.com/reel/ABC123/");
    misspelled_host("https://instagrarn.com/p/ABC/");
    deceptive_subdomain("https://instagram.com.evil.example/p/ABC123/");
    unrecognized_subdomain("https://accounts.instagram.com/p/ABC/");
    repeated_www("https://www.www.instagram.com/reel/ABC/");
    short_host_suffix("https://instagr.am.example.org/p/ABC/");
    username_in_url("https://secret@instagram.com/stories/user/123/");
    password_in_url("https://u:pass@instagram.com/reel/A/");
    domain_as_username("https://instagram.com@example.com/p/A/");
    bracketed_host("https://[instagram.com/p/ABC123/");
    unicode_colon("https://instagram.com：443/p/ABC123/");
    explicit_default_port("https://instagram.com:443/p/ABC123/");
    explicit_nonstandard_port("https://instagram.com:8080/stories/user/123/");
    two_trailing_host_dots("https://instagram.com../reel/A/");
    home_page("https://instagram.com/");
    only_profile("https://www.instagram.com/username/");
    profile_with_extra_post_component("https://instagram.com/u/p/A/1/");
    explore_page("https://instagram.com/explore/tags/mountain/");
    no_post_id("https://instagram.com/p/");
    no_reel_id_before_query("https://instagram.com/reel/?id=1");
    no_tv_id("https://instagram.com/tv");
    empty_segment("https://instagram.com/p//ABC");
    double_trailing_slash("https://instagram.com/p/ABC//");
    empty_share("https://instagram.com/share/");
    share_nested_path("https://instagram.com/share/reel/A/");
    share_over_limit("https://instagram.com/share/12345678901234567890123456789012345678901/");
    post_over_limit("https://instagram.com/p/12345678901234567890123456789012345678901/");
    code_contains_dot("https://instagram.com/p/ABC.ext/");
    code_contains_space("https://instagram.com/reel/ABC DEF/");
    code_contains_unicode("https://instagram.com/tv/Bé/");
    code_contains_escape("https://instagram.com/p/abc%2Fdef/");
    path_backslash(r"https://instagram.com/reel/ABC\extra");
    embedded_newline("https://instagram.com/reel/A\nB");
    empty_story_owner("https://www.instagram.com/stories/");
    empty_owner_before_id("https://instagram.com/stories//123/");
    story_owner_begins_with_dot("https://instagram.com/stories/.user/");
    story_owner_ends_with_dot("https://instagram.com/stories/user./123/");
    story_owner_double_dot("https://instagram.com/stories/ab..cd/");
    story_owner_hyphen("https://instagram.com/stories/user-name/1/");
    story_owner_over_limit("https://instagram.com/stories/abcdefghijklmnopqrstuvwxyz12345/");
    highlights_link("https://instagram.com/stories/highlights/123/");
    mixed_case_highlights("https://instagram.com/stories/HighLights/");
    story_text_id("https://www.instagram.com/stories/user/no-id/");
    story_signed_id("https://www.instagram.com/stories/user/-15/");
    story_unicode_digits("https://instagram.com/stories/user/١٢٣/");
    story_id_too_long("https://instagram.com/stories/user/1234567890123456789012345/");
    story_has_suffix("https://www.instagram.com/stories/user/123/more");
    story_id_with_account_suffix("https://instagram.com/stories/user/123_456/");
    profile_path_instead_of_story("https://instagram.com/user/stories/123/");
}

fn extracted(text: &str, expected: &[&str]) {
    let got: Vec<_> = links(text)
        .into_iter()
        .map(|entry| match entry {
            Ok(s) => s
                .link()
                .strip_prefix("https://www.instagram.com/")
                .unwrap()
                .trim_end_matches('/')
                .to_owned(),
            Err(Problem::Invalid) => "!".to_owned(),
            Err(e) => panic!("unexpected parse error {e}"),
        })
        .collect();
    assert_eq!(got, expected);
}

cases! { extracted;
    empty_text("", &[]);
    text_no_url("Instagram uchun havolani yuboring.", &[]);
    link_in_caption("Mana havola: https://www.instagram.com/reel/ABC123/?igsh=abc", &["reel/ABC123"]);
    keep_original_order("https://instagram.com/reel/AA \nhttps://instagram.com/p/BB https://instagram.com/reel/CC", &["reel/AA","p/BB","reel/CC"]);
    keep_first_duplicate("https://instagram.com/p/AA https://instagram.com/p/BB https://instagram.com/p/AA", &["p/AA","p/BB"]);
    different_tracking_same_post("https://instagram.com/p/AA/?utm_source=a https://instagr.am/p/AA?igsh=b", &["p/AA"]);
    mixed_valid_and_foreign("https://example.com/a https://instagram.com/p/A https://other.test/p/B", &["!","p/A","!"]);
    mixed_post_and_story("https://instagram.com/p/A https://instagram.com/stories/u/1", &["p/A","stories/u/1"]);
    case_sensitive_shortcodes("https://instagram.com/p/ABC https://instagram.com/p/abc", &["p/ABC","p/abc"]);
    case_insensitive_story_profile("https://instagram.com/stories/Joe/9 https://instagram.com/stories/joe/9/", &["stories/joe/9"]);
    same_code_different_kinds("https://instagram.com/p/A https://instagram.com/tv/A", &["p/A","tv/A"]);
    story_id_is_part_of_key("https://instagram.com/stories/u/1 https://instagram.com/stories/u/2", &["stories/u/1","stories/u/2"]);
    same_id_other_profile("https://instagram.com/stories/a/9 https://instagram.com/stories/b/9", &["stories/a/9","stories/b/9"]);
    all_and_one_story("https://instagram.com/stories/a/ https://instagram.com/stories/a/1", &["stories/a","stories/a/1"]);
    angled_link("<https://instagram.com/p/A/>", &["p/A"]);
    markdown_link("[Reel](https://instagram.com/reels/A/).", &["reel/A"]);
    punctuation_in_prose("https://instagram.com/p/A?! https://instagram.com/tv/B];", &["p/A","tv/B"]);
    quotes_and_braces("\"https://instagram.com/reel/A\" {'https://instagram.com/p/B'}", &["reel/A","p/B"]);
    query_is_not_a_second_job("https://instagram.com/p/X?url=https://instagram.com/p/Y", &["p/X"]);
    caption_with_command("/audio@fixture https://instagram.com/reel/Track/", &["reel/Track"]);
}

fn shortcode(code: &str, pk: Option<u64>) {
    assert_eq!(Source::post("p", code).unwrap().pk(), pk);
}

cases! { shortcode;
    first_digit("A", Some(0));
    upper_lower_boundary("a", Some(26));
    digit_boundary("0", Some(52));
    hyphen_digit("-", Some(62));
    underscore_digit("_", Some(63));
    base64_carry("BA", Some(64));
    prefixed_zero("AAB7", Some(123));
    maximum_media_id("P__________", Some(u64::MAX));
    media_id_overflow("QAAAAAAAAAA", None);
}
