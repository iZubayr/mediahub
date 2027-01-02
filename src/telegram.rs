use crate::{App, db::Job, media::*, state::hash};
use anyhow::{Context, Result, anyhow};
use futures_util::TryStreamExt;
use reqwest::{
    Body, Response,
    multipart::{Form, Part},
};
use serde_json::{Value, json};
use std::{
    io,
    path::Path,
    sync::{Arc, OnceLock},
    time::{Duration, Instant},
};
use tokio::{fs::File, time::sleep};
use tokio_util::io::ReaderStream;

#[cfg(test)]
#[path = "spec/delivery.rs"]
mod delivery;

#[cfg(test)]
#[path = "spec/primed_delivery.rs"]
mod primed_delivery;

#[cfg(test)]
mod progress_completion_tests {
    use super::*;
    #[tokio::test]
    async fn slow_status_does_not_delay_delivery() {
        let result = tokio::time::timeout(
            Duration::from_millis(500),
            App::with_progress(async { 42 }, std::future::pending()),
        )
        .await
        .unwrap();
        assert_eq!(result, 42);
    }
    #[tokio::test]
    async fn finished_status_does_not_cancel_delivery() {
        let result = App::with_progress(
            async {
                tokio::time::sleep(Duration::from_millis(10)).await;
                7
            },
            async {},
        )
        .await;
        assert_eq!(result, 7);
    }
}

#[derive(Debug)]
pub struct Rejected(pub u16, pub u64);
impl std::fmt::Display for Rejected {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Telegram {}", self.0)
    }
}
impl std::error::Error for Rejected {}
// A cache outage must not consume the entire download or upload budget.
const FILE_CACHE_TIMEOUT: Duration = Duration::from_secs(2);
async fn answer(r: Response) -> Result<Value> {
    let status = r.status().as_u16();
    let v: Value = serde_json::from_slice(&crate::extract::bounded(r, 2 << 20).await?)?;
    if v["ok"] == false {
        return Err(Rejected(
            v["error_code"]
                .as_u64()
                .and_then(|code| u16::try_from(code).ok())
                .unwrap_or(status),
            v["parameters"]["retry_after"].as_u64().unwrap_or(1),
        )
        .into());
    }
    // A malformed reply is ambiguous. It must not confirm delivery or trigger a resend.
    anyhow::ensure!(
        (200..300).contains(&status) && v["ok"] == true && !v["result"].is_null(),
        "unconfirmed Telegram response"
    );
    Ok(v["result"].clone())
}
pub async fn call(http: &reqwest::Client, base: &str, method: &str, body: Value) -> Result<Value> {
    let r = http
        .post(format!("{base}/{method}"))
        .json(&body)
        .send()
        .await
        .map_err(|e| e.without_url())?;
    answer(r).await
}
pub fn stream(
    response: Response,
    max: u64,
) -> impl futures_util::Stream<Item = io::Result<axum::body::Bytes>> + Send {
    let mut received = 0;
    response
        .bytes_stream()
        .map_err(|_| io::Error::other("CDN read failed"))
        .and_then(move |b| {
            received += b.len() as u64;
            std::future::ready(if received > max {
                Err(io::Error::other("media too large"))
            } else {
                Ok(b)
            })
        })
}
pub fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}
fn field(v: &Value) -> String {
    v.as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| v.to_string())
}
fn id_of(v: &Value, kind: &str) -> Option<String> {
    let f = if kind == "photo" {
        v["photo"].as_array()?.last()?
    } else {
        &v[kind]
    };
    f["file_id"]
        .as_str()
        .filter(|id| !id.trim().is_empty())
        .map(str::to_owned)
}
fn set_video_fields(fields: &mut Value, dimensions: Option<(u32, u32)>) {
    fields["supports_streaming"] = json!(true);
    if let Some((width, height)) = dimensions {
        fields["width"] = json!(width);
        fields["height"] = json!(height);
    }
}
fn can_send_url(item: &Item, source: &Source, session: bool, limit: u64) -> bool {
    // Telegram's URL fetch has a smaller limit than multipart upload.
    !session
        && !source.story()
        && !source.scoped()
        && item.video
        && item.dimensions.is_some()
        && item
            .mp4_bytes
            .is_some_and(|n| n > 0 && n <= limit.min(20_000_000))
        && cdn_origin(&item.url) == Some(Cdn::Instagram)
}
#[derive(Default)]
struct BodyTiming {
    first: OnceLock<Instant>,
    last: OnceLock<Instant>,
}
impl BodyTiming {
    fn wrap(
        self: &Arc<Self>,
        chunks: impl futures_util::Stream<Item = io::Result<axum::body::Bytes>> + Send + 'static,
        len: Option<u64>,
    ) -> Body {
        let times = self.clone();
        let mut sent = 0u64;
        Body::wrap_stream(chunks.inspect_ok(move |chunk| {
            if !chunk.is_empty() {
                times.first.get_or_init(Instant::now);
                sent += chunk.len() as u64;
                if Some(sent) == len {
                    // reqwest has pulled the last media byte. Its socket
                    // buffers can still contain data at this point.
                    times.last.get_or_init(Instant::now);
                }
            }
        }))
    }
}
pub(crate) enum VideoCache {
    Miss,
    Legacy,
    Verified { key: String, id: String },
}

