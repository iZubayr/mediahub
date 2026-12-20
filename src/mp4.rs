//! Read a bounded MP4 header. A truncated moov box is inconclusive, never proof of silence.
use crate::{
    App,
    media::{Cdn, Item, Source, cdn_origin},
};
use reqwest::{StatusCode, header};
use std::time::Duration;

#[cfg(test)]
#[path = "spec/headers.rs"]
mod headers;
const PROBE_BYTES: usize = 256 * 1024;

fn take_box<'a>(input: &mut &'a [u8]) -> Option<(&'a [u8], &'a [u8])> {
    let name = input.get(4..8)?;
    let (size, offset) = match u32::from_be_bytes(input[..4].try_into().ok()?) {
        0 => return None, // The probe may end before EOF.
        1 => (
            usize::try_from(u64::from_be_bytes(input.get(8..16)?.try_into().ok()?)).ok()?,
            16,
        ),
        n => (n as usize, 8),
    };
    let payload = input.get(offset..size)?;
    *input = &input[size..];
    Some((name, payload))
}

fn find_box<'a>(mut input: &'a [u8], tag: &[u8; 4]) -> Option<&'a [u8]> {
    loop {
        let (name, payload) = take_box(&mut input)?;
        if name == tag {
            return Some(payload);
        }
    }
}
#[derive(Debug, PartialEq, Eq)]
struct Tracks {
    audio: bool,
    dimensions: Option<(u32, u32)>,
    mp4_bytes: Option<u64>,
}
fn tracks(input: &[u8]) -> Option<Tracks> {
    let mut moov = find_box(input, b"moov")?;
    let (mut video, mut audio, mut dimensions) = (false, false, None);
    while !moov.is_empty() {
        // A malformed sibling could be an audio track. It is not a clean end of list.
        let (name, trak) = take_box(&mut moov)?;
        if name != b"trak" {
            continue;
        }
        let mdia = find_box(trak, b"mdia")?;
        match find_box(mdia, b"hdlr")?.get(8..12)? {
            b"soun" => audio = true,
            b"vide" if !video => {
                video = true;
                dimensions = find_box(trak, b"tkhd").and_then(|h| {
                    let offset = match h.first()? {
                        0 => 76,
                        1 => 88,
                        _ => return None,
                    };
                    let w = u32::from_be_bytes(h.get(offset..offset + 4)?.try_into().ok()?) >> 16;
                    let h =
                        u32::from_be_bytes(h.get(offset + 4..offset + 8)?.try_into().ok()?) >> 16;
                    ((1..=16384).contains(&w) && (1..=16384).contains(&h)).then_some((w, h))
                });
            }
            _ => {}
        }
    }
    video.then_some(Tracks {
        audio,
        dimensions,
        mp4_bytes: None,
    })
}

// The length of a 206 response describes only the probe, not the whole video.
fn mp4_size(status: StatusCode, headers: &header::HeaderMap) -> Option<u64> {
    let mime = headers
        .get(header::CONTENT_TYPE)?
        .to_str()
        .ok()?
        .split(';')
        .next()?;
    if !mime.trim().eq_ignore_ascii_case("video/mp4")
        || headers
            .get(header::CONTENT_ENCODING)
            .is_some_and(|v| !v.as_bytes().eq_ignore_ascii_case(b"identity"))
    {
        return None;
    }
    let length = match headers.get(header::CONTENT_LENGTH) {
        Some(v) => Some(v.to_str().ok()?.parse::<u64>().ok()?),
        None => None,
    };
    if status == StatusCode::OK {
        return length.filter(|n| *n > 0);
    }
    if status != StatusCode::PARTIAL_CONTENT {
        return None;
    }
    let range = headers.get(header::CONTENT_RANGE)?.to_str().ok()?;
    let (last, total) = range.strip_prefix("bytes 0-")?.split_once('/')?;
    let total = total.parse().ok()?;
    let last = last.parse::<u64>().ok()?;
    (last < total && last < PROBE_BYTES as u64 && length.is_none_or(|len| len == last + 1))
        .then_some(total)
}

