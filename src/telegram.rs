use crate::{App, db::Job, media::*, state::hash};
use anyhow::{Context, Result, anyhow};
use futures_util::TryStreamExt;
use reqwest::{
    Body, Response,
    multipart::{Form, Part},
};
use serde_json::{Value, json};
use std::{io, path::Path, time::Duration};
use tokio::{fs::File, time::sleep};
use tokio_util::io::ReaderStream;

#[cfg(test)]
#[path = "spec/delivery.rs"]
mod delivery;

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
        && item.video
        && item.dimensions.is_some()
        && item
            .mp4_bytes
            .is_some_and(|n| n > 0 && n <= limit.min(20_000_000))
        && cdn_origin(&item.url) == Some(Cdn::Instagram)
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
        let text = escape(&self.text("media_caption").await);
        if self.setting("caption_link_enabled").await == 0 {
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
        hash(format!(
            "media:{version}:{}:{}:{}:{}:{}",
            self.cfg.bot,
            self.cfg.provider,
            s.link(),
            it.identity,
            it.kind()
        ))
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
    async fn upload(&self, j: &Job, s: &Source, r: &Resolved, index: usize) -> Result<()> {
        let mut it = r.items[index].clone();
        if !it.valid() {
            return Err(Problem::Expired.into());
        }
        let n = r.items.len();
        let kind = it.kind();
        let method = if it.video { "sendVideo" } else { "sendPhoto" };
        let mut caption = self.caption(s).await;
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
            return Ok(());
        }
        if can_send_url(&it, s, r.session, self.cfg.size)
            && let Some(sent) = self.send_video_url(&it.url, &fields).await?
        {
            if let Some(id) = id_of(&sent, kind) {
                self.put_file(&key, &id, kind, ttl).await;
            }
            return Ok(());
        }
        for attempt in 0..=self.cfg.retries {
            let response = match self.media_response(&it, None).await {
                Ok(r) => r,
                Err(Problem::Expired) if attempt == 0 && self.cfg.retries > 0 => {
                    self.metadata.remove(&s.link());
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
            let body = Body::wrap_stream(stream(response, self.cfg.size));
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
            match self.multipart(method, kind, part, &fields).await {
                Ok(msg) => {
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
        let res: Result<()> = async {
            let source = Source::parse(&j.source)?;
            let resolve = async {
                let src = self.canonical_source(&source).await?;
                let media = self
                    .resolve(&src, self.cfg.private_admin(j.user, j.chat))
                    .await?;
                Ok::<_, Problem>((src, media))
            };
            let checking = async {
                self.edit(j.chat, j.status, &self.text("checking").await)
                    .await;
            };
            let (resolved, ()) = tokio::join!(resolve, checking);
            let (src, r) = resolved?;
            if j.audio && (j.chat != j.user || !r.items.iter().any(|it| it.video)) {
                return Err(Problem::Audio.into());
            }
            for i in 0..r.items.len() {
                let text = self
                    .text("uploading")
                    .await
                    .replace("{index}", &(i + 1).to_string())
                    .replace("{total}", &r.items.len().to_string());
                self.edit(j.chat, j.status, &text).await;
                if j.audio {
                    if r.items[i].video {
                        self.audio_for(j.chat, &src, i, false, j.status).await?
                    }
                } else {
                    self.upload(j, &src, &r, i).await?
                }
            }
            Ok(())
        }
        .await;
        if let Err(err) = res {
            let reason = err.downcast_ref::<Problem>().copied();
            let msg=reason.map(Problem::message).unwrap_or("Telegram fayl yuborilganini tasdiqlamadi. Fayl kelmagan bo‘lsa, havolani qayta yuboring.");
            tracing::warn!(?reason,job=%j.id,"delivery failed");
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
