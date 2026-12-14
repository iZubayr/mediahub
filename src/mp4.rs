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
fn has_audio(input: &[u8]) -> Option<bool> {
    let moov = boxes(input, b"moov").next()?;
    let mut video = false;
    for trak in boxes(moov, b"trak") {
        let mdia = boxes(trak, b"mdia").next()?;
        match boxes(mdia, b"hdlr").next()?.get(8..12)? {
            b"soun" => return Some(true),
            b"vide" => video = true,
            _ => {}
        }
    }
    video.then_some(false)
}
impl App {
    async fn sound(&self, url: &str) -> Option<bool> {
        tokio::time::timeout(Duration::from_secs(5), async {
            let mut r = self.cdn_response(url, Some("bytes=0-262143")).await.ok()?;
            let mut bytes = Vec::new();
            while let Some(chunk) = r.chunk().await.ok()? {
                bytes.extend_from_slice(&chunk[..chunk.len().min(262144 - bytes.len())]);
                if let Some(v) = has_audio(&bytes) {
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
    async fn recovery(&self, s: &Source) -> Option<String> {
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
        (self.sound(url).await == Some(true)).then(|| url.to_owned())
    }
    pub async fn ensure_audio(&self, s: &Source, items: &mut [Item]) -> Fetch<()> {
        let single = items.len() == 1;
        for it in items.iter_mut().filter(|v| v.video) {
            it.audible = self.sound(&it.url).await.or(it.audible);
            if it.audible != Some(false) {
                continue;
            }
            for url in &it.alternatives {
                if self.sound(url).await == Some(true) {
                    it.url = url.clone();
                    it.audible = Some(true);
                    break;
                }
            }
            if it.audible == Some(false)
                && single
                && self.cfg.recovery
                && let Some(url) = self.recovery(s).await
            {
                it.url = url;
                it.audible = Some(true)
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
        assert_eq!(has_audio(&mute), Some(false));
        assert_eq!(has_audio(&mux), Some(true));
        assert_eq!(has_audio(&mux[..mux.len() - 1]), None);
    }
}
