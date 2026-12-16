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

#[derive(Debug)]
pub struct Rejected(pub u16, pub u64);
impl std::fmt::Display for Rejected {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Telegram {}", self.0)
    }
}
impl std::error::Error for Rejected {}
async fn answer(r: Response) -> Result<Value> {
    let status = r.status().as_u16();
    let v: Value = serde_json::from_slice(&crate::extract::bounded(r, 2 << 20).await?)?;
    if v["ok"] != true {
        return Err(Rejected(
            v["error_code"].as_u64().unwrap_or(status as u64) as u16,
            v["parameters"]["retry_after"].as_u64().unwrap_or(1),
        )
        .into());
    }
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
    f["file_id"].as_str().map(str::to_owned)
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
        && item.video
        && item.dimensions.is_some()
        && item
            .mp4_bytes
            .is_some_and(|n| n > 0 && n <= limit.min(20_000_000))
        && cdn(&item.url)
        && !item.url.starts_with("https://cdn.storysaver.org/")
        && !item.url.starts_with("https://p-w.insnoop.com/")
}
struct Delivery<'a> {
    source: &'a Source,
    media: &'a Resolved,
    caption: &'a str,
    started: Instant,
    ready: Duration,
}

impl Delivery<'_> {
    // Emit only fixed labels, counts and monotonic timing. Never include a
    // post code, a chat identifier, a URL or a Telegram response body.
    fn accepted(
        &self,
        index: usize,
        route: &'static str,
        first: Option<Instant>,
        api: Option<Instant>,
        bytes: Option<u64>,
        url_rejected: bool,
    ) {
        if self.media.session {
            return;
        }
        let end = Instant::now();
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
            api_start_ms = api.map(|t| t.duration_since(self.started).as_millis() as u64),
            api_ms = api.map(|t| end.duration_since(t).as_millis() as u64),
            worker_ms = end.duration_since(self.started).as_millis() as u64,
            "media accepted"
        );
    }
}