// An open stream or an already verified Telegram file belongs to one
// delivery. Neither can be reused as an Instagram resource by other routes.
pub(crate) enum Transfer {
    Stream(Box<crate::mp4::Primed>),
    File { key: String, id: String },
}

struct Delivery<'a> {
    source: &'a Source,
    media: &'a Resolved,
    caption: &'a str,
    started: Instant,
    received: Option<Instant>,
    ready: Duration,
}

impl Delivery<'_> {
    // Emit only fixed labels, counts and monotonic timing. Never include a
    // post code, a chat identifier, a URL or a Telegram response body.
    fn accepted(
        &self,
        index: usize,
        route: &'static str,
        body: Option<&BodyTiming>,
        api: Instant,
        bytes: Option<u64>,
        url_rejected: bool,
    ) {
        if self.media.session {
            return;
        }
        let end = Instant::now();
        let first = body.and_then(|t| t.first.get().copied());
        let last = body.and_then(|t| t.last.get().copied());
        let source = match self.source.kind.as_str() {
            "reel" => "reel",
            "stories" => "story",
            "tv" => "tv",
            _ => "post",
        };
        tracing::info!(
            source,
            route,
            item = index + 1,
            count = self.media.items.len(),
            format = self.media.items[index].kind(),
            metadata_hit = self.media.metadata_hit,
            url_rejected,
            bytes,
            ready_ms = self.ready.as_millis() as u64,
            first_body_ms = first.map(|t| t.duration_since(self.started).as_millis() as u64),
            api_start_ms = api.duration_since(self.started).as_millis() as u64,
            api_ms = end.duration_since(api).as_millis() as u64,
            body_feed_ms = last.map(|t| t.saturating_duration_since(api).as_millis() as u64),
            after_body_ms = last.map(|t| end.saturating_duration_since(t).as_millis() as u64),
            worker_ms = end.duration_since(self.started).as_millis() as u64,
            before_worker_ms = self
                .received
                .map(|t| self.started.saturating_duration_since(t).as_millis() as u64),
            webhook_to_api_ms = self
                .received
                .map(|t| end.saturating_duration_since(t).as_millis() as u64),
            "media accepted"
        );
    }
}

