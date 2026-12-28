//! Adapted from test_mp4_audio and the Telegram URL upload size limit.
use super::{StatusCode, header, mp4_size, tracks};

fn size(status: u16, mime: &str, length: &str, range: &str, encoding: &str, expected: Option<u64>) {
    let mut headers = header::HeaderMap::new();
    for (k, v) in [
        (header::CONTENT_TYPE, mime),
        (header::CONTENT_LENGTH, length),
        (header::CONTENT_RANGE, range),
        (header::CONTENT_ENCODING, encoding),
    ] {
        if !v.is_empty() {
            headers.insert(k, v.parse().unwrap());
        }
    }
    assert_eq!(
        mp4_size(StatusCode::from_u16(status).unwrap(), &headers),
        expected
    );
}

const MP4: &str = "video/mp4";
const RANGE: &str = "bytes 0-99/30000000";

cases! { size;
    complete_response(200,MP4,"20000000","","",Some(20_000_000));
    complete_response_with_codec(200,"VIDEO/MP4; codecs=avc1","140","","identity",Some(140));
    full_response_unknown_length(200,MP4,"","","",None);
    full_response_invalid_length(200,MP4,"not-known","","",None);
    full_response_length_overflow(200,MP4,"18446744073709551616","","",None);
    full_response_is_thumbnail(200,"image/jpeg","5000","","",None);
    full_response_is_html(200,"text/html","100","","",None);
    full_response_empty(200,MP4,"0","","",None);
    full_response_without_mime(200,"","144","","",None);
    full_response_encoded(200,MP4,"192","","gzip",None);
    partial_response(206,MP4,"100",RANGE,"",Some(30_000_000));
    partial_one_byte(206,MP4,"1","bytes 0-0/890","identity",Some(890));
    partial_no_content_length(206,MP4,"",RANGE,"",Some(30_000_000));
    partial_complete_range(206,MP4,"100","bytes 0-99/100","",Some(100));
    partial_chunk_is_not_file_size(206,MP4,"100","","",None);
    partial_wrong_start(206,MP4,"99","bytes 1-99/100","",None);
    partial_malformed_start(206,MP4,"100","bytes -99/100","",None);
    partial_end_too_large(206,MP4,"100","bytes 0-99/99","",None);
    partial_exceeds_probe(206,MP4,"1000000","bytes 0-999999/1000000","",None);
    partial_unreported_total(206,MP4,"100","bytes 0-99/*","",None);
    partial_length_mismatch(206,MP4,"99",RANGE,"",None);
    partial_length_malformed(206,MP4,"bad",RANGE,"",None);
    partial_length_too_large(206,MP4,"101",RANGE,"",None);
    partial_encoding(206,MP4,"100",RANGE,"gzip",None);
    partial_html(206,"text/html","100",RANGE,"",None);
    partial_binary(206,"application/octet-stream","100",RANGE,"",None);
    partial_invalid_unit(206,MP4,"100","items 0-99/100","",None);
    partial_invalid_end(206,MP4,"100","bytes 0-?/100","",None);
    partial_limit_overflow(206,MP4,"100","bytes 0-99/18446744073709551616","",None);
    partial_negative_length(206,MP4,"100","bytes 0-99/-7","",None);
    unsatisfied_range(416,MP4,"100",RANGE,"",None);
    redirect_with_size(302,MP4,"100",RANGE,"",None);
    error_with_range(500,MP4,"100",RANGE,"",None);
}

fn atom(tag: &[u8; 4], bytes: &[u8], extended: bool) -> Vec<u8> {
    let mut data = Vec::new();
    let size = if extended { 1 } else { 8 + bytes.len() as u32 };
    data.extend_from_slice(&size.to_be_bytes());
    data.extend_from_slice(tag);
    if extended {
        data.extend_from_slice(&(16 + bytes.len() as u64).to_be_bytes());
    }
    data.extend_from_slice(bytes);
    data
}
fn track(tag: &[u8; 4], extended: bool, prefix: &[u8]) -> Vec<u8> {
    let hdlr = atom(b"hdlr", &[&[0; 8][..], tag, &[0; 12]].concat(), extended);
    let mdia = atom(b"mdia", &hdlr, extended);
    atom(b"trak", &[prefix, &mdia].concat(), extended)
}

fn prefix(version: u8, scale: u32, ticks: u64, bytes: u64, expected: Option<u64>) {
    let mut header = vec![version];
    header.resize(if version == 1 { 20 } else { 12 }, 0);
    header.extend_from_slice(&scale.to_be_bytes());
    if version == 1 {
        header.extend_from_slice(&ticks.to_be_bytes());
    } else {
        header.extend_from_slice(&(ticks as u32).to_be_bytes());
    }
    let movie = atom(b"moov", &atom(b"mvhd", &header, false), true);
    assert_eq!(super::music_prefix(&movie, bytes), expected);
    for i in 0..movie.len() {
        assert_eq!(super::music_prefix(&movie[..i], bytes), None);
    }
}
cases! { prefix;
    mp4_music_v0(0, 1000, 40000, 6000000, Some(2400000));
    mp4_music_v1(1, 100000000, 6000000000, 6000000, Some(1600000));
    mp4_music_unknown_version(2, 1000, 40000, 6000000, None);
    mp4_music_zero_scale(0, 0, 40000, 6000000, None);
    mp4_music_unknown_duration(1, 1000, u64::MAX, 6000000, None);
    mp4_music_short(0, 1000, 23999, 6000000, None);
    mp4_music_tiny(0, 1000, 40000, 300000, None);
    mp4_music_overflow(1, 1000, 40000, u64::MAX, None);
}

