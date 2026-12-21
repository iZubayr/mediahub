//! Response boundaries from test_streaming_delivery and test_music_recognize_worker.
use super::{bounded, validate_cdn, validate_media};
use crate::{
    media::Problem::{self, *},
    telegram::stream,
};
use axum::http::Response;
use futures_util::{TryStreamExt, stream as futures};
use reqwest::Body;
use std::io;

fn response(
    status: u16,
    mime: &str,
    extra: &[(&str, &str)],
    video: bool,
    range: bool,
    expected: Option<Problem>,
) {
    let mut r = Response::builder().status(status);
    if !mime.is_empty() {
        r = r.header("Content-Type", mime);
    }
    for (k, v) in extra {
        r = r.header(*k, *v);
    }
    let r = r.body("video").unwrap().into();
    let result = validate_cdn(&r, 1024).and_then(|_| validate_media(&r, video, range));
    assert_eq!(result.err(), expected);
}
const MP4: &str = "video/mp4";
cases! {response;
    full_video(200,MP4,&[],true,false,None);
    binary_without_mime(200,"",&[],true,false,None);
    cdn_octet_stream(200,"application/octet-stream",&[],true,false,None);
    full_after_range(200,MP4,&[],true,true,None);
    partial_probe(206,MP4,&[("Content-Range","bytes 0-4/10")],true,true,None);
    partial_download(206,MP4,&[],true,false,Some(Unavailable));
    partial_photo(206,"image/jpeg",&[],false,false,Some(Unavailable));
    range_under_ok(200,MP4,&[("Content-Range","bytes 0-4/10")],true,false,Some(Unavailable));
    unexpected_encoding(200,MP4,&[("Content-Encoding","gzip")],true,false,Some(Unavailable));
    identity_encoding(200,MP4,&[("Content-Encoding","identity")],true,false,None);
    login_page(200,"text/html; charset=UTF-8",&[],true,false,Some(Missing));
    mixed_case_login_page(200,"Text/HTML",&[],false,false,Some(Missing));
    error_json(200,"application/json",&[],false,false,Some(Missing));
    api_problem(200,"application/problem+json",&[],true,false,Some(Missing));
    mixed_case_json(200,"application/JSON",&[],true,false,Some(Missing));
    thumbnail_instead_of_clip(200,"image/jpeg",&[],true,false,Some(Missing));
    image_probe_for_clip(206,"IMAGE/JPEG",&[],true,true,Some(Missing));
    legitimate_photo(200,"image/jpeg",&[],false,false,None);
    legitimate_png(200,"image/png",&[],false,false,None);
    plain_text(200,"text/plain",&[],true,false,Some(Missing));
    manifest(200,"application/vnd.apple.mpegurl",&[],true,false,Some(Missing));
    dash_manifest(200,"application/dash+xml",&[],true,false,Some(Missing));
    no_content(204,"",&[],true,false,Some(Unavailable));
    redirect(302,MP4,&[("Location","https://elsewhere.example/")],true,false,Some(Unavailable));
    not_modified(304,"",&[],true,false,Some(Unavailable));
    forbidden(403,"text/html",&[],true,false,Some(Expired));
    gone(410,"",&[],true,false,Some(Expired));
    missing(404,"",&[],false,false,Some(Expired));
    throttled(429,"application/json",&[],true,false,Some(Limited));
    invalid_range(416,MP4,&[],true,true,Some(Unavailable));
    cdn_error(500,"text/plain",&[],true,false,Some(Unavailable));
    cdn_unavailable(503,"",&[],false,false,Some(Unavailable));
}

fn chunks(lengths: &[usize]) -> reqwest::Response {
    let data: Vec<_> = lengths
        .iter()
        .enumerate()
        .map(|(i, &n)| Ok::<_, io::Error>(vec![i as u8; n]))
        .collect();
    Response::new(Body::wrap_stream(futures::iter(data))).into()
}
async fn relay(lengths: &[usize], max: usize, allowed: bool) {
    let input = chunks(lengths);
    assert_eq!(input.content_length(), None);
    let r = stream(input, max as u64).try_collect::<Vec<_>>().await;
    let buffered = bounded(chunks(lengths), max).await;
    if allowed {
        let bytes = r.unwrap().concat();
        assert_eq!(bytes.len(), lengths.iter().sum::<usize>());
        assert_eq!(bytes, buffered.unwrap());
        let mut offset = 0;
        for (i, &n) in lengths.iter().enumerate() {
            assert!(bytes[offset..offset + n].iter().all(|&b| b == i as u8));
            offset += n;
        }
    } else {
        assert!(r.is_err());
        assert_eq!(buffered, Err(Size));
    }
}
async_cases! {relay;
    single_chunk(&[19],20,true);
    exact_size(&[4,4],8,true);
    uneven_chunks(&[1,5,7,3],16,true);
    embedded_empty_chunks(&[0,1,0,2],3,true);
    zero_budget(&[1],0,false);
    oversized_first_chunk(&[1025],1024,false);
    oversized_final_byte(&[1000,24,1],1024,false);
    shazam_reply_limit(&[128<<10,128<<10],256<<10,true);
    shazam_reply_above_limit(&[256<<10,2],256<<10,false);
    telegram_reply_above_limit(&[1<<20,1<<20,1],2<<20,false);
    many_chunks(&[1024;128],128<<10,true);
}

#[tokio::test]
async fn interrupted_body_never_completes_as_an_empty_upload() {
    let source = vec![Ok(vec![1u8; 8]), Err(io::Error::other("secret signed URL"))];
    let r = Response::new(Body::wrap_stream(futures::iter(source))).into();
    let err = stream(r, 128).try_collect::<Vec<_>>().await.unwrap_err();
    assert!(!err.to_string().contains("secret"));
}

#[tokio::test]
async fn relay_emits_before_final_chunk() {
    let (tx, rx) = tokio::sync::oneshot::channel::<Vec<u8>>();
    let body = Body::wrap_stream(
        futures::once(async { Ok::<_, io::Error>(vec![1]) })
            .chain(futures::once(async move { Ok(rx.await.unwrap()) })),
    );
    let r = Response::new(body).into();
    use futures_util::StreamExt;
    let mut s = Box::pin(stream(r, 5));
    let first = tokio::time::timeout(std::time::Duration::from_secs(1), s.try_next())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    assert_eq!(&first[..], &[1]);
    tx.send(vec![2, 3]).unwrap();
    assert_eq!(s.try_collect::<Vec<_>>().await.unwrap().concat(), [2, 3]);
}