impl App {
    pub async fn tg(&self, method: &str, body: Value) -> Result<Value> {
        call(&self.telegram_http, &self.telegram, method, body).await
    }
    pub async fn say(&self, chat: i64, text: &str) -> Result<i64> {
        self.message(chat, text, Value::Null).await
    }
    pub async fn message(&self, chat: i64, text: &str, markup: Value) -> Result<i64> {
        let mut body =
            json!({"chat_id":chat,"text":text,"link_preview_options":{"is_disabled":true}});
        if !markup.is_null() {
            body["reply_markup"] = markup
        }
        self.tg("sendMessage", body).await?["message_id"]
            .as_i64()
            .context("missing message_id")
    }
    pub(crate) async fn status_notice(&self, chat: i64, id: i64, text: &str) {
        if id == 0 {
            let _ = self.say(chat, text).await;
        } else {
            self.edit(chat, id, text).await;
        }
    }
    // Offer a retry only before an upload starts. A lost Telegram reply
    // after the upload could otherwise lead to a duplicate delivery.
    async fn lookup_notice(&self, j: &Job, id: i64, reason: Problem) -> Option<()> {
        let src = Source::parse(&j.source).ok()?;
        if j.chat != j.user
            || j.audio
            || !matches!(src.kind.as_str(), "p" | "reel" | "tv")
            || src.code.len() > 11
        {
            return None;
        }
        let mut text = reason.message().to_owned();
        let button = match reason {
            Problem::Limited | Problem::Timeout | Problem::Unavailable => {
                let wait = self.public_worker.retry_after();
                if reason == Problem::Limited && wait > 0 {
                    text = format!(
                        "Instagram so‘rovlarni vaqtincha chekladi. {wait} soniyadan keyin qayta urinib ko‘ring."
                    );
                }
                let data = format!("retry:{}", j.id.simple());
                self.pending.put(
                    format!("{}:{data}", j.user),
                    src.link(),
                    wait.saturating_add(600),
                );
                json!({"text":"🔄 Qayta urinish","callback_data":data})
            }
            Problem::Audience | Problem::Login => {
                json!({"text":"Instagram’da ochish","url":src.link()})
            }
            _ => return None,
        };
        let markup = json!({"inline_keyboard":[[button]]});
        if id == 0 {
            let _ = self.message(j.chat, &text, markup).await;
        } else {
            let _ = self
                .tg(
                    "editMessageText",
                    json!({"chat_id":j.chat,"message_id":id,"text":text,"reply_markup":markup}),
                )
                .await;
        }
        Some(())
    }
    pub async fn edit(&self, chat: i64, id: i64, text: &str) {
        let _ = self
            .tg(
                "editMessageText",
                json!({"chat_id":chat,"message_id":id,"text":text}),
            )
            .await;
    }
    pub async fn delete(&self, chat: i64, id: i64) -> bool {
        self.tg("deleteMessage", json!({"chat_id":chat,"message_id":id}))
            .await
            .is_ok()
    }
    pub async fn caption(&self, s: &Source) -> String {
        let (caption, enabled, link_text) = tokio::join!(
            self.text("media_caption"),
            self.setting("caption_link_enabled"),
            self.text("media_caption_link_text")
        );
        let text = escape(&caption);
        if enabled == 0 {
            return text;
        }
        format!(
            "<a href=\"{}\">{}</a>\n{text}",
            s.link(),
            escape(&link_text)
        )
    }
    pub async fn multipart(
        &self,
        method: &str,
        kind: &str,
        part: Part,
        fields: &Value,
    ) -> Result<Value> {
        let mut form = Form::new();
        for (k, v) in fields.as_object().context("fields")? {
            if !v.is_null() {
                form = form.text(k.clone(), field(v))
            }
        }
        let r = self
            .telegram_http
            .post(format!("{}/{method}", self.telegram))
            .timeout(Duration::from_secs(self.cfg.upload))
            .multipart(form.part(kind.to_owned(), part))
            .send()
            .await
            .map_err(|e| e.without_url())?;
        answer(r).await
    }
    pub async fn send_audio(&self, path: &Path, fields: &Value, filename: &str) -> Result<String> {
        let file = File::open(path).await?;
        self.send_audio_file(file, fields, filename).await
    }

