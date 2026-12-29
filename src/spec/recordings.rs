//! Python: test_fast_full_music, test_full_music_service and test_music_ui.
use super::{buttons, candidate, parse_button};
use crate::media::Source;
use serde_json::{Value, json};
const ID: &str = "abc_ef-hijk";

fn accept(title: &str, artist: &str, label: &str, channel: &str, want: bool) {
    let entry = json!({"id":ID,"title":label,"channel":channel,"duration":205});
    let selected = candidate(&entry, title, artist, 600).map(|(_, id)| id);
    assert_eq!(selected.as_deref(), want.then_some(ID));
}

cases! { accept;
    title_and_official_artist("I Will Survive","Gloria Gaynor","Gloria Gaynor - I Will Survive (Official Audio)","Gloria Gaynor",true);
    title_and_topic("I Will Survive","Gloria Gaynor","I Will Survive","Gloria Gaynor - Topic",true);
    correct_artist_wrong_song("I Will Survive","Gloria Gaynor","Unrelated Song","Gloria Gaynor - Topic",false);
    correct_song_wrong_artist("I Will Survive","Gloria Gaynor","I Will Survive","Different Artist",false);
    unwanted_cover("I Will Survive","Gloria Gaynor","Gloria Gaynor - I Will Survive (cover)","Gloria Gaynor",false);
    alternate_feature_spelling("Work (feat. Drake)","Rihanna","Rihanna - Work ft. Drake","Rihanna",true);
    feature_in_label("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Ahmed Bukhatir - Fartaqi","Ahmed Bukhatir",true);
    feature_in_channel("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Fartaqi","Ahmed Bukhatir - Topic",true);
    feature_unrelated("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Fartaqi","Unrelated Performer",false);
    feature_partial_name("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Fartaqi","Ahmed Someone Else",false);
    feature_wrong_song("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Ahmed Bukhatir - Another Song","Ahmed Bukhatir",false);
    feature_is_cover("Fartaqi (feat. Ahmed Bukhatir)","Is This Abdul","Ahmed Bukhatir - Fartaqi (cover)","Ahmed Bukhatir",false);
    short_feature_form("Home (ft. Jay)","Nina","Home","Jay",true);
    case_insensitive_feature("Home (FEAT Anna)","Lina","Home","Anna",true);
    feature_does_not_hide_rest_of_title("Morning (feat. Ari) Side Notes","Ida","Ida - Morning","",false);
    matched_requested_live("Home Live","Kay","Kay - Home (Live)","",true);
    exact_acoustic_live("First Evening (acoustic live)","Kay","Kay - First Evening (Acoustic Live)","",true);
    live_without_acoustic_is_different("First Evening (acoustic live)","Kay","Kay - First Evening (Live)","",false);
    acoustic_without_live_is_different("First Evening (acoustic live)","Kay","Kay - First Evening (Acoustic)","",false);
    studio_does_not_request_acoustic("First Evening","Kay","Kay - First Evening (Acoustic)","",false);
    unwanted_local_cover("First Evening","Kay","Kay - First Evening (кавер)","",false);
    unwanted_local_karaoke("First Evening","Kay","Kay - First Evening (караоке)","",false);
    unwanted_remix("Home","Kay","Kay - Home REMIX","",false);
    unwanted_live("Home","Kay","Home - Live","Kay",false);
    unwanted_instrumental("Home","Kay","Kay Home (instrumental)","",false);
    unwanted_slowed("Home","Kay","Home [Slowed + Reverb]","Kay",false);
    unwanted_sped("Home","Kay","Kay - Home (Sped Up)","",false);
    unwanted_nightcore("Home","Kay","Nightcore: Home","Kay",false);
    unwanted_reaction("Home","Kay","Reaction to Kay Home","",false);
    unwanted_karaoke("Home","Kay","Karaoke Home","Kay",false);
    variant_substring_is_a_word("Recovery","Kay","Recovery by Kay","",true);
    case_and_punctuation("My-Home","Rob","ROB: MY_HOME!","",true);
    non_latin_title("Тунги Тошкент","Юлдуз","ЮЛДУЗ – Тунги Тошкент","",true);
    unicode_artist("Été Bleu","Zoë","ÉTÉ BLEU","Zoë",true);
    duplicate_words_not_extra_weight("Red Red Sun","Nia","Red Red Red","Nia",false);
    empty_song("","Artist","Artist Song","",false);
    no_artist("Song","","Artist Song","",false);
    symbols_only_song("👌!","Artist","Artist Song","",false);
    title_at_three_quarters("Call Me Right Now","Ari","Call Me Now","Ari",true);
    title_below_three_quarters("Call Me Right Now","Ari","Call Me","Ari",false);
    artist_at_half("Fade","Ella Rose","Fade","Rose",true);
    artist_below_half("Fade","Ella Rose Jay","Fade","Rose",false);
    artist_split_between_credits("Fade","Ella Rose Jay","Ella Fade","Rose",true);
    title_only_in_channel("Home","Ali","Ali","Home",false);
}