impl App {
    pub async fn tg(&self, method: &str, body: Value) -> Result<Value> {
        call(&self.http, &self.telegram, method, body).await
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
        let (caption, enabled) = tokio::join!(
            self.text("media_caption"),
            self.setting("caption_link_enabled")
        );
        let text = escape(&caption);
        if enabled == 0 {
            return text;
        }
        format!(
            "<a href=\"{}\">{}</a>\n{text}",
            s.link(),
            escape(&self.text("media_caption_link_text").await)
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
            .http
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
    pub fn cache_key(&self, s: &Source, it: &Item) -> String {
        let version = if it.dimensions.is_some() { "v4" } else { "v3" };
        self.versioned_key(s, it, version)
    }
    pub(crate) fn versioned_key(&self, s: &Source, it: &Item, version: &str) -> String {
        hash(format!(
            "media:{version}:{}:{}:{}:{}:{}",
            self.cfg.bot,
            self.cfg.provider,
            s.link(),
            it.identity,
            it.kind()
        ))
    }
    // Inspection may change the dimension version. Check both possible
    // keys in one round trip, retaining the locked lookup before sending.
    pub(crate) async fn has_video_cache(&self, source: &Source, item: &Item) -> bool {
        let ttl = self.cfg.file_ttl;
        if ttl == 0 {
            return false;
        }
        sqlx::query_scalar::<_,bool>("SELECT EXISTS (SELECT 1 FROM mediahub_telegram_file_cache WHERE source_key IN ($1,$2) AND updated_at>now()-$3::bigint*interval '1 second' AND (expires_at IS NULL OR expires_at>now()))")
          .bind(self.versioned_key(source,item,"v4"))
          .bind(self.cache_key(source,item))
          .bind(ttl as i64)
          .fetch_one(&self.db).await.unwrap_or(false)
    }
    pub async fn get_file(&self, key: &str, ttl: u64) -> Option<String> {
        if ttl == 0 {
            return None;
        }
        sqlx::query_scalar("SELECT file_id FROM mediahub_telegram_file_cache WHERE source_key=$1 AND updated_at>now()-$2::bigint*interval '1 second' AND (expires_at IS NULL OR expires_at>now())")
        .bind(key).bind(ttl as i64).fetch_optional(&self.db).await.ok().flatten()
    }
    pub async fn put_file(&self, key: &str, id: &str, kind: &str, ttl: u64) {
        if ttl == 0 {
            return;
        }
        let _=sqlx::query("INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type,expires_at) VALUES ($1,$2,$3,now()+$4::bigint*interval '1 second') ON CONFLICT (source_key) DO UPDATE SET file_id=$2,media_type=$3,updated_at=now(),expires_at=EXCLUDED.expires_at")
            .bind(key).bind(id).bind(kind).bind(ttl as i64).execute(&self.db).await;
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
        let mut body = fields.clone();
        body[kind] = json!(id);
        match self.tg(method, body).await {
            Ok(_) => Ok(true),
            Err(e) if matches!(e.downcast_ref(), Some(Rejected(400, _))) => {
                let _ = sqlx::query(
                    "DELETE FROM mediahub_telegram_file_cache WHERE source_key=$1 AND file_id=$2",
                )
                .bind(key)
                .bind(id)
                .execute(&self.db)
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
        mut primed: Option<crate::mp4::Primed>,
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
        if it.video {
            set_video_fields(&mut fields, it.dimensions);
            if j.user == j.chat && !s.story() && it.audible != Some(false) {
                fields["reply_markup"] = crate::audio::buttons(s, index, self.cfg.music);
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
        // Let the first upload populate the Telegram file_id for concurrent requests.
        let _upload_guard = if ttl > 0 {
            Some(self.resolving.lock_for(&key).lock_owned().await)
        } else {
            None
        };
        if !it.valid() {
            return Err(Problem::Expired.into());
        }
        if self.cached(&key, ttl, method, kind, &fields).await? {
            delivery.accepted(index, "file_id", None, None, None, false);
            return Ok(());
        }
        let direct = primed.is_none() && can_send_url(&it, s, r.session, self.cfg.size);
        if direct {
            let api = Instant::now();
            if let Some(sent) = self.send_video_url(&it.url, &fields).await? {
                delivery.accepted(index, "url", None, Some(api), it.mp4_bytes, false);
                if let Some(id) = id_of(&sent, kind) {
                    self.put_file(&key, &id, kind, ttl).await;
                }
                return Ok(());
            }
        }
        for attempt in 0..=self.cfg.retries {
            let first = Arc::new(OnceLock::new());
            let reused = primed.is_some();
            let (len, body) = if let Some(prepared) = primed.take() {
                let _ = first.set(prepared.first_byte);
                prepared.body()
            } else {
                let response = match self.media_response(&it, None).await {
                    Ok(r) => r,
                    Err(Problem::Expired) if attempt == 0 && self.cfg.retries > 0 => {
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
                        continue;
                    }
                    Err(Problem::Unavailable) if attempt < self.cfg.retries => continue,
                    Err(e) => return Err(e.into()),
                };
                let len = response.content_length();
                let stamp = first.clone();
                let body =
                    Body::wrap_stream(stream(response, self.cfg.size).inspect_ok(move |chunk| {
                        if !chunk.is_empty() {
                            stamp.get_or_init(Instant::now);
                        }
                    }));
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
                        first.get().copied(),
                        Some(api),
                        len,
                        direct,
                    );
                    if let Some(id) = id_of(&msg, kind) {
                        self.put_file(
                            &key,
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
    pub async fn deliver(&self, j: &Job) -> bool {
        if j.interrupted {
            self.edit(
                j.chat,
                j.status,
                "Yuklash uzildi. Fayl kelmagan bo‘lsa, havolani qayta yuboring.",
            )
            .await;
            return false;
        }
        let started = Instant::now();
        let res: Result<()> = async {
            let source = Source::parse(&j.source)?;
            let resolve = async {
                let src = self.canonical_source(&source).await?;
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
                self.edit(j.chat, j.status, &self.text("checking").await)
                    .await;
            };
            let resolved = Self::with_progress(resolve, checking).await;
            let (src, r, mut primed, caption) = resolved?;
            let delivery = Delivery {
                source: &src,
                media: &r,
                caption: &caption,
                started,
                ready: started.elapsed(),
            };
            if j.audio && (j.chat != j.user || !r.items.iter().any(|it| it.video)) {
                return Err(Problem::Audio.into());
            }
            for i in 0..r.items.len() {
                let progress = async {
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
                        self.audio_for(j.chat, &src, i, false, j.status).await?
                    }
                } else {
                    Self::with_progress(self.upload(j, &delivery, i, primed.take()), progress)
                        .await?;
                }
            }
            Ok(())
        }
        .await;
        if let Err(err) = res {
            let reason = err.downcast_ref::<Problem>().copied();
            let msg=reason.map(Problem::message).unwrap_or("Telegram fayl yuborilganini tasdiqlamadi. Fayl kelmagan bo‘lsa, havolani qayta yuboring.");
            tracing::warn!(
                ?reason,
                worker_ms = started.elapsed().as_millis() as u64,
                "delivery failed"
            );
            self.edit(j.chat, j.status, msg).await;
            if matches!(reason, Some(Problem::Session | Problem::Tool) | None) {
                self.alert(msg).await
            }
            return false;
        }
        if !self.delete(j.chat, j.status).await {
            self.edit(j.chat, j.status, &self.text("done").await).await
        }
        true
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
                    ready: Duration::ZERO,
                };
                delivery.accepted(
                    0,
                    "multipart",
                    Some(started),
                    Some(started),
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
            "api_start_ms=",
            "api_ms=",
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