    pub(crate) async fn send_audio_file(
        &self,
        file: File,
        fields: &Value,
        filename: &str,
    ) -> Result<String> {
        let size = file.metadata().await?.len();
        if size == 0 || size > self.cfg.size {
            return Err(Problem::Size.into());
        }
        let part = Part::stream_with_length(Body::wrap_stream(ReaderStream::new(file)), size)
            .file_name(filename.to_owned())
            .mime_str("audio/mpeg")?;
        id_of(
            &self.multipart("sendAudio", "audio", part, fields).await?,
            "audio",
        )
        .context("audio file_id")
    }
    fn public_video_key(&self, s: &Source, it: &Item) -> Option<String> {
        // This key is only written for a known, audible MP4 accepted by
        // Telegram. A file_id by itself never authorizes access to a post.
        (matches!(s.kind.as_str(), "p" | "reel" | "tv")
            && s.code.len() <= 11
            && s.pk().is_some()
            && it.valid()
            && it.expires.is_none()
            && Self::same_video(s, it)
            && cdn_origin(&it.url) == Some(Cdn::Instagram))
        .then(|| {
            if it.alternatives.is_empty() {
                return Some(self.versioned_key(s, it, "v5-audio"));
            }
            // A cached low-resolution video cannot win before stream selection.
            let (w, h) = it.dimensions?;
            let bytes = it.mp4_bytes?;
            Some(self.versioned_key(s, it, &format!("v6-{w}-{h}-{bytes}")))
        })?
    }
    pub fn cache_key(&self, s: &Source, it: &Item) -> String {
        if it.audible == Some(true)
            && it.dimensions.is_some()
            && it
                .mp4_bytes
                .is_some_and(|n| (1..=self.cfg.size).contains(&n))
            && let Some(key) = self.public_video_key(s, it)
        {
            return key;
        }
        let version = if it.dimensions.is_some() { "v4" } else { "v3" };
        self.versioned_key(s, it, version)
    }
    pub(crate) fn versioned_key(&self, s: &Source, it: &Item, version: &str) -> String {
        // Only canonicalize posts when Instagram confirmed this video's
        // identity. An unrelated carousel slide or Story cannot share a key.
        let link = if s.kind == "p" && Self::same_video(s, it) {
            Self::video_alias(s).unwrap_or_else(|| s.link())
        } else {
            s.link()
        };
        hash(format!(
            "media:{version}:{}:{}:{}:{}:{}",
            self.cfg.bot,
            self.cfg.provider,
            link,
            it.identity,
            it.kind()
        ))
    }
    // Anonymous extraction already rechecked access. Never accept a legacy
    // row as proof of audio or use its URL as the current resource.
    pub(crate) async fn video_cache(&self, source: &Source, item: &Item) -> VideoCache {
        if self.cfg.file_ttl == 0 || !item.valid() || !item.video {
            return VideoCache::Miss;
        }
        let verified = self.public_video_key(source, item);
        let result = tokio::time::timeout(
            Duration::from_millis(250),
            sqlx::query_as::<_, (String, String)>(
                "SELECT source_key,file_id FROM mediahub_telegram_file_cache
                 WHERE source_key IN ($1,$2,$3) AND media_type='video'
                 AND updated_at>now()-$4::bigint*interval '1 second'
                 AND (expires_at IS NULL OR expires_at>now())
                 ORDER BY (source_key=$1) DESC LIMIT 1",
            )
            .bind(&verified)
            .bind(self.versioned_key(source, item, "v4"))
            .bind(self.versioned_key(source, item, "v3"))
            .bind(self.cfg.file_ttl as i64)
            .fetch_optional(&self.db),
        )
        .await;
        match result {
            Ok(Ok(Some((key, id)))) if verified.as_ref() == Some(&key) && !id.trim().is_empty() => {
                VideoCache::Verified { key, id }
            }
            Ok(Ok(Some(_))) => VideoCache::Legacy,
            _ => VideoCache::Miss,
        }
    }
    pub async fn get_file(&self, key: &str, ttl: u64) -> Option<String> {
        if ttl == 0 {
            return None;
        }
        tokio::time::timeout(FILE_CACHE_TIMEOUT,sqlx::query_scalar("SELECT file_id FROM mediahub_telegram_file_cache WHERE source_key=$1 AND updated_at>now()-$2::bigint*interval '1 second' AND (expires_at IS NULL OR expires_at>now())")
        .bind(key).bind(ttl as i64).fetch_optional(&self.db)).await.ok()?.ok()?
    }
    pub async fn put_file(&self, key: &str, id: &str, kind: &str, ttl: u64) {
        if ttl == 0 || id.trim().is_empty() {
            return;
        }
        let _=tokio::time::timeout(FILE_CACHE_TIMEOUT, sqlx::query("INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type,expires_at) VALUES ($1,$2,$3,now()+$4::bigint*interval '1 second') ON CONFLICT (source_key) DO UPDATE SET file_id=$2,media_type=$3,updated_at=now(),expires_at=EXCLUDED.expires_at")
            .bind(key).bind(id).bind(kind).bind(ttl as i64).execute(&self.db)).await;
    }
    pub async fn cached(
        &self,
        key: &str,
        ttl: u64,
        method: &str,
        kind: &str,
        fields: &Value,
    ) -> Result<bool> {
        let Some(id) = self.get_file(key, ttl).await else {
            return Ok(false);
        };
        self.send_file_id(key, &id, method, kind, fields).await
    }
    pub(crate) async fn send_file_id(
        &self,
        key: &str,
        id: &str,
        method: &str,
        kind: &str,
        fields: &Value,
    ) -> Result<bool> {
        if id.trim().is_empty() {
            return Ok(false);
        }
        let mut body = fields.clone();
        body[kind] = json!(id);
        match self.tg(method, body).await {
            Ok(_) => Ok(true),
            Err(e) if matches!(e.downcast_ref(), Some(Rejected(400, _))) => {
                let _ = tokio::time::timeout(FILE_CACHE_TIMEOUT, sqlx::query(
                    "DELETE FROM mediahub_telegram_file_cache WHERE source_key=$1 AND file_id=$2",
                )
                .bind(key)
                .bind(id)
                .execute(&self.db))
                .await;
                Ok(false)
            }
            Err(e) => Err(e),
        }
    }
    async fn send_video_url(&self, url: &str, fields: &Value) -> Result<Option<Value>> {
        let mut body = fields.clone();
        body["video"] = json!(url);
        match self.tg("sendVideo", body).await {
            Ok(sent) => Ok(Some(sent)),
            // A rejected URL can still work when streamed with the CDN referer.
            // Timeouts are ambiguous: never send another copy on those.
            Err(e) if matches!(e.downcast_ref(), Some(Rejected(400, _))) => Ok(None),
            Err(e) => Err(e),
        }
    }
    async fn upload(
        &self,
        j: &Job,
        delivery: &Delivery<'_>,
        index: usize,
        transfer: Option<Transfer>,
    ) -> Result<()> {
        let (s, r) = (delivery.source, delivery.media);
        let mut it = r.items[index].clone();
        if !it.valid() {
            return Err(Problem::Expired.into());
        }
        let n = r.items.len();
        let kind = it.kind();
        let method = if it.video { "sendVideo" } else { "sendPhoto" };
        let mut caption = delivery.caption.to_owned();
        if n > 1 {
            caption.push_str(&format!(" • {}/{n}", index + 1))
        }
        let mut fields = json!({"chat_id":j.chat,"caption":caption,"parse_mode":"HTML"});
        let mut rejected_id = None;
        let mut primed = match transfer {
            Some(Transfer::Stream(stream)) => Some(*stream),
            Some(Transfer::File { key, id }) => {
                if n != 1
                    || r.session
                    || self.cfg.file_ttl == 0
                    || self.public_video_key(s, &it).as_ref() != Some(&key)
                {
                    return Err(Problem::Invalid.into());
                }
                let mut saved = fields.clone();
                set_video_fields(&mut saved, None);
                if j.user == j.chat {
                    saved["reply_markup"] = self.video_buttons(j.user, s, index, true);
                }
                let api = Instant::now();
                if self.send_file_id(&key, &id, method, kind, &saved).await? {
                    delivery.accepted(index, "file_id", None, api, None, false);
                    return Ok(());
                }
                // A definite rejection is safe to retry. Inspect the fresh
                // Instagram rendition, never apply old dimensions to it.
                self.invalidate_media(s);
                rejected_id = Some(id);
                self.inspect_post_videos(s, std::slice::from_mut(&mut it))
                    .await;
                None
            }
            None => None,
        };
        if it.video {
            set_video_fields(&mut fields, it.dimensions);
            if j.user == j.chat && !s.story() {
                fields["reply_markup"] =
                    self.video_buttons(j.user, s, index, it.audible != Some(false));
            }
        }
        let ttl = if r.session || (s.story() && it.identity.is_empty()) || (!s.story() && n > 1) {
            0
        } else if let Some(until) = it.expires {
            self.cfg.story_ttl.min(until.saturating_sub(now()))
        } else {
            self.cfg.file_ttl
        };
        let key = self.cache_key(s, &it);
        // Only a cache miss should serialize uploads. Once we have a file_id,
        // separate chats can send it concurrently without queuing on the API.
        let _upload_guard = if ttl == 0 {
            None
        } else {
            let lock = self.resolving.lock_for(&key);
            let mut guard = lock.clone().lock_owned().await;
            if !it.valid() {
                return Err(Problem::Expired.into());
            }
            if let Some(id) = self
                .get_file(&key, ttl)
                .await
                .filter(|id| rejected_id.as_ref() != Some(id))
            {
                drop(guard);
                let api = Instant::now();
                if self.send_file_id(&key, &id, method, kind, &fields).await? {
                    delivery.accepted(index, "file_id", None, api, None, false);
                    return Ok(());
                }
                // Another requester may have replaced the rejected ID.
                guard = lock.lock_owned().await;
                if !it.valid() {
                    return Err(Problem::Expired.into());
                }
                if let Some(new) = self.get_file(&key, ttl).await.filter(|v| *v != id) {
                    let api = Instant::now();
                    if self.send_file_id(&key, &new, method, kind, &fields).await? {
                        delivery.accepted(index, "file_id", None, api, None, false);
                        return Ok(());
                    }
                }
            }
            Some(guard)
        };
        if !it.valid() {
            return Err(Problem::Expired.into());
        }
        let direct = (!self.cfg.stream_first || primed.is_none())
            && can_send_url(&it, s, r.session, self.cfg.size)
            && self.rejected_urls.get(&hash(&it.url)).is_none();
        if direct {
            let api = Instant::now();
            if let Some(sent) = self.send_video_url(&it.url, &fields).await? {
                delivery.accepted(index, "url", None, api, it.mp4_bytes, false);
                if let Some(id) = id_of(&sent, kind) {
                    self.remember_header(s, &it, ttl);
                    self.put_file(&key, &id, kind, ttl).await;
                }
                return Ok(());
            }
            // Only the exact signed URL was rejected. A refreshed URL gets
            // a fresh attempt. Neither timeouts nor 5xx reach this branch.
            self.rejected_urls.put(hash(&it.url), true, 30);
            tracing::info!(
                rejected_url_ms = api.elapsed().as_millis() as u64,
                "Telegram rejected video URL"
            );
        }
        for attempt in 0..=self.cfg.retries {
            let timing = Arc::new(BodyTiming::default());
            let reused = primed.is_some();
            let (len, body) = if let Some(prepared) = primed.take() {
                let _ = timing.first.set(prepared.first_byte);
                let (len, chunks) = prepared.chunks();
                (Some(len), timing.wrap(chunks, Some(len)))
            } else {
                let response = match self.media_response(&it, None).await {
                    Ok(r) => r,
                    Err(Problem::Expired)
                        if attempt == 0 && self.cfg.retries > 0 && !s.scoped() =>
                    {
                        self.invalidate_media(s);
                        let fresh = self
                            .resolve(s, self.cfg.private_admin(j.user, j.chat))
                            .await?;
                        let other = fresh.items.iter().enumerate().find(|(i, v)| {
                            v.kind() == kind
                                && if it.identity.is_empty() {
                                    *i == index && n == 1
                                } else {
                                    v.identity == it.identity
                                }
                        });
                        if fresh.session != r.session || other.is_none() {
                            return Err(Problem::Expired.into());
                        }
                        it = other.unwrap().1.clone();
                        if it.video {
                            for key in ["width", "height", "reply_markup"] {
                                fields.as_object_mut().unwrap().remove(key);
                            }
                            set_video_fields(&mut fields, it.dimensions);
                            if j.user == j.chat && !s.story() {
                                fields["reply_markup"] =
                                    self.video_buttons(j.user, s, index, it.audible != Some(false));
                            }
                        }
                        continue;
                    }
                    Err(Problem::Unavailable) if attempt < self.cfg.retries => continue,
                    Err(e) => return Err(e.into()),
                };
                let len = response.content_length();
                let body = timing.wrap(stream(response, self.cfg.size), len);
                (len, body)
            };
            let part = match len {
                Some(0) => return Err(Problem::Missing.into()),
                Some(n) => Part::stream_with_length(body, n),
                None => Part::stream(body),
            };
            let part = if it.video {
                part.file_name("instagram.mp4").mime_str("video/mp4")?
            } else {
                part.file_name("instagram.jpg").mime_str("image/jpeg")?
            };
            let api = Instant::now();
            match self.multipart(method, kind, part, &fields).await {
                Ok(msg) => {
                    delivery.accepted(
                        index,
                        if reused { "primed" } else { "multipart" },
                        Some(&timing),
                        api,
                        len,
                        direct,
                    );
                    if let Some(id) = id_of(&msg, kind) {
                        // The source may have been refreshed after a CDN expiry.
                        // Never certify a different upload using earlier facts.
                        if it.video && it.mp4_bytes != len {
                            it.mp4_bytes = None;
                        }
                        self.remember_header(s, &it, ttl);
                        self.put_file(
                            &self.cache_key(s, &it),
                            &id,
                            kind,
                            ttl.min(it.expires.unwrap_or(u64::MAX).saturating_sub(now())),
                        )
                        .await
                    }
                    return Ok(());
                }
                Err(err) => {
                    if let Some(&Rejected(429, wait)) = err.downcast_ref()
                        && wait <= 30
                        && attempt < self.cfg.retries
                    {
                        sleep(Duration::from_secs(wait)).await;
                        continue;
                    }
                    // A network error after upload may mean Telegram already delivered it.
                    return Err(err);
                }
            }
        }
        Err(anyhow!("upload failed"))
    }
    // Progress is best effort. Never keep a resolved source or an accepted
    // upload waiting for a slow edit. Scope the edit to this stage so that
    // no local task survives the final status update or deletion.
    async fn with_progress<T>(
        work: impl std::future::Future<Output = T>,
        edit: impl std::future::Future<Output = ()>,
    ) -> T {
        tokio::pin!(work);
        tokio::select! {
            biased;
            result = &mut work => result,
            _ = tokio::time::timeout(Duration::from_secs(2), edit) => work.await,
        }
    }
    #[cfg(test)]
    pub async fn deliver(&self, j: &Job) -> bool {
        self.deliver_claimed(j).await.unwrap()
    }
    pub(crate) async fn deliver_claimed(&self, j: &Job) -> Result<bool> {
        let received = self.arrivals.take(&j.id.to_string());
        if j.interrupted {
            self.status_notice(
                j.chat,
                j.status,
                "Yuklash uzildi. Fayl kelmagan bo‘lsa, havolani qayta yuboring.",
            )
            .await;
            return Ok(false);
        }
        let started = Instant::now();
        let mut resolving = true;
        let work = async {
            let source = Source::parse(&j.source)?;
            let resolve = async {
                let src = self.canonical_source(&source).await?;
                if src.scoped() && (j.user != j.chat || j.audio) {
                    return Err(Problem::DirectChat);
                }
                let mut primed = None;
                let lookup = self.resolve_inner(
                    &src,
                    self.cfg.private_admin(j.user, j.chat),
                    (!j.audio).then_some(&mut primed),
                );
                // Caption settings are independent of source discovery. Take
                // one snapshot for the entire carousel and preserve ordering.
                let caption = async {
                    if j.audio {
                        String::new()
                    } else {
                        self.caption(&src).await
                    }
                };
                let (media, caption) = tokio::try_join!(lookup, async { Ok(caption.await) })?;
                Ok::<_, Problem>((src, media, primed, caption))
            };
            let checking = async {
                if j.status == 0 {
                    return;
                }
                self.edit(j.chat, j.status, &self.text("checking").await)
                    .await;
            };
            let resolved = Self::with_progress(resolve, checking).await;
            let (src, r, mut primed, caption) = resolved?;
            resolving = false;
            let delivery = Delivery {
                source: &src,
                media: &r,
                caption: &caption,
                started,
                received,
                ready: started.elapsed(),
            };
            if j.audio && (j.chat != j.user || !r.items.iter().any(|it| it.video)) {
                return Err(Problem::Audio.into());
            }
            if j.claim.is_some() && !self.begin_dispatch(j).await? {
                tracing::warn!("media ownership changed before delivery");
                return Ok(false);
            }
            for i in 0..r.items.len() {
                let progress = async {
                    if j.status == 0 {
                        return;
                    }
                    let text = self
                        .text("uploading")
                        .await
                        .replace("{index}", &(i + 1).to_string())
                        .replace("{total}", &r.items.len().to_string());
                    self.edit(j.chat, j.status, &text).await;
                };
                if j.audio {
                    progress.await;
                    if r.items[i].video {
                        self.post_audio(j.chat, &src, i).await?
                    }
                } else {
                    Self::with_progress(self.upload(j, &delivery, i, primed.take()), progress)
                        .await?;
                }
            }
            if let Some(task) = self.reel_music_task(j, &src, &r) {
                tokio::spawn(task);
            }
            Ok::<_, anyhow::Error>(true)
        };
        let (res, status) = if j.status != 0 {
            (work.await, j.status)
        } else {
            tokio::pin!(work);
            tokio::select! {
                biased;
                result = &mut work => (result, 0),
                _ = sleep(self.cfg.progress_delay) => {
                    // Once a message is in flight, collect its ID for cleanup.
                    // The video keeps progressing while the Bot API responds.
                    tokio::join!(work, self.deferred_notice(j))
                }
            }
        };
        if matches!(&res, Ok(false)) {
            return Ok(false);
        }
        if let Err(err) = res {
            if err.is::<sqlx::Error>() {
                return Err(err);
            }
            // Reporting a terminal failure also closes the safe retry window.
            // Do not overwrite a newer worker's progress after losing a lease.
            if j.claim.is_some() && !self.begin_dispatch(j).await? {
                return Ok(false);
            }
            let reason = err.downcast_ref::<Problem>().copied();
            let msg=reason.map(Problem::message).unwrap_or("Telegram fayl yuborilganini tasdiqlamadi. Fayl kelmagan bo‘lsa, havolani qayta yuboring.");
            tracing::warn!(
                ?reason,
                worker_ms = started.elapsed().as_millis() as u64,
                "delivery failed"
            );
            if resolving
                && let Some(problem) = reason
                && self.lookup_notice(j, status, problem).await.is_some()
            {
                return Ok(false);
            }
            self.status_notice(j.chat, status, msg).await;
            if matches!(reason, Some(Problem::Session | Problem::Tool) | None) {
                self.alert(msg).await
            }
            return Ok(false);
        }
        if status != 0 && !self.delete(j.chat, status).await {
            self.edit(j.chat, status, &self.text("done").await).await
        }
        Ok(true)
    }
    async fn deferred_notice(&self, j: &Job) -> i64 {
        let Ok(Ok(id)) = tokio::time::timeout(Duration::from_secs(2), async {
            self.say(j.chat, &self.text("checking").await).await
        })
        .await
        else {
            return 0;
        };
        // Record the ID for heartbeats and interrupted-job recovery.
        let saved = tokio::time::timeout(Duration::from_secs(1), sqlx::query(
            "UPDATE mediahub_jobs SET status_message_id=$2 WHERE job_id=$1 AND claim_id=$3 AND status='processing' AND status_message_id=0"
        ).bind(j.id).bind(id).bind(j.claim).execute(&self.db)).await;
        if j.claim.is_some() && matches!(saved, Ok(Ok(ref update)) if update.rows_affected() == 0) {
            self.delete(j.chat, id).await;
            return 0;
        }
        id
    }
}