fn metadata(patch: Value, ok: bool) {
    let mut entry = json!({"id":ID,"title":"Ari - Home","duration":210});
    entry
        .as_object_mut()
        .unwrap()
        .extend(patch.as_object().unwrap().clone());
    let result = candidate(&entry, "Home", "Ari", 600);
    assert_eq!(result.is_some(), ok);
}
cases! { metadata;
    missing_id(json!({"id":null}),false);
    id_numeric(json!({"id":12345678901_i64}),false);
    too_short_id(json!({"id":"abcdefghij"}),false);
    too_long_id(json!({"id":"abcdefghijkl"}),false);
    id_contains_slash(json!({"id":"abc/efghijk"}),false);
    non_ascii_id(json!({"id":"ébcdefghij"}),false);
    missing_title(json!({"title":null}),false);
    unsupported_channel_shape(json!({"channel":["Ari"]}),false);
    explicit_livestream(json!({"is_live":true}),false);
    past_recording(json!({"is_live":false}),true);
    preview_not_complete(json!({"duration":59.999}),false);
    minimum_playtime(json!({"duration":60}),true);
    maximum_playtime(json!({"duration":600}),true);
    exceeds_playtime(json!({"duration":600.1}),false);
    no_duration(json!({"duration":null}),false);
    boolean_duration(json!({"duration":true}),false);
    textual_duration(json!({"duration":"200"}),false);
    negative_playtime(json!({"duration":-1}),false);
}
#[test]
fn official_audio_ranks_higher_than_uncredited_upload() {
    let rank = |channel: &str| {
        candidate(
            &json!({"id":ID,"title":"Kay Home","duration":213,"channel":channel}),
            "Home",
            "Kay",
            600,
        )
        .unwrap()
        .0
    };
    assert!(rank("Kay - Topic") > rank("Uploads"));
    assert!(rank("Official Kay") > rank("Uploads"));
}

fn markup(url: &str, index: usize, find: bool, expected: &str) {
    let source = Source::parse(url).unwrap();
    let keyboard = buttons(&source, index, find);
    let row = keyboard["inline_keyboard"][0].as_array().unwrap();
    assert_eq!(row.len(), if find { 2 } else { 1 });
    for (i, button) in row.iter().enumerate() {
        let data = button["callback_data"].as_str().unwrap();
        let action = if find && i == 0 {
            "music:find"
        } else {
            "audio:post"
        };
        assert_eq!(data, format!("{action}:{expected}"));
        assert!(data.len() <= 64);
        assert_eq!(
            parse_button(data),
            Some((find && i == 0, source.clone(), index))
        );
    }
}
cases! { markup;
    private_reel("https://instagram.com/reel/Find_Me-123/",19,true,"reel:Find_Me-123:19");
    private_post_no_tracking("https://instagram.com/p/Find_Me-123/?igsh=ignored",19,true,"p:Find_Me-123:19");
    private_tv("https://instagram.com/tv/Find_Me-123/",19,true,"tv:Find_Me-123:19");
    normalize_reels("https://instagram.com/reels/Find_Me-123/",19,true,"reel:Find_Me-123:19");
    audio_only("https://instagram.com/p/AAA/",0,false,"p:AAA:0");
    slide_at_limit("https://instagram.com/p/ABC/",999,true,"p:ABC:999");
    last_carousel_slide("https://instagram.com/p/Carousel/",99,false,"p:Carousel:99");
    longest_callback("https://instagram.com/reel/1234567890123456789012345678901234567890",999,true,"reel:1234567890123456789012345678901234567890:999");
}
fn hidden(url: &str, index: usize) {
    let src = Source::parse(url).unwrap();
    assert!(buttons(&src, index, true).is_null());
    assert!(buttons(&src, index, false).is_null());
}
cases! { hidden;
    hide_story_profile("https://instagram.com/stories/user/",0);
    hide_specific_story("https://instagram.com/stories/user/123",0);
    unresolved_share("https://instagram.com/share/token",0);
    over_index_limit("https://instagram.com/p/AAA/",1000);
    impossible_index("https://instagram.com/p/ABC/",usize::MAX);
}
fn bad_action(data: &str) {
    assert!(parse_button(data).is_none(), "{data}");
}
cases! { bad_action;
    empty_callback("");
    unknown_prefix("find:post:p:A:0");
    unknown_music_operation("music:download:reel:A:0");
    invalid_audio_operation("audio:find:p:A:0");
    no_ordinal("music:find:reel:ABC");
    no_shortcode("music:find:reel::0");
    no_type("music:find::ABC:0");
    too_many_fields("music:find:p:ABC:0:extra");
    direct_url("music:find:reel:https://example.org:0");
    bad_ordinal("music:find:reel:ABC:NaN");
    negative_ordinal("audio:post:p:ABC:-1");
    signed_ordinal("audio:post:p:ABC:+1");
    padded_overlong_ordinal("music:find:reel:ABC:0001");
    ordinal_over_limit("music:find:reel:A:1000");
    ordinal_overflow("audio:post:tv:A:18446744073709551616");
    malformed_id("music:find:p:A/B:1");
    music_story("music:find:stories:123:0");
    share_id("audio:post:share:ABC:1");
    invalid_kind("audio:post:post:ABC:0");
    long_code("music:find:reel:12345678901234567890123456789012345678901:9");
    trailing_whitespace("audio:post:p:ABC:0 ");
    wrong_case("Music:find:p:ABC:0");
    unicode_digits("audio:post:p:ABC:١");
}
