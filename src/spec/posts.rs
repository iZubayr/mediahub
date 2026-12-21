//! Post, carousel, thumbnail and progressive video selection.
use crate::media::{Problem, Source, item, post_items};
use serde_json::{Value, json};

const PHOTO: &str = "https://a.cdninstagram.com/cover.jpg";
const VIDEO: &str = "https://v.fbcdn.net/content.mp4";
const SMALL: &str = "https://v.fbcdn.net/small.mp4";
const OTHER: &str = "https://v.fbcdn.net/other.mp4";
const BAD: &str = "https://other.example/clip.mp4";

fn photo(data: Value, expected: &str) {
    let it = item(&data, "p").unwrap();
    assert_eq!(it.kind(), "photo");
    assert_eq!(it.url, expected);
    assert!(it.alternatives.is_empty());
}
cases! { photo;
    display_url(json!({"display_url":PHOTO}),PHOTO);
    single_thumbnail(json!({"thumbnail":PHOTO}),PHOTO);
    thumbnail_without_formats(json!({"formats":[],"thumbnails":[{"url":PHOTO}]}),PHOTO);
    plain_image_source(json!({"url":PHOTO,"vcodec":"none","ext":"jpg"}),PHOTO);
    image_versions(json!({"image_versions2":{"candidates":[{"url":PHOTO}]}}),PHOTO);
    highest_resolution_photo(json!({"thumbnails":[{"url":"https://x.fbcdn.net/t.jpg","width":150,"height":150},{"url":PHOTO,"width":1080,"height":1350}]}),PHOTO);
    unusable_larger_photo(json!({"thumbnails":[{"url":BAD,"width":4096,"height":2160},{"url":PHOTO}]}),PHOTO);
    invalid_sizes_do_not_hide_display_url(json!({"thumbnails":[{},null,{"url":BAD}],"display_url":PHOTO}),PHOTO);
    empty_image_list_falls_back(json!({"image_versions2":{"candidates":[]},"thumbnail":PHOTO}),PHOTO);
    malformed_display_url_falls_back(json!({"display_url":false,"thumbnail":PHOTO}),PHOTO);
}

fn video(data: Value, url: &str, audio: Option<bool>) {
    let it = item(&data, "reel").unwrap();
    assert_eq!(it.kind(), "video");
    assert_eq!(it.url, url);
    assert_eq!(it.audible, audio);
    assert!(!it.alternatives.iter().any(|a| a == url));
}

cases! { video;
    instagram_native_clip(json!({"video_url":VIDEO}),VIDEO,None);
    yt_dlp_mp4(json!({"url":VIDEO,"ext":"mp4","acodec":"aac"}),VIDEO,Some(true));
    mov_clip(json!({"url":"https://a.fbcdn.net/f.mov","ext":"mov"}),"https://a.fbcdn.net/f.mov",None);
    m4v_clip(json!({"url":"https://a.fbcdn.net/f.m4v","ext":"m4v"}),"https://a.fbcdn.net/f.m4v",None);
    native_silent_flag(json!({"video_url":VIDEO,"has_audio":false}),VIDEO,Some(false));
    silent_codec(json!({"formats":[{"url":VIDEO,"acodec":"none"}]}),VIDEO,Some(false));
    native_versions(json!({"video_versions":[{"url":SMALL,"width":360,"height":640},{"url":VIDEO,"width":720,"height":1280}]}),VIDEO,None);
    select_by_area_not_width(json!({"formats":[{"url":VIDEO,"width":720,"height":1280},{"url":SMALL,"width":900,"height":300}]}),VIDEO,None);
    prefer_audio_over_resolution(json!({"formats":[{"url":VIDEO,"width":1080,"height":1920,"acodec":"none"},{"url":SMALL,"width":360,"height":640,"acodec":"aac"}]}),SMALL,Some(true));
    prefer_verified_audio_over_unknown(json!({"formats":[{"url":VIDEO,"width":1080,"height":1920},{"url":SMALL,"width":360,"height":640,"acodec":"aac"}]}),SMALL,Some(true));
    prefer_unknown_over_confirmed_silence(json!({"formats":[{"url":VIDEO,"acodec":"none","width":900,"height":900},{"url":SMALL}]}),SMALL,None);
    recover_if_direct_is_untrusted(json!({"url":BAD,"ext":"mp4","formats":[{"url":VIDEO}]}),VIDEO,None);
    recover_if_format_untrusted(json!({"video_url":VIDEO,"formats":[{"url":BAD}]}),VIDEO,None);
    preserve_native_flag_for_unmarked_format(json!({"has_audio":true,"video_versions":[{"url":VIDEO}]}),VIDEO,Some(true));
    selected_codec_over_stale_parent(json!({"url":SMALL,"ext":"mp4","acodec":"none","formats":[{"url":VIDEO,"acodec":"aac"}]}),VIDEO,Some(true));
    reject_dash_for_progressive(json!({"formats":[{"url":OTHER,"format_id":"dash-123"},{"url":VIDEO}]}),VIDEO,None);
    reject_audio_format_for_video(json!({"formats":[{"url":OTHER,"vcodec":"none"},{"url":VIDEO}]}),VIDEO,None);
    reject_hls_for_progressive(json!({"formats":[{"url":OTHER,"protocol":"m3u8_native"},{"url":VIDEO}]}),VIDEO,None);
    direct_audio_over_muted_format(json!({"url":VIDEO,"ext":"mp4","acodec":"aac","formats":[{"url":SMALL,"acodec":"none"}]}),VIDEO,Some(true));
}