#[cfg(test)]
mod video_aspect_tests {
    use super::*;

    #[test]
    fn timings_exclude_identifiers_captions_and_private_sessions() {
        use std::io::{Read, Seek};
        let source = Source::post("reel", "sentinel_code").unwrap();
        let video = item(
            &json!({"video_url":"https://a.cdninstagram.com/sentinel_video.mp4"}),
            "reel",
        )
        .unwrap();
        let mut output = tempfile::tempfile().unwrap();
        let logs = tracing_subscriber::fmt()
            .with_ansi(false)
            .with_writer(std::sync::Mutex::new(output.try_clone().unwrap()))
            .finish();
        tracing::subscriber::with_default(logs, || {
            for session in [false, true] {
                let media = Resolved {
                    items: vec![video.clone()],
                    session,
                    metadata_hit: false,
                };
                let started = Instant::now();
                let delivery = Delivery {
                    source: &source,
                    media: &media,
                    caption: "sentinel_caption",
                    started,
                    received: Some(started),
                    ready: Duration::ZERO,
                };
                delivery.accepted(
                    0,
                    "multipart",
                    Some(&BodyTiming {
                        first: OnceLock::from(started),
                        last: OnceLock::from(started),
                    }),
                    started,
                    Some(4096),
                    true,
                );
            }
        });
        output.rewind().unwrap();
        let mut text = String::new();
        output.read_to_string(&mut text).unwrap();
        assert_eq!(text.matches("media accepted").count(), 1);
        for field in [
            "first_body_ms=",
            "worker_ms=",
            "before_worker_ms=",
            "webhook_to_api_ms=",
            "api_start_ms=",
            "api_ms=",
            "body_feed_ms=",
            "after_body_ms=",
            "metadata_hit=false",
            "bytes=4096",
            "url_rejected=true",
        ] {
            assert!(text.contains(field), "missing timing field {field}");
        }
        assert!(!text.contains("sentinel"));
    }

