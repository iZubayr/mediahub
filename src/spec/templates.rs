//! Template contracts for the admin editor and user messages.
use super::{definition, valid_template};

fn edit(key: &str, value: &str, ok: bool) {
    assert_eq!(valid_template(definition(key).unwrap(), value), ok);
}
cases! { edit;
    upload_pair("uploading","Fayl {index}/{total}",true);
    reverse_upload_pair("uploading","Jami {total} ta. Hozir {index}",true);
    repeat_parameter("uploading","{index} ({index}/{total})",true);
    omit_optional_parameters("uploading","Yuklanmoqda",true);
    unbalanced_field("uploading","Yuklanmoqda {index",false);
    attribute_access("uploading","{index.missing}",false);
    indexed_field("uploading","{index[0]}",false);
    format_spec("uploading","{index:invalid}",false);
    unknown_field("uploading","{unknown}",false);
    dangling_close("uploading","{index}}",false);
    unmatched_close_before_field("uploading","} {index}",false);
    empty_braces("uploading","{}",false);
    nested_braces("uploading","{{total}}",false);
    mixed_allowed_and_unknown("uploading","{index} of {all}",false);
    wrong_case("uploading","{INDEX}",false);
    whitespace_only("start"," \t\n",false);
    empty_help("help","",false);
    caption_limit("media_caption",&"a".repeat(400),true);
    caption_over_limit("media_caption",&"a".repeat(401),false);
    caption_link_limit("media_caption_link_text",&"😀".repeat(200),true);
    caption_link_over_limit("media_caption_link_text",&"😀".repeat(201),false);
    ordinary_utf16_limit("start",&"🤔".repeat(1750),true);
    ordinary_utf16_over_limit("start",&format!("{}a","🤔".repeat(1750)),false);
    help_limits("help","{requests_per_minute} / {daily_download_limit}",true);
    wrong_limit("help","{music_queue_size}",false);
    inline_bot_name("inline_help","@{bot_username}",true);
    progress_clock("still_uploading","{elapsed_seconds} soniya",true);
    clock_not_available_at_start("start","{elapsed_seconds}",false);
    result_card("music_found","{artist} — {title}",true);
    song_title("music_preparing","Kutib turing {title}",true);
    recognition_detail("music_error","Xato {detail}",true);
    queue_detail("music_busy","Band {detail}",true);
    full_song_detail("full_music_error","{detail}",true);
    post_track_detail("post_audio_error","Xato {detail}",true);
    unwanted_detail("help","{detail}",false);
    reject_unbound_link("media_caption","{source_url}",false);
    html_as_plain_text("start","<audio> & user",true);
}
