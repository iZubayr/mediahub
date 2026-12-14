//! Read a bounded MP4 header. A truncated moov box is inconclusive, never proof of silence.
use crate::{
    App,
    media::{Item, Source, cdn},
};
use reqwest::{StatusCode, header};
use std::time::Duration;
fn boxes<'a>(mut input: &'a [u8], tag: &'static [u8; 4]) -> impl Iterator<Item = &'a [u8]> {
    std::iter::from_fn(move || {
        loop {
            let size = u32::from_be_bytes(input.get(..4)?.try_into().ok()?) as usize;
            let name = input.get(4..8)?;
            let (size, offset) = match size {
                0 => return None,
                1 => (
                    usize::try_from(u64::from_be_bytes(input.get(8..16)?.try_into().ok()?)).ok()?,
                    16,
                ),
                n => (n, 8),
            };
            let payload = input.get(offset..size)?;
            input = &input[size..];
            if name == tag {
                return Some(payload);
            }
        }
    })
}
#[derive(Debug, PartialEq, Eq)]
struct Tracks {
    audio: bool,
    dimensions: Option<(u32, u32)>,
    mp4_bytes: Option<u64>,
}
fn tracks(input: &[u8]) -> Option<Tracks> {
    let moov = boxes(input, b"moov").next()?;
    let (mut video, mut audio, mut dimensions) = (false, false, None);
    for trak in boxes(moov, b"trak") {
        let mdia = boxes(trak, b"mdia").next()?;
        match boxes(mdia, b"hdlr").next()?.get(8..12)? {
            b"soun" => audio = true,
            b"vide" if !video => {
                video = true;
                dimensions = boxes(trak, b"tkhd").next().and_then(|h| {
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
    if !mime.trim().eq_ignore_ascii_case("video/mp4") {
        return None;
    }
    if status == StatusCode::OK {
        return headers
            .get(header::CONTENT_LENGTH)?
            .to_str()
            .ok()?
            .parse()
            .ok();
    }
    let range = headers.get(header::CONTENT_RANGE)?.to_str().ok()?;
    let (last, total) = range.strip_prefix("bytes 0-")?.split_once('/')?;
    let total = total.parse().ok()?;
    (last.parse::<u64>().ok()? < total).then_some(total)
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
            let mut r = self.cdn_response(url, Some("bytes=0-262143")).await.ok()?;
            let mut bytes = Vec::new();
            while let Some(chunk) = r.chunk().await.ok()? {
                bytes.extend_from_slice(&chunk[..chunk.len().min(262144 - bytes.len())]);
                if let Some(mut v) = tracks(&bytes) {
                    v.mp4_bytes = mp4_size(r.status(), r.headers());
                    return Some(v);
                }
                if bytes.len() >= 262144 {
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
        if !cdn(url) || url.starts_with("https://cdn.storysaver.org/") {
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