    #[test]
    fn url_delivery_requires_a_small_verified_public_post() {
        let reel = Source::post("reel", "B7").unwrap();
        let story = Source::parse("https://instagram.com/stories/user/123/").unwrap();
        let mut video = item(
            &json!({"video_url":"https://a.cdninstagram.com/v.mp4"}),
            "reel",
        )
        .unwrap();
        video.dimensions = Some((720, 1280));
        let max = 50 << 20;
        assert!(!can_send_url(&video, &reel, false, max));
        video.mp4_bytes = Some(20_000_000);
        assert!(can_send_url(&video, &reel, false, max));
        assert!(!can_send_url(&video, &reel, true, max));
        assert!(!can_send_url(&video, &story, false, max));
        assert!(!can_send_url(&video, &reel, false, 1 << 20));
        video.mp4_bytes = Some(20_000_001);
        assert!(!can_send_url(&video, &reel, false, max));
    }

    #[tokio::test]
    async fn only_explicit_url_rejection_allows_a_second_send() {
        use axum::{Json, Router, routing::post};
        let telegram = crate::regressions::server(Router::new().route(
            "/sendVideo",
            post(async |Json(body): Json<Value>| {
                Json(json!({"ok":false, "error_code":body["chat_id"]}))
            }),
        ))
        .await;
        let mut app = crate::regressions::app();
        std::sync::Arc::get_mut(&mut app.0).unwrap().telegram = telegram;
        let url = "https://example.cdninstagram.com/v.mp4";
        assert!(
            app.send_video_url(url, &json!({"chat_id":400}))
                .await
                .unwrap()
                .is_none()
        );
        for code in [403, 429, 500] {
            assert!(
                app.send_video_url(url, &json!({"chat_id":code}))
                    .await
                    .is_err()
            );
        }
    }

