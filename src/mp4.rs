//! Read a bounded MP4 header. A truncated moov box is inconclusive, never proof of silence.
use crate::media::{Fetch, Problem};
use crate::{
    App,
    media::{Cdn, Item, Source, cdn_origin},
};
use axum::body::Bytes;
use reqwest::{StatusCode, header};
use std::time::{Duration, Instant};

#[cfg(test)]
#[path = "spec/headers.rs"]
mod headers;
#[cfg(test)]
#[path = "spec/recovery_latency.rs"]
mod recovery_latency;
const PROBE_BYTES: usize = 256 * 1024;
const RECOVERY_DELAY: Duration = Duration::from_millis(900);

#[derive(Clone)]
pub(crate) struct VerifiedHeader {
    dimensions: (u32, u32),
    bytes: u64,
}

impl App {
    // This stores no URL, cookie, file ID or authorization. A new anonymous
    // lookup must independently return the exact same signed CDN resource.
    fn header_key(&self, s: &Source, it: &Item) -> Option<String> {
        (self.cfg.resolve_ttl > 0
            && self.cfg.file_ttl > 0
            && matches!(s.kind.as_str(), "p" | "reel" | "tv")
            && it.valid()
            && it.audible != Some(false)
            && Self::same_video(s, it)
            && cdn_origin(&it.url) == Some(Cdn::Instagram))
        .then(|| crate::state::hash(format!("{}:{}", self.versioned_key(s, it, "v4"), it.url)))
    }
    pub(crate) fn remember_header(&self, s: &Source, it: &Item, ttl: u64) {
        if ttl > 0
            && it.audible == Some(true)
            && let (Some(dimensions), Some(bytes)) = (it.dimensions, it.mp4_bytes)
            && (1..=self.cfg.size).contains(&bytes)
            && let Some(key) = self.header_key(s, it)
        {
            self.video_headers
                .put(key, VerifiedHeader { dimensions, bytes }, ttl.min(300));
        }
    }
    pub(crate) fn reuse_header(&self, s: &Source, it: &mut Item) -> bool {
        let Some(meta) = self
            .header_key(s, it)
            .and_then(|k| self.video_headers.get(&k))
        else {
            return false;
        };
        it.dimensions = Some(meta.dimensions);
        it.mp4_bytes = Some(meta.bytes);
        it.audible = Some(true);
        true
    }
}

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