impl Tracks {
    fn apply(self, item: &mut Item) {
        item.audible = Some(self.audio);
        item.dimensions = self.dimensions;
        item.mp4_bytes = self.mp4_bytes;
    }
}
impl App {
    async fn inspect_tracks(&self, url: &str) -> Option<Tracks> {
        tokio::time::timeout(Duration::from_secs(5), async {
            let range = format!("bytes=0-{}", PROBE_BYTES - 1);
            let mut r = self.cdn_response(url, Some(&range)).await.ok()?;
            let mut bytes = Vec::new();
            while let Some(chunk) = r.chunk().await.ok()? {
                bytes.extend_from_slice(&chunk[..chunk.len().min(PROBE_BYTES - bytes.len())]);
                if let Some(mut v) = tracks(&bytes) {
                    v.mp4_bytes = mp4_size(r.status(), r.headers());
                    return Some(v);
                }
                if bytes.len() >= PROBE_BYTES {
                    break;
                }
            }
            None
        })
        .await
        .ok()
        .flatten()
    }
    async fn recovery(&self, s: &Source) -> Option<(String, Tracks)> {
        let r = self
            .http
            .get(format!("https://instagramfix.com/videos/{}/1", s.code))
            .timeout(Duration::from_secs(8))
            .header(header::RANGE, "bytes=0-0")
            .header(header::USER_AGENT, "TelegramBot (like TwitterBot)")
            .send()
            .await
            .ok()?;
        if !r.status().is_redirection() {
            return None;
        }
        let url = r.headers().get(header::LOCATION)?.to_str().ok()?;
        if cdn_origin(url) != Some(Cdn::Instagram) {
            return None;
        }
        let meta = self.inspect_tracks(url).await?;
        meta.audio.then(|| (url.to_owned(), meta))
    }
    pub async fn inspect_post_videos(&self, s: &Source, items: &mut [Item]) {
        let single = items.len() == 1;
        // Probe a few carousel headers together, keeping each result in its original slot.
        for batch in items.chunks_mut(3) {
            let videos = batch.iter_mut().filter(|item| item.video);
            futures_util::future::join_all(videos.map(|it| self.inspect_video(s, it, single)))
                .await;
        }
    }
    async fn inspect_video(&self, s: &Source, it: &mut Item, single: bool) {
        if let Some(meta) = self.inspect_tracks(&it.url).await {
            meta.apply(it);
        }
        if it.audible != Some(false) {
            return;
        }
        for url in &it.alternatives {
            if let Some(meta) = self.inspect_tracks(url).await.filter(|m| m.audio) {
                it.url = url.clone();
                meta.apply(it);
                return;
            }
        }
        if single
            && self.cfg.recovery
            && let Some((url, meta)) = self.recovery(s).await
        {
            it.url = url;
            meta.apply(it);
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn partial_response_reports_the_full_mp4_size_only() {
        let mut headers = header::HeaderMap::new();
        headers.insert(header::CONTENT_TYPE, "video/mp4".parse().unwrap());
        headers.insert(header::CONTENT_LENGTH, "262144".parse().unwrap());
        let partial = StatusCode::PARTIAL_CONTENT;
        assert_eq!(mp4_size(partial, &headers), None);
        assert_eq!(mp4_size(StatusCode::OK, &headers), Some(262144));
        headers.insert(
            header::CONTENT_RANGE,
            "bytes 0-262143/30000000".parse().unwrap(),
        );
        assert_eq!(mp4_size(partial, &headers), Some(30_000_000));
        headers.insert(header::CONTENT_TYPE, "image/jpeg".parse().unwrap());
        assert_eq!(mp4_size(partial, &headers), None);
    }
    fn atom(tag: &[u8], payload: &[u8]) -> Vec<u8> {
        [
            &((8 + payload.len()) as u32).to_be_bytes()[..],
            tag,
            payload,
        ]
        .concat()
    }
    #[test]
    fn incomplete_header_is_not_muted() {
        let track = |t: &[u8]| {
            atom(
                b"trak",
                &atom(b"mdia", &atom(b"hdlr", &[&[0u8; 8][..], t].concat())),
            )
        };
        let mute = atom(b"moov", &track(b"vide"));
        let mux = atom(b"moov", &[track(b"vide"), track(b"soun")].concat());
        assert_eq!(tracks(&mute).map(|m| m.audio), Some(false));
        assert_eq!(tracks(&mux).map(|m| m.audio), Some(true));
        assert_eq!(tracks(&mux[..mux.len() - 1]), None);
    }
    #[test]
    fn reads_portrait_dimensions_from_video_track() {
        for (version, offset) in [(0u8, 76), (1, 88)] {
            let mut header = vec![0u8; offset + 8];
            header[0] = version;
            header[offset..offset + 4].copy_from_slice(&(720u32 << 16).to_be_bytes());
            header[offset + 4..].copy_from_slice(&(1280u32 << 16).to_be_bytes());
            let video = atom(
                b"trak",
                &[
                    atom(b"tkhd", &header),
                    atom(b"mdia", &atom(b"hdlr", b"\0\0\0\0\0\0\0\0vide")),
                ]
                .concat(),
            );
            let meta = tracks(&atom(b"moov", &video)).unwrap();
            assert_eq!(meta.dimensions, Some((720, 1280)));
            assert!(!meta.audio);
        }
    }
}
