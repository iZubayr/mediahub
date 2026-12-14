//! Read a bounded MP4 header. A truncated moov box is inconclusive, never proof of silence.
use crate::{
    App,
    media::{Fetch, Item, Problem, Source, cdn},
};
use reqwest::header;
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
    (video || audio).then_some(Tracks { audio, dimensions })
}
impl App {
    async fn inspect_tracks(&self, url: &str) -> Option<Tracks> {
        tokio::time::timeout(Duration::from_secs(5), async {
            let mut r = self.cdn_response(url, Some("bytes=0-262143")).await.ok()?;
            let mut bytes = Vec::new();
            while let Some(chunk) = r.chunk().await.ok()? {
                bytes.extend_from_slice(&chunk[..chunk.len().min(262144 - bytes.len())]);
                if let Some(v) = tracks(&bytes) {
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
    pub async fn ensure_audio(&self, s: &Source, items: &mut [Item]) -> Fetch<()> {
        let single = items.len() == 1;
        for it in items.iter_mut().filter(|v| v.video) {
            if let Some(meta) = self.inspect_tracks(&it.url).await {
                it.audible = Some(meta.audio);
                it.dimensions = meta.dimensions;
            }
            if it.audible != Some(false) {
                continue;
            }
            for url in &it.alternatives {
                if let Some(meta) = self.inspect_tracks(url).await.filter(|m| m.audio) {
                    it.url = url.clone();
                    it.audible = Some(true);
                    it.dimensions = meta.dimensions;
                    break;
                }
            }
            if it.audible == Some(false)
                && single
                && self.cfg.recovery
                && let Some((url, meta)) = self.recovery(s).await
            {
                it.url = url;
                it.audible = Some(true);
                it.dimensions = meta.dimensions;
            }
            if it.audible == Some(false) {
                return Err(Problem::Audio);
            }
        }
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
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