// A complete front-loaded movie header lets us estimate a useful first
// read. Variable bitrate means that only the decoder can confirm the sample.
pub(crate) fn music_prefix(header: &[u8], bytes: u64) -> Option<u64> {
    let movie = find_box(header, b"moov")?;
    let mvhd = find_box(movie, b"mvhd")?;
    let read32 = |start| -> Option<u32> {
        Some(u32::from_be_bytes(
            mvhd.get(start..start + 4)?.try_into().ok()?,
        ))
    };
    let (scale, ticks) = match mvhd.first()? {
        0 => (read32(12)?, u64::from(read32(16)?)),
        1 => (
            read32(20)?,
            u64::from_be_bytes(mvhd.get(24..32)?.try_into().ok()?),
        ),
        _ => return None,
    };
    let seconds = ticks.checked_div(u64::from(scale))?;
    if !(24..=3600).contains(&seconds) {
        return None;
    }
    // Budget four extra seconds for bitrate variation. Avoid an extra
    // decoder invocation when it could save less than 256 KiB.
    let target = bytes.checked_mul(16)?.div_ceil(seconds).max(256 * 1024);
    (bytes.saturating_sub(target) >= 256 * 1024).then_some(target)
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
                    let header = h;
                    let h =
                        u32::from_be_bytes(h.get(offset + 4..offset + 8)?.try_into().ok()?) >> 16;
                    let matrix = offset - 36;
                    let coeff = |i| {
                        i32::from_be_bytes(header[matrix + i..matrix + i + 4].try_into().unwrap())
                    };
                    let swap = matches!(
                        (coeff(0), coeff(4), coeff(12), coeff(16)),
                        (0, 65536, -65536, 0) | (0, -65536, 65536, 0)
                    );
                    ((1..=16384).contains(&w) && (1..=16384).contains(&h)).then_some(if swap {
                        (h, w)
                    } else {
                        (w, h)
                    })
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
    fn quality(&self) -> (u64, u64) {
        let (w, h) = self.dimensions.unwrap_or_default();
        (u64::from(w) * u64::from(h), self.mp4_bytes.unwrap_or(0))
    }
    fn improves(&self, item: &Item, limit: u64) -> bool {
        if !self.audio || self.mp4_bytes.is_some_and(|n| n == 0 || n > limit) {
            return false;
        }
        let current = Tracks {
            audio: item.audible == Some(true),
            dimensions: item.dimensions,
            mp4_bytes: item.mp4_bytes,
        };
        !current.audio || (self.dimensions.is_some() && self.quality() > current.quality())
    }
    fn apply(self, item: &mut Item) {
        item.audible = Some(self.audio);
        item.dimensions = self.dimensions;
        item.mp4_bytes = self.mp4_bytes;
    }
}
async fn probe_prefix(mut r: reqwest::Response) -> Option<Tracks> {
    let mut bytes = Vec::new();
    while let Some(chunk) = r.chunk().await.ok()? {
        bytes.extend_from_slice(&chunk[..chunk.len().min(PROBE_BYTES - bytes.len())]);
        if let Some(mut v) = tracks(&bytes) {
            v.mp4_bytes = mp4_size(r.status(), r.headers());
            return Some(v);
        }
        // A top-level mdat filling the rest of the probe leaves no
        // space for moov. Drop the range now so the normal streaming
        // fallback can start. Unknown tracks are not proof of silence.
        if bytes.len() >= PROBE_BYTES || mdat_end(&bytes).is_some_and(|end| end >= PROBE_BYTES) {
            break;
        }
    }
    None
}

// Candidates are distinct, ranked and limited by media::item. Keep priority
// even if a smaller rendition responds sooner. Album processing already
// uses up to three concurrent probes, so it only takes one slot per video.
async fn audible_variant<F, Fut>(
    urls: &[String],
    single: bool,
    mut probe: F,
) -> Option<(String, Tracks)>
where
    F: FnMut(String) -> Fut,
    Fut: Future<Output = Option<Tracks>>,
{
    use futures_util::{StreamExt, stream};
    let mut attempts = stream::iter(urls.iter().take(3).cloned().enumerate())
        .map(|(index, url)| {
            let check = probe(url.clone());
            async move { (index, url, check.await) }
        })
        .buffer_unordered(if single { 3 } else { 1 });
    let mut best = None;
    let mut rank = None;
    // A slow CDN must not hide an already verified higher quality variant.
    let budget = Duration::from_millis(if single { 1500 } else { 15000 });
    let _ = tokio::time::timeout(budget, async {
        while let Some((index, url, meta)) = attempts.next().await {
            if let Some(meta) = meta
                && meta.audio
            {
                let q = (meta.quality(), std::cmp::Reverse(index));
                if rank.is_none_or(|old| q > old) {
                    rank = Some(q);
                    best = Some((url, meta));
                }
                if !single {
                    break;
                }
            }
        }
    })
    .await;
    best
}