fn missing(kind: &str, data: Value) {
    assert_eq!(item(&data, kind).err(), Some(Problem::Missing));
}

cases! { missing;
    reel_without_media("reel",Value::Null);
    post_empty_object("p",json!({}));
    reel_cover_only("reel",json!({"thumbnail":PHOTO}));
    tv_cover_only("tv",json!({"display_url":PHOTO}));
    post_video_type("p",json!({"media_type":2,"thumbnail":PHOTO}));
    post_video_flag("p",json!({"is_video":true,"thumbnail":PHOTO}));
    post_video_duration("p",json!({"video_duration":0,"thumbnail":PHOTO}));
    post_duration("p",json!({"duration":11.5,"thumbnail":PHOTO}));
    post_broken_video_format("p",json!({"formats":[{"vcodec":"h264","url":BAD}],"thumbnail":PHOTO}));
    bad_image_url("p",json!({"thumbnail":BAD}));
    plain_audio_is_not_photo("p",json!({"url":"https://x.fbcdn.net/song.m4a","ext":"m4a","vcodec":"none"}));
    no_video_in_ytdlp("reel",json!({"ext":"mp4","url":VIDEO,"vcodec":"none"}));
    foreign_native_url("reel",json!({"video_url":BAD}));
    playlist_as_mp4("reel",json!({"url":"https://v.fbcdn.net/v.m3u8?sig=1","ext":"mp4"}));
    dash_as_video_url("reel",json!({"video_url":"https://v.fbcdn.net/main.mpd"}));
    direct_segmented_protocol("reel",json!({"url":VIDEO,"ext":"mp4","protocol":"http_dash_segments"}));
    direct_fragment_list("reel",json!({"url":VIDEO,"ext":"mp4","fragments":[{"url":SMALL}]}));
    audio_only_format("reel",json!({"formats":[{"ext":"m4a","url":VIDEO}]}));
    non_mp4_format("reel",json!({"formats":[{"ext":"webm","url":VIDEO}]}));
    format_marked_picture("reel",json!({"formats":[{"ext":"jpg","url":PHOTO}]}));
    missing_url_in_formats("reel",json!({"formats":[null,{"width":100}]}));
    format_is_dash("reel",json!({"formats":[{"format_id":"dash-403","url":VIDEO}]}));
    format_is_hls("reel",json!({"formats":[{"protocol":"m3u8","url":VIDEO}]}));
    format_is_manifest("reel",json!({"formats":[{"url":"https://a.fbcdn.net/clip.m3u8"}]}));
    format_is_segments("reel",json!({"formats":[{"url":VIDEO,"fragments":[{"url":OTHER}]}]}));
    image_url_marked_as_video("reel",json!({"video_url":PHOTO}));
}