fn handlers(tags: &[&[u8; 4]], extended: bool, audio: Option<bool>) {
    let body = tags
        .iter()
        .flat_map(|t| track(t, extended, &[]))
        .collect::<Vec<_>>();
    let data = [
        atom(b"ftyp", b"isom\0\0\0\0", extended),
        atom(b"moov", &body, extended),
    ]
    .concat();
    assert_eq!(tracks(&data).map(|v| v.audio), audio);
}

cases! { handlers;
    multiplexed(&[b"vide",b"soun"],false,Some(true));
    audio_first(&[b"soun",b"vide"],false,Some(true));
    video_only(&[b"vide"],false,Some(false));
    music_file_is_not_video(&[b"soun"],false,None);
    metadata_only(&[b"meta"],false,None);
    empty_movie(&[],false,None);
    extended_muxed(&[b"vide",b"soun"],true,Some(true));
    extended_video(&[b"vide"],true,Some(false));
    extended_audio_only(&[b"soun"],true,None);
    extended_meta(&[b"meta"],true,None);
    extended_empty(&[],true,None);
    subtitles_do_not_imply_audio(&[b"vide",b"subt",b"text"],false,Some(false));
    ignore_metadata_before_video(&[b"meta",b"vide",b"soun"],true,Some(true));
    multiple_audio_tracks(&[b"vide",b"soun",b"soun"],false,Some(true));
    multiple_videos(&[b"vide",b"vide"],true,Some(false));
}

fn invalid(data: &[u8]) {
    assert!(tracks(data).is_none());
}

cases! { invalid;
    empty_stream(&[]);
    html_error(b"<html>soun</html>");
    short_size_word(&[0;3]);
    truncated_tag(b"\0\0\0\x08moo");
    header_larger_than_box(b"\0\0\0\x04ftyp");
    extended_box_too_small(b"\0\0\0\x01ftyp\0\0\0\0\0\0\0\x0c");
    extended_box_missing_size(b"\0\0\0\x01moov");
    extended_box_huge(b"\0\0\0\x01moov\xff\xff\xff\xff\xff\xff\xff\xff");
    file_type_alone(&atom(b"ftyp",b"isom",false));
    invalid_movie_payload(&atom(b"moov",b"bad",false));
    track_without_media(&atom(b"moov",&atom(b"trak",b"",false),false));
    truncated_track(&atom(b"moov",b"\0\0\x10\0trak",false));
    missing_handler(&atom(b"moov",&atom(b"trak",&atom(b"mdia",b"",false),false),false));
    no_handler_in_second_track(&atom(b"moov",&[track(b"vide",false,&[]),atom(b"trak",b"soun",false)].concat(),false));
    truncated_last_track_header(&atom(b"moov",&[track(b"vide",false,&[]), b"\0\0\x10\0trak".to_vec()].concat(),false));
}

#[test]
fn payload_and_user_data_do_not_prove_audio() {
    let fake = atom(b"udta", &track(b"soun", false, &[]), false);
    let movie = atom(b"moov", &[track(b"vide", false, &[]), fake].concat(), false);
    let file = [atom(b"mdat", b"hdlr soun", false), movie].concat();
    assert!(!tracks(&file).unwrap().audio);
}
#[test]
fn track_level_handler_is_not_a_media_handler() {
    let fake = atom(b"hdlr", b"\0\0\0\0\0\0\0\0soun", false);
    let file = atom(b"moov", &track(b"vide", false, &fake), false);
    assert!(!tracks(&file).unwrap().audio);
}
#[test]
fn incomplete_header_never_proves_silence() {
    let file = atom(
        b"moov",
        &[track(b"vide", true, &[]), track(b"soun", true, &[])].concat(),
        true,
    );
    for end in 0..file.len() {
        assert!(tracks(&file[..end]).is_none(), "truncated at {end}");
    }
    assert!(tracks(&file).unwrap().audio);
}

fn geometry(version: u8, w: u32, h: u32, expected: Option<(u32, u32)>) {
    let mut body = vec![0; if version == 1 { 88 } else { 76 }];
    body[0] = version;
    body.extend_from_slice(&(w << 16).to_be_bytes());
    body.extend_from_slice(&(h << 16).to_be_bytes());
    let head = atom(b"tkhd", &body, false);
    let file = atom(b"moov", &track(b"vide", false, &head), false);
    assert_eq!(tracks(&file).unwrap().dimensions, expected);
}
cases! { geometry;
    square(0,1080,1080,Some((1080,1080)));
    full_hd(1,1920,1080,Some((1920,1080)));
    long_portrait(1,720,1600,Some((720,1600)));
    maximum_geometry(0,16384,16384,Some((16384,16384)));
    width_missing(0,0,720,None);
    height_missing(1,720,0,None);
    oversized_width(1,16385,720,None);
    oversized_height(0,720,16385,None);
    unknown_track_version(2,1920,1080,None);
}