impl App {
    async fn inspect_tracks(&self, url: &str) -> Option<Tracks> {
        tokio::time::timeout(Duration::from_secs(5), async {
            let range = format!("bytes=0-{}", PROBE_BYTES - 1);
            let r = self.cdn_response(url, Some(&range)).await.ok()?;
            probe_prefix(r).await
        })
        .await
        .ok()
        .flatten()
    }
    fn reserve_recovery_read(&self) -> bool {
        // A single, shared limit across all media jobs, even under load.
        use std::sync::atomic::Ordering::Relaxed;
        let now = crate::media::now();
        let next = self.next_recovery_read.load(Relaxed);
        now >= next
            && self
                .next_recovery_read
                .compare_exchange(next, now.saturating_add(30), Relaxed, Relaxed)
                .is_ok()
    }
    async fn recovery_location(&self, endpoint: &str, delay: Duration) -> Option<String> {
        // Read only the redirect. No Instagram headers, cookies or bot token.
        let request = || async {
            let r = self
                .http
                .get(endpoint)
                .timeout(Duration::from_secs(8))
                .header(header::RANGE, "bytes=0-0")
                .header(header::USER_AGENT, "TelegramBot (like TwitterBot)")
                .send()
                .await
                .ok()?;
            if !matches!(r.status().as_u16(), 301 | 302 | 303 | 307 | 308) {
                return None;
            }
            let url = r.headers().get(header::LOCATION)?.to_str().ok()?;
            (cdn_origin(url) == Some(Cdn::Instagram)).then(|| url.to_owned())
        };
        // A completed response, including an error or rate limit, wins
        // immediately. A stalled request can overlap one read-only GET.
        // Never race two Telegram sends or two full video downloads.
        tokio::select! {
            biased;
            result=request()=>result,
            Some(url)=async {
                tokio::time::sleep(delay).await;
                if !self.reserve_recovery_read() {return None}
                tracing::info!("slow audio recovery redirect, starting one extra read");
                request().await
            }=>{
                tracing::info!("second audio recovery redirect completed first");
                Some(url)
            }
        }
    }
    async fn recovery(&self, s: &Source) -> Option<(String, Tracks)> {
        let started = Instant::now();
        let endpoint = format!("https://instagramfix.com/videos/{}/1", s.code);
        let url = self.recovery_location(&endpoint, RECOVERY_DELAY).await;
        let redirect_ms = started.elapsed().as_millis() as u64;
        let checking = Instant::now();
        let result = if let Some(url) = url
            && let Some(meta) = self.inspect_tracks(&url).await
            && meta.audio
        {
            Some((url, meta))
        } else {
            None
        };
        tracing::info!(
            redirect_ms,
            recovered_header_ms = checking.elapsed().as_millis() as u64,
            recovery_ms = started.elapsed().as_millis() as u64,
            recovered = result.is_some(),
            "public audio recovery"
        );
        result
    }
    pub async fn inspect_post_videos(&self, s: &Source, items: &mut [Item]) {
        self.inspect_videos(s, items, false).await;
    }
    pub(crate) async fn inspect_download_videos(&self, s: &Source, items: &mut [Item]) {
        self.inspect_videos(s, items, true).await;
    }
    async fn inspect_videos(&self, s: &Source, items: &mut [Item], download_only: bool) {
        let single = items.len() == 1;
        // Return a probe slot as soon as a video finishes. A slow header
        // should not stall the next batch, and photos need no slots.
        use futures_util::{StreamExt, stream};
        stream::iter(
            items
                .iter_mut()
                .filter(|it| it.video && (!download_only || self.can_replace_audio(it, single))),
        )
        .for_each_concurrent(3, |it| self.inspect_video(s, it, single))
        .await;
    }
    async fn inspect_video(&self, s: &Source, it: &mut Item, single: bool) {
        let start = Instant::now();
        let meta = self.inspect_tracks(&it.url).await;
        tracing::info!(
            primary_ms = start.elapsed().as_millis() as u64,
            primary_silent = meta.as_ref().map(|v| !v.audio),
            "public MP4 primary"
        );
        if let Some(meta) = meta {
            meta.apply(it);
        }
        if it.audible != Some(false) {
            if single {
                self.prefer_rendition(it).await;
            }
            return;
        }
        self.inspect_alternatives(s, it, single).await;
    }
    async fn inspect_alternatives(&self, s: &Source, it: &mut Item, single: bool) {
        let start = Instant::now();
        let alternate = audible_variant(&it.alternatives, single, |url| async move {
            self.inspect_tracks(&url)
                .await
                .filter(|m| m.mp4_bytes.is_none_or(|n| (1..=self.cfg.size).contains(&n)))
        })
        .await;
        tracing::info!(
            alternatives_ms = start.elapsed().as_millis() as u64,
            alternatives = it.alternatives.len(),
            found = alternate.is_some(),
            "public MP4 alternatives"
        );
        if let Some((url, meta)) = alternate {
            it.url = url;
            meta.apply(it);
            return;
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
/// Owned by a single job. Never put a socket or prefix in the metadata cache.
pub(crate) struct Primed {
    pub(crate) first_byte: std::time::Instant,
    prefix: Vec<u8>,
    overflow: Bytes,
    response: reqwest::Response,
    total: u64,
}
impl Primed {
    #[cfg(test)]
    pub(crate) fn fixture() -> Self {
        Self {
            first_byte: std::time::Instant::now(),
            prefix: b"fixture-".to_vec(),
            overflow: Bytes::from_static(b"mp4-"),
            response: reqwest::Response::from(axum::http::Response::new(b"bytes".to_vec())),
            total: 17,
        }
    }
    #[cfg(test)]
    pub(crate) fn body(self) -> (Option<u64>, reqwest::Body) {
        let (len, chunks) = self.chunks();
        (Some(len), reqwest::Body::wrap_stream(chunks))
    }
    pub(crate) fn chunks(
        self,
    ) -> (
        u64,
        impl futures_util::Stream<Item = std::io::Result<Bytes>> + Send,
    ) {
        use futures_util::StreamExt;
        let remaining = self.total - self.prefix.len() as u64 - self.overflow.len() as u64;
        let first = futures_util::stream::iter(
            [Bytes::from(self.prefix), self.overflow]
                .into_iter()
                .filter(|chunk| !chunk.is_empty())
                .map(Ok::<_, std::io::Error>),
        );
        let rest = futures_util::stream::try_unfold(
            (self.response, remaining),
            |(mut response, left)| async move {
                let chunk = response
                    .chunk()
                    .await
                    .map_err(|_| std::io::Error::other("CDN read failed"))?;
                match chunk {
                    Some(b) if b.len() as u64 <= left => {
                        let left = left - b.len() as u64;
                        Ok(Some((b, (response, left))))
                    }
                    None if left == 0 => Ok(None),
                    _ => Err(std::io::Error::other("CDN size mismatch")),
                }
            },
        );
        (self.total, first.chain(rest))
    }
}
// Only seek to the end of a declared top-level mdat. Never scan arbitrary
// payload for a moov signature, or trust unbounded sizes from the file.
fn mdat_end(prefix: &[u8]) -> Option<usize> {
    let mut pos = 0usize;
    for _ in 0..32 {
        let size = u32::from_be_bytes(prefix.get(pos..pos + 4)?.try_into().ok()?);
        let tag = prefix.get(pos + 4..pos + 8)?;
        if pos == 0 && (tag != b"ftyp" || size < 16) {
            return None;
        }
        if size < 8 {
            return None;
        }
        let next = pos.checked_add(size as usize)?;
        if tag == b"mdat" {
            return Some(next);
        }
        if !matches!(tag, b"ftyp" | b"free" | b"wide" | b"skip") {
            return None;
        }
        pos = next;
    }
    None
}
fn tail_start(prefix: &[u8], total: u64) -> Option<u64> {
    let next = mdat_end(prefix)?;
    let start = next as u64;
    let available = total.checked_sub(start)?;
    (next > prefix.len() && (8..=PROBE_BYTES as u64).contains(&available)).then_some(start)
}

impl App {
    async fn tail_tracks(
        &self,
        item: &Item,
        start: u64,
        total: u64,
        first: &header::HeaderMap,
    ) -> Fetch<Option<Tracks>> {
        let range = format!("bytes={start}-{}", total - 1);
        let tail = self.cdn_response(&item.url, Some(&range)).await?;
        if tail.status() != StatusCode::PARTIAL_CONTENT
            || tail
                .headers()
                .get(header::CONTENT_RANGE)
                .and_then(|v| v.to_str().ok())
                != Some(format!("bytes {start}-{}/{total}", total - 1).as_str())
            || tail
                .headers()
                .get(header::CONTENT_ENCODING)
                .is_some_and(|v| !v.as_bytes().eq_ignore_ascii_case(b"identity"))
            || mp4_size(StatusCode::OK, tail.headers()) != Some(total - start)
            || [header::ETAG, header::LAST_MODIFIED]
                .iter()
                .any(|k| first.get(k) != tail.headers().get(k))
        {
            return Err(Problem::Missing);
        }
        let data = crate::extract::bounded(tail, (total - start) as usize).await?;
        if data.len() as u64 != total - start {
            return Err(Problem::Unavailable);
        }
        Ok(tracks(&data))
    }
    fn can_replace_audio(&self, item: &Item, single: bool) -> bool {
        !item.alternatives.is_empty() || (single && self.cfg.recovery)
    }
    pub(crate) fn needs_audio_search(&self, item: &Item) -> bool {
        item.audible == Some(false) && self.can_replace_audio(item, true)
    }
    pub(crate) async fn prime_scoped(&self, item: &mut Item) -> Fetch<Option<Primed>> {
        let stream = match self.prime(item).await {
            Err(Problem::Missing) => None,
            result => result?,
        };
        if stream.is_none() {
            self.check_scoped_variants(item).await;
            Ok(None)
        } else if self.prefer_rendition(item).await {
            Ok(None)
        } else {
            Ok(stream)
        }
    }

    pub(crate) async fn check_scoped_variants(&self, item: &mut Item) {
        if let Some(meta) = self.inspect_tracks(&item.url).await {
            meta.apply(item);
        }
        self.prefer_rendition(item).await;
    }

    // Omitted dimensions on the direct MP4 formats make list order
    // unreliable. Reuse the primary socket unless a verified, audible
    // alternative wins. Timeouts keep the best result already available.
    async fn prefer_rendition(&self, item: &mut Item) -> bool {
        if item.alternatives.is_empty() {
            return false;
        }
        let current = &*item;
        let best = audible_variant(&current.alternatives, true, |url| async move {
            if cdn_origin(&url) != Some(Cdn::Instagram) || url == current.url {
                return None;
            }
            self.inspect_tracks(&url)
                .await
                .filter(|meta| meta.improves(current, self.cfg.size))
        })
        .await;
        if let Some((url, meta)) = best {
            item.alternatives.retain(|u| u != &url);
            item.alternatives
                .push(std::mem::replace(&mut item.url, url));
            meta.apply(item);
            return true;
        }
        false
    }
    pub(crate) async fn prepare_stream(
        &self,
        source: &Source,
        item: &mut Item,
        slot: &mut Option<Primed>,
    ) -> Fetch<bool> {
        let stream = match self.prime(item).await {
            Ok(Some(stream)) => stream,
            // A server can omit the length or reject a tail range. Before
            // any Telegram call the ordinary bounded probe is still safe.
            Ok(None) | Err(Problem::Missing) => return Ok(false),
            Err(Problem::Unavailable | Problem::Timeout) if self.cfg.retries > 0 => {
                return Ok(false);
            }
            Err(e) => return Err(e),
        };
        if self.needs_audio_search(item) {
            // A complete moov already established silence. Probe only the
            // alternatives, never attach the old body to a replacement URL.
            drop(stream);
            self.inspect_alternatives(source, item, true).await;
        } else if !self.prefer_rendition(item).await {
            *slot = Some(stream);
        }
        Ok(true)
    }
    async fn prime(&self, item: &mut Item) -> Fetch<Option<Primed>> {
        // The full GET is also our eventual upload source. Give it a
        // bounded first-byte window independent of the MP4 parsing budget.
        // reqwest still enforces the configured deadline over the whole GET.
        let start = Duration::from_secs(self.cfg.download.min(25));
        let (response, total, next) = tokio::time::timeout(start, async {
            let mut response = self.media_response(item, None).await?;
            if response.status() != StatusCode::OK
                || response.headers().contains_key(header::CONTENT_RANGE)
                || response
                    .headers()
                    .get(header::CONTENT_ENCODING)
                    .is_some_and(|v| !v.as_bytes().eq_ignore_ascii_case(b"identity"))
            {
                return Err(Problem::Missing);
            }
            let total = mp4_size(StatusCode::OK, response.headers()).ok_or(Problem::Missing)?;
            if total == 0 || total > self.cfg.size {
                return Err(Problem::Size);
            }
            let first = response.chunk().await.map_err(|_| Problem::Unavailable)?;
            Ok::<_, Problem>((response, total, first))
        })
        .await
        .map_err(|_| Problem::Timeout)??;
        self.read_prime(item, response, total, next).await
    }
    async fn read_prime(
        &self,
        item: &mut Item,
        mut response: reqwest::Response,
        total: u64,
        mut next: Option<Bytes>,
    ) -> Fetch<Option<Primed>> {
        tokio::time::timeout(Duration::from_secs(8), async {
            let first_byte = std::time::Instant::now();
            let mut prefix = Vec::new();
            while let Some(chunk) = next {
                if (prefix.len() + chunk.len()) as u64 > total {
                    return Err(Problem::Size);
                }
                // The network chunk may straddle our parsing limit. Keep
                // the remainder as a zero-copy slice for the same upload.
                let take = chunk.len().min(PROBE_BYTES - prefix.len());
                prefix.extend_from_slice(&chunk[..take]);
                if prefix.len() >= 8 && &prefix[4..8] != b"ftyp" {
                    return Err(Problem::Missing);
                }
                // A small file fits in this stream's existing probe budget.
                // Keep reading it instead of fetching its tail a second time.
                let found = if total > PROBE_BYTES as u64
                    && let Some(start) = tail_start(&prefix, total)
                {
                    let tail = self
                        .tail_tracks(item, start, total, response.headers())
                        .await?;
                    if tail.is_none() {
                        return Err(Problem::Missing);
                    }
                    tail
                } else {
                    tracks(&prefix)
                };
                if let Some(mut facts) = found {
                    if facts.dimensions.is_none() {
                        return Ok(None);
                    }
                    facts.mp4_bytes = Some(total);
                    facts.apply(item);
                    return Ok(Some(Primed {
                        first_byte,
                        prefix,
                        overflow: chunk.slice(take..),
                        response,
                        total,
                    }));
                }
                if prefix.len() == PROBE_BYTES {
                    return Ok(None);
                }
                next = response.chunk().await.map_err(|_| Problem::Unavailable)?;
            }
            if prefix.len() as u64 != total {
                return Err(Problem::Unavailable);
            }
            Ok(None)
        })
        .await
        .map_err(|_| Problem::Timeout)?
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn local_download_keeps_every_possible_audio_replacement() {
        let mut app = crate::regressions::app();
        let mut it = crate::media::item(
            &serde_json::json!({"video_url":"https://a.cdninstagram.com/one.mp4"}),
            "reel",
        )
        .unwrap();
        assert!(!app.can_replace_audio(&it, true));
        it.alternatives
            .push("https://a.cdninstagram.com/two.mp4".into());
        assert!(app.can_replace_audio(&it, true));
        assert!(app.can_replace_audio(&it, false));
        it.alternatives.clear();
        std::sync::Arc::get_mut(&mut app.0).unwrap().cfg.recovery = true;
        assert!(app.can_replace_audio(&it, true));
        assert!(!app.can_replace_audio(&it, false));
    }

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

    #[tokio::test]
    async fn probe_stops_at_split_mdat_header_when_moov_cannot_fit() {
        use futures_util::{StreamExt, stream};
        let mut prefix = atom(b"ftyp", b"isom0000");
        prefix.extend(atom(b"free", b""));
        let size = (PROBE_BYTES - prefix.len()) as u32;
        prefix.extend(size.to_be_bytes());
        prefix.extend(b"mda");
        let chunks = stream::iter([Ok::<_, std::io::Error>(prefix), Ok(vec![b't'])]).chain(
            stream::once(async { panic!("read unnecessary media payload") }),
        );
        let response = axum::http::Response::new(reqwest::Body::wrap_stream(chunks));
        assert_eq!(probe_prefix(response.into()).await, None);
    }

    #[tokio::test]
    async fn probe_keeps_reading_for_tail_metadata_within_budget() {
        let mut prefix = atom(b"ftyp", b"isom0000");
        prefix.extend(atom(b"mdat", b"moov inside samples"));
        let track = atom(b"trak", &atom(b"mdia", &atom(b"hdlr", b"12345678vide")));
        let tail = atom(b"moov", &track);
        let body = reqwest::Body::wrap_stream(futures_util::stream::iter([
            Ok::<_, std::io::Error>(prefix),
            Ok(tail),
        ]));
        let response = axum::http::Response::new(body);
        assert_eq!(
            probe_prefix(response.into()).await.map(|t| t.audio),
            Some(false)
        );
    }

    #[tokio::test]
    async fn small_tail_movie_reuses_the_original_response() {
        use futures_util::TryStreamExt;
        let app = crate::regressions::app();
        let mut header = vec![0; 84];
        header[76..80].copy_from_slice(&(720u32 << 16).to_be_bytes());
        header[80..84].copy_from_slice(&(1280u32 << 16).to_be_bytes());
        let video = atom(
            b"trak",
            &[
                atom(b"tkhd", &header),
                atom(b"mdia", &atom(b"hdlr", b"12345678vide")),
            ]
            .concat(),
        );
        let audio = atom(b"trak", &atom(b"mdia", &atom(b"hdlr", b"12345678soun")));
        let movie = atom(b"moov", &[video, audio].concat());
        let mut data = atom(b"ftyp", b"isom0000");
        let payload = vec![0; PROBE_BYTES - data.len() - 8 - movie.len()];
        data.extend(atom(b"mdat", &payload));
        data.extend(movie);
        assert_eq!(data.len(), PROBE_BYTES);

        let mut item = crate::media::item(
            &serde_json::json!({"video_url":"https://a.cdninstagram.com/v.mp4"}),
            "reel",
        )
        .unwrap();
        // No second request can succeed, even if the first chunk ends inside mdat.
        item.url = "offline".into();
        let response = axum::http::Response::new(data[32..].to_vec());
        let stream = app
            .read_prime(
                &mut item,
                response.into(),
                data.len() as u64,
                Some(Bytes::copy_from_slice(&data[..32])),
            )
            .await
            .unwrap()
            .unwrap();
        assert_eq!(item.dimensions, Some((720, 1280)));
        assert_eq!(item.audible, Some(true));
        let (length, body) = stream.body();
        assert_eq!(length, Some(data.len() as u64));
        let replay = axum::body::Body::new(body)
            .into_data_stream()
            .try_collect::<Vec<_>>()
            .await
            .unwrap();
        assert_eq!(replay.concat(), data);
    }

    #[test]
    fn bounded_tail_requires_exact_atom_boundary() {
        let mut data = atom(b"ftyp", b"isom0000");
        data.extend_from_slice(&10000u32.to_be_bytes());
        data.extend_from_slice(b"mdat");
        assert_eq!(tail_start(&data, 10116), Some(10016));
        assert_eq!(tail_start(&data, 10000), None);
        assert_eq!(tail_start(&data, 500000), None);
        data[20..24].copy_from_slice(b"moov");
        assert_eq!(tail_start(&data, 10116), None);
    }
    #[test]
    fn quarter_turn_uses_display_dimensions() {
        let mut h = vec![0; 84];
        h[44..48].copy_from_slice(&65536i32.to_be_bytes());
        h[52..56].copy_from_slice(&(-65536i32).to_be_bytes());
        h[76..80].copy_from_slice(&(1280u32 << 16).to_be_bytes());
        h[80..84].copy_from_slice(&(720u32 << 16).to_be_bytes());
        let video = atom(
            b"trak",
            &[
                atom(b"tkhd", &h),
                atom(b"mdia", &atom(b"hdlr", b"12345678vide")),
            ]
            .concat(),
        );
        assert_eq!(
            tracks(&atom(b"moov", &video)).unwrap().dimensions,
            Some((720, 1280))
        );
    }
    #[tokio::test]
    async fn large_chunk_keeps_tracks_and_replays_every_byte_once() {
        use futures_util::TryStreamExt;
        let app = crate::regressions::app();
        let mut header = vec![0; 84];
        header[76..80].copy_from_slice(&(720u32 << 16).to_be_bytes());
        header[80..84].copy_from_slice(&(1280u32 << 16).to_be_bytes());
        for audio in [false, true] {
            let mut data = atom(b"ftyp", b"isom0000");
            let mut movie = atom(
                b"trak",
                &[
                    atom(b"tkhd", &header),
                    atom(b"mdia", &atom(b"hdlr", b"12345678vide")),
                ]
                .concat(),
            );
            if audio {
                movie.extend(atom(
                    b"trak",
                    &atom(b"mdia", &atom(b"hdlr", b"12345678soun")),
                ));
            }
            data.extend(atom(b"moov", &movie));
            data.resize(PROBE_BYTES + 137, 19);
            let mut item = crate::media::item(
                &serde_json::json!({
                    "video_url":"https://a.cdninstagram.com/v.mp4"
                }),
                "reel",
            )
            .unwrap();
            let response = reqwest::Response::from(axum::http::Response::new(b"end".to_vec()));
            let total = data.len() as u64 + 3;
            let stream = app
                .read_prime(
                    &mut item,
                    response,
                    total,
                    Some(Bytes::copy_from_slice(&data)),
                )
                .await
                .unwrap()
                .unwrap();
            assert_eq!(stream.prefix.len(), PROBE_BYTES);
            assert_eq!(stream.overflow.len(), 137);
            assert_eq!(item.dimensions, Some((720, 1280)));
            assert_eq!(item.mp4_bytes, Some(total));
            assert_eq!(item.audible, Some(audio));
            assert!(!app.needs_audio_search(&item));
            item.alternatives
                .push("https://a.cdninstagram.com/alt.mp4".into());
            assert_eq!(app.needs_audio_search(&item), !audio);
            let (_, body) = stream.body();
            let bytes = axum::body::Body::new(body)
                .into_data_stream()
                .try_collect::<Vec<_>>()
                .await
                .unwrap()
                .concat();
            data.extend(b"end");
            assert_eq!(bytes, data);
        }
    }
    #[tokio::test]
    async fn oversized_inconclusive_header_does_not_change_metadata() {
        let app = crate::regressions::app();
        let mut data = atom(b"ftyp", b"isom0000");
        data.extend(atom(b"moov", &vec![0; PROBE_BYTES]));
        let mut item = crate::media::item(
            &serde_json::json!({
                "video_url":"https://a.cdninstagram.com/v.mp4", "has_audio":true
            }),
            "reel",
        )
        .unwrap();
        let response = reqwest::Response::from(axum::http::Response::new(Vec::<u8>::new()));
        assert!(
            app.read_prime(
                &mut item,
                response,
                data.len() as u64,
                Some(Bytes::from(data))
            )
            .await
            .unwrap()
            .is_none()
        );
        assert_eq!(item.audible, Some(true));
        assert_eq!(item.dimensions, None);
        assert_eq!(item.mp4_bytes, None);
    }

    #[tokio::test]
    async fn primed_replay_exact_and_abort() {
        use futures_util::TryStreamExt;
        for n in [5u64, 6, 7] {
            let response = reqwest::Response::from(axum::http::Response::new(b"def".to_vec()));
            let (_, body) = Primed {
                first_byte: std::time::Instant::now(),
                prefix: b"ab".to_vec(),
                overflow: Bytes::from_static(b"c"),
                response,
                total: n,
            }
            .body();
            let data = axum::body::Body::new(body)
                .into_data_stream()
                .try_collect::<Vec<_>>()
                .await;
            if n == 6 {
                assert_eq!(data.unwrap().concat(), b"abcdef")
            } else {
                assert!(data.is_err())
            }
        }
    }
}