fn rejected(data: Value, why: Problem) {
    let src = Source::post("p", "ABC").unwrap();
    assert_eq!(post_items(&data, &src).err(), Some(why));
}
cases! { rejected;
    private_user(json!({"user":{"is_private":true},"display_url":PHOTO}),Problem::Private);
    private_owner(json!({"owner":{"is_private":true},"video_url":VIDEO}),Problem::Private);
    wrong_code(json!({"code":"ABC2","display_url":PHOTO}),Problem::Missing);
    wrong_shortcode(json!({"shortcode":"abc","video_url":VIDEO}),Problem::Missing);
    empty_carousel(json!({"carousel_media":[],"display_url":PHOTO}),Problem::Missing);
    empty_entries(json!({"entries":[],"video_url":VIDEO}),Problem::Missing);
    empty_sidecar(json!({"edge_sidecar_to_children":{"edges":[]}}),Problem::Missing);
    album_over_limit(json!({"entries":vec![json!({"display_url":PHOTO});101]}),Problem::Missing);
    null_slide(json!({"entries":[{"video_url":VIDEO},null]}),Problem::Missing);
    incomplete_native_album(json!({"carousel_media":[{},{"video_url":VIDEO}]}),Problem::Missing);
    broken_middle_slide(json!({"entries":[{"thumbnail":PHOTO},"unavailable",{"video_url":VIDEO}]}),Problem::Missing);
    sidecar_without_node(json!({"edge_sidecar_to_children":{"edges":[{"node":null}]}}),Problem::Missing);
    expired_image_host(json!({"entries":[{"video_url":VIDEO},{"display_url":BAD}]}),Problem::Missing);
    video_is_not_a_carousel_cover(json!({"entries":[{"video_url":VIDEO},{"video_url":BAD,"thumbnail":PHOTO}]}),Problem::Missing);
}

fn album(data: Value, expected: &[(&str, &str)]) {
    let src = Source::post("p", "ABC").unwrap();
    let items = post_items(&data, &src).unwrap();
    let summary: Vec<_> = items
        .iter()
        .map(|it| (it.identity.as_str(), it.kind()))
        .collect();
    assert_eq!(summary, expected);
}

cases! { album;
    ytdlp_mixed_order(json!({"entries":[{"id":"p1","thumbnail":PHOTO},{"id":"v2","url":VIDEO,"ext":"mp4"}]}),&[("p1","photo"),("v2","video")]);
    native_album_order(json!({"carousel_media":[{"pk":92,"video_url":VIDEO},{"pk":91,"display_url":PHOTO}]}),&[("92","video"),("91","photo")]);
    nested_graphql(json!({"edge_sidecar_to_children":{"edges":[{"node":{"id":"71_44","video_url":VIDEO}},{"node":{"id":72,"display_url":PHOTO}}]}}),&[("71","video"),("72","photo")]);
    single_post_is_one_slide(json!({"code":"ABC","id":44,"display_url":PHOTO,"thumbnail":PHOTO}),&[("44","photo")]);
    single_video_with_preview(json!({"shortcode":"ABC","pk":"66","video_url":VIDEO,"thumbnail":PHOTO}),&[("66","video")]);
    two_videos_no_extra_cover(json!({"entries":[{"pk":"4","video_url":VIDEO,"thumbnail":PHOTO},{"pk":9,"video_url":OTHER,"thumbnail":PHOTO}]}),&[("4","video"),("9","video")]);
}

#[test]
fn recovers_photo_among_one_hundred_slides() {
    let mut rows = vec![json!({"video_url":VIDEO}); 100];
    rows[97] = json!({"thumbnails":[{"url":PHOTO}]});
    let src = Source::post("p", "A").unwrap();
    let items = post_items(&json!({"carousel_media":rows}), &src).unwrap();
    assert_eq!(items.len(), 100);
    assert_eq!(items.iter().filter(|it| it.video).count(), 99);
    assert_eq!(items[97].url, PHOTO);
}

#[test]
fn fallback_keeps_cover_but_discards_stale_audio_flag() {
    let it = item(
        &json!({"thumbnail":PHOTO,"url":BAD,"has_audio":false,
      "formats":[{"url":VIDEO,"acodec":"aac"}]}),
        "p",
    )
    .unwrap();
    assert_eq!(it.audible, Some(true));
    assert_eq!(it.thumb.as_deref(), Some(PHOTO));
}

#[test]
fn audio_recovery_budget_counts_distinct_variants() {
    let variants = [
        VIDEO,
        SMALL,
        SMALL,
        SMALL,
        OTHER,
        BAD,
        "https://a.fbcdn.net/3.mp4",
        "https://a.fbcdn.net/4.mp4",
    ];
    let rows: Vec<_> = variants.iter().map(|v| json!({"url":v})).collect();
    let it = item(&json!({"formats":rows}), "reel").unwrap();
    assert_eq!(it.url, VIDEO);
    assert_eq!(it.alternatives, [SMALL, OTHER, "https://a.fbcdn.net/3.mp4"]);
}