    #[test]
    fn telegram_gets_explicit_portrait_dimensions() {
        let mut fields = json!({"chat_id":42});
        set_video_fields(&mut fields, Some((720, 1280)));
        assert_eq!(fields["width"], 720);
        assert_eq!(fields["height"], 1280);
    }
}

#[cfg(test)]
mod progress_tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[tokio::test]
    async fn stalled_edit_never_holds_delivery_or_restarts_it() {
        let calls = AtomicUsize::new(0);
        let work = async {
            calls.fetch_add(1, Ordering::Relaxed);
            tokio::task::yield_now().await;
            42
        };
        let delivery = App::with_progress(work, std::future::pending());
        assert_eq!(
            tokio::time::timeout(Duration::from_millis(500), delivery)
                .await
                .unwrap(),
            42
        );
        assert_eq!(calls.load(Ordering::Relaxed), 1);
    }
    #[tokio::test]
    async fn completed_edit_does_not_cancel_or_repeat_upload() {
        let calls = AtomicUsize::new(0);
        let work = async {
            calls.fetch_add(1, Ordering::Relaxed);
            tokio::task::yield_now().await;
            Err::<(), _>("uncertain")
        };
        assert_eq!(App::with_progress(work, async {}).await, Err("uncertain"));
        assert_eq!(calls.load(Ordering::Relaxed), 1);
    }
}
