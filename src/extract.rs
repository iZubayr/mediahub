use crate::{
    App,
    media::*,
    telegram::{Transfer, VideoCache},
};
use anyhow::{Context, Result, ensure};
use reqwest::{Client, Response, header};
use serde_json::{Value, json};
use std::{
    path::Path,
    process::Stdio,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt, BufWriter},
    process::Command,
    time::timeout,
};
use uuid::Uuid;

#[cfg(test)]
#[path = "spec/transfer.rs"]
mod transfer;

#[cfg(test)]
#[path = "spec/provider.rs"]
mod provider;

/// A validated response can be paused at an audio sample boundary and
/// resumed without a second request. Full-file consumers always call finish.
pub(crate) struct MediaDownload {
    response: Response,
    file: BufWriter<tokio::fs::File>,
    first: Option<Instant>,
    expected: Option<u64>,
    max: u64,
    pub(crate) written: u64,
}

impl MediaDownload {
    pub(crate) async fn open(it: &Item, response: Response, path: &Path, max: u64) -> Result<Self> {
        ensure!(
            response.status() == reqwest::StatusCode::OK
                && !response.headers().contains_key(header::CONTENT_RANGE),
            Problem::Unavailable
        );
        let length = response.content_length();
        if let (Some(n), Some(expected)) = (length, it.mp4_bytes) {
            ensure!(n == expected, Problem::Missing);
        }
        let expected = length.or(it.mp4_bytes);
        ensure!(expected.is_none_or(|n| n <= max), Problem::Size);
        Ok(Self {
            response,
            file: BufWriter::with_capacity(128 * 1024, tokio::fs::File::create(path).await?),
            first: None,
            expected,
            max,
            written: 0,
        })
    }

    async fn next(&mut self) -> Result<Option<axum::body::Bytes>> {
        while let Some(chunk) = self.response.chunk().await.map_err(|e| e.without_url())? {
            if chunk.is_empty() {
                continue;
            }
            self.first.get_or_insert_with(Instant::now);
            self.written += chunk.len() as u64;
            ensure!(self.written <= self.max, Problem::Size);
            ensure!(
                self.expected.is_none_or(|n| self.written <= n),
                Problem::Missing
            );
            self.file.write_all(&chunk).await?;
            return Ok(Some(chunk));
        }
        Ok(None)
    }

    pub(crate) async fn has_prefix(&mut self) -> Result<bool> {
        const HEADER: usize = 256 * 1024;
        let Some(bytes) = self
            .response
            .content_length()
            .filter(|&n| n >= 2 * HEADER as u64)
        else {
            return Ok(false);
        };
        let mut header = Vec::with_capacity(HEADER);
        while header.len() < HEADER {
            let chunk = self.next().await?.ok_or(Problem::Missing)?;
            header.extend_from_slice(&chunk[..chunk.len().min(HEADER - header.len())]);
        }
        let Some(target) = crate::mp4::music_prefix(&header, bytes) else {
            return Ok(false);
        };
        while self.written < target {
            self.next().await?.ok_or(Problem::Missing)?;
        }
        self.file.flush().await?;
        Ok(self.written < bytes)
    }

    pub(crate) async fn finish(mut self) -> Result<(u64, Instant)> {
        while self.next().await?.is_some() {}
        ensure!(
            self.expected.is_none_or(|n| self.written == n),
            Problem::Missing
        );
        self.file.flush().await?;
        Ok((self.written, self.first.ok_or(Problem::Missing)?))
    }
}

pub async fn bounded(mut r: Response, max: usize) -> Fetch<Vec<u8>> {
    if r.content_length().is_some_and(|v| v > max as u64) {
        return Err(Problem::Size);
    }
    let mut bytes = Vec::new();
    while let Some(buf) = r.chunk().await.map_err(|_| Problem::Unavailable)? {
        if bytes.len() + buf.len() > max {
            return Err(Problem::Size);
        }
        bytes.extend_from_slice(&buf);
    }
    Ok(bytes)
}
pub(crate) fn isolated_child(cmd: &mut Command) -> &mut Command {
    // Never inherit the bot's credentials or read user-level downloader config.
    for (k, _) in std::env::vars_os() {
        let n = k.to_string_lossy();
        if n.starts_with("TELEGRAM_")
            || n.starts_with("ALWAYSDATA_")
            || n.contains("COOKIE")
            || n == "DATABASE_URL"
        {
            cmd.env_remove(k);
        }
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
}
pub async fn execute(cmd: &mut Command, seconds: u64, cap: usize) -> Fetch<Vec<u8>> {
    let mut child = isolated_child(cmd)
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| Problem::Tool)?;
    let mut out = child.stdout.take().unwrap().take(cap as u64 + 1);
    let mut err = child.stderr.take().unwrap().take(65537);
    let mut bytes = Vec::new();
    let mut errors = Vec::new();
    timeout(Duration::from_secs(seconds), async {
        // If either pipe exceeds its cap, stop immediately. Waiting for
        // the other pipe can deadlock a child blocked on a full buffer.
        tokio::try_join!(
            async {
                let len = out
                    .read_to_end(&mut bytes)
                    .await
                    .map_err(|_| Problem::Tool)?;
                if len > cap {
                    return Err(Problem::Size);
                }
                Ok(())
            },
            async {
                let len = err
                    .read_to_end(&mut errors)
                    .await
                    .map_err(|_| Problem::Tool)?;
                if len > 65536 {
                    return Err(Problem::Size);
                }
                Ok(())
            }
        )?;
        if !child.wait().await.map_err(|_| Problem::Tool)?.success() {
            return Err(classify(&String::from_utf8_lossy(&errors)));
        }
        Ok(bytes)
    })
    .await
    .map_err(|_| Problem::Timeout)?
}
pub fn downloader(binary: &str) -> Command {
    let mut cmd = Command::new(binary);
    cmd.args([
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-cache-dir",
        "--no-progress",
        "--socket-timeout",
        "12",
        "--retries",
        "1",
        "--extractor-retries",
        "1",
        "--no-warnings",
    ]);
    cmd
}
pub fn cookies(raw: &str, time: u64) -> Fetch<String> {
    let mut pairs = Vec::new();
    let mut session = false;
    for line in raw.lines() {
        let fields: Vec<_> = line.trim_start_matches("#HttpOnly_").split('\t').collect();
        let [domain, _, path, _, exp, name, value] = fields.as_slice() else {
            continue;
        };
        if !matches!(
            domain.trim_start_matches('.').to_ascii_lowercase().as_str(),
            "instagram.com" | "www.instagram.com"
        ) || *path != "/"
            || !matches!(
                *name,
                "sessionid" | "csrftoken" | "ds_user_id" | "mid" | "ig_did" | "rur" | "datr"
            )
            || value.is_empty()
            || !value.bytes().all(|b| b.is_ascii_graphic() && b != b';')
            || !exp.parse::<u64>().is_ok_and(|n| n == 0 || n > time)
        {
            continue;
        }
        if *name == "sessionid" {
            session = true
        }
        pairs.push(format!("{name}={value}"));
    }
    if !session {
        return Err(Problem::Session);
    }
    Ok(pairs.join("; "))
}
const INSTAGRAM: &str = "https://www.instagram.com/api/v1";
async fn api(client: &Client, base: &str, path: &str, cookie: Option<&str>) -> Fetch<Value> {
    let mut req = client
        .get(format!("{base}/{path}"))
        .header("X-IG-App-ID", "936619743392459")
        .header("X-Requested-With", "XMLHttpRequest")
        .header(header::REFERER, "https://www.instagram.com/")
        .timeout(Duration::from_secs(12));
    if let Some(c) = cookie {
        req = req.header(header::COOKIE, c)
    }
    let r = req.send().await.map_err(|_| Problem::Unavailable)?;
    let status = r.status().as_u16();
    if status == 429 {
        return Err(Problem::Limited);
    }
    if status == 404 {
        return Err(Problem::Missing);
    }
    let bytes = bounded(r, 4 << 20).await?;
    let v: Value = serde_json::from_slice(&bytes).unwrap_or_default();
    if status != 200 || v.is_null() || v["status"] == "fail" {
        let issue = classify(&format!(
            "{} {} {}",
            v["message"], v["error_type"], v["challenge"]
        ));
        return Err(match (status, issue, cookie.is_some()) {
            (_, Problem::Age, _) => Problem::Age,
            (_, Problem::Audience, _) => Problem::Audience,
            (_, Problem::Limited | Problem::Private, _) => issue,
            (_, Problem::Login, true) | (301..=303 | 401 | 403, _, true) => Problem::Session,
            (301..=303 | 401 | 403, _, false) => Problem::Login,
            _ => issue,
        });
    }
    Ok(v)
}
async fn instagram_story(
    client: &Client,
    base: &str,
    s: &Source,
    cookie: Option<&str>,
) -> Fetch<Vec<Item>> {
    if let Some(id) = &s.id
        && cookie.is_some()
    {
        match api(client, base, &format!("media/{id}/info/"), cookie).await {
            Ok(info) => {
                let entry = &info["items"][0];
                if entry["product_type"] == "story" || entry["expiring_at"].is_number() {
                    return story_items(&json!({"user":entry["user"],"items":[entry]}), s, now());
                }
            }
            Err(e @ (Problem::Session | Problem::Age | Problem::Private | Problem::Limited)) => {
                return Err(e);
            }
            _ => {}
        }
    }
    let data = api(
        client,
        base,
        &format!("users/web_profile_info/?username={}", s.code),
        cookie,
    )
    .await?;
    let profile = &data["data"]["user"];
    if !profile["username"]
        .as_str()
        .is_some_and(|u| u.eq_ignore_ascii_case(&s.code))
    {
        return Err(Problem::Missing);
    }
    if profile["is_private"] != false {
        return Err(Problem::Private);
    }
    let id = media_id(profile);
    if !numeric(&id) {
        return Err(Problem::Missing);
    }
    let reels = api(
        client,
        base,
        &format!("feed/reels_media/?reel_ids={id}"),
        cookie,
    )
    .await?;
    let mut reel = reels["reels"][&id].clone();
    if reel.is_null() {
        return Err(if cookie.is_none() {
            Problem::Login
        } else {
            Problem::Expired
        });
    }
    if reel["user"].is_null() {
        reel["user"] = profile.clone()
    } else if reel["user"].is_object() && reel["user"]["is_private"].is_null() {
        reel["user"]["is_private"] = json!(false)
    }
    story_items(&reel, s, now())
}
async fn provider(client: &Client, s: &Source) -> Fetch<Vec<Item>> {
    let r=client.post("https://storysaver.org/api/v1/web/profile").timeout(Duration::from_secs(15))
        .header(header::REFERER,"https://storysaver.org/").header(header::ORIGIN,"https://storysaver.org")
        .json(&json!({"username":s.code,"visitor_id":Uuid::new_v4().to_string(),"user_info":true,"user_stories":true,"user_highlights":false,"user_posts":false}))
        .send().await.map_err(|_|Problem::Unavailable)?;
    if matches!(r.status().as_u16(), 403 | 429) {
        return Err(Problem::StoryProvider);
    }
    if !r.status().is_success() {
        return Err(Problem::Unavailable);
    }
    let data =
        serde_json::from_slice(&bounded(r, 2 << 20).await?).map_err(|_| Problem::Unavailable)?;
    story_items(&data, s, now())
}

async fn insnoop(client: &Client, s: &Source) -> Fetch<Vec<Item>> {
    let response = client
        .get(format!("https://insnoop.com/api/info/{}", s.code))
        .query(&[("type", "username"), ("esf", "true")])
        .timeout(Duration::from_secs(15))
        .send()
        .await
        .map_err(|_| Problem::StoryProvider)?;
    if !response.status().is_success() {
        return Err(Problem::StoryProvider);
    }
    let data: Value = serde_json::from_slice(&bounded(response, 512 * 1024).await?)
        .map_err(|_| Problem::StoryProvider)?;
    let info = &data["info"];
    if !info["username"]
        .as_str()
        .is_some_and(|u| u.eq_ignore_ascii_case(&s.code))
    {
        return Err(Problem::Missing);
    }
    if info["is_private"] != false {
        return Err(Problem::Private);
    }
    if info["isBlocked"] != false {
        return Err(Problem::StoryProvider);
    }
    let pk = scalar(&info["pk"]);
    let request = info["storyRequestID"]
        .as_str()
        .filter(|s| s.len() <= 128 && crate::config::identifier(s))
        .ok_or(Problem::StoryProvider)?;
    if !numeric(&pk) {
        return Err(Problem::StoryProvider);
    }
    let response = client
        .post(format!("https://insnoop.com/api/stories/{}", s.code))
        .header(header::ORIGIN, "https://insnoop.com")
        .header(header::REFERER, "https://insnoop.com/")
        .timeout(Duration::from_secs(15))
        .json(&json!({"token":"","pk":pk,"storyRequestID":request}))
        .send()
        .await
        .map_err(|_| Problem::StoryProvider)?;
    if !response.status().is_success() {
        return Err(Problem::StoryProvider);
    }
    let stories: Value = serde_json::from_slice(&bounded(response, 2 * 1024 * 1024).await?)
        .map_err(|_| Problem::StoryProvider)?;
    if stories["code"] != 1 {
        return Err(Problem::StoryProvider);
    }
    insnoop_items(info, &stories["data"], s, now())
}

#[cfg(test)]
#[path = "spec/scoped_reels.rs"]
mod scoped_reels;

async fn native_post(
    client: &Client,
    base: &str,
    s: &Source,
    cookie: Option<&str>,
) -> Fetch<Vec<Item>> {
    let pk = s.pk().ok_or(Problem::Missing)?;
    let data = api(client, base, &format!("media/{pk}/info/"), cookie).await?;
    let item = &data["items"][0];
    if media_id(item) != pk.to_string() {
        return Err(Problem::Missing);
    }
    if cookie.is_some() && item["user"]["is_private"] != false {
        return Err(Problem::Private);
    }
    post_items(item, s)
}
pub(crate) fn public_command(binary: &str) -> Command {
    let mut cmd = downloader(binary);
    cmd.args([
        "--no-cookies",
        "--no-cookies-from-browser",
        "--use-extractors",
        "Instagram",
        "--ignore-no-formats-error",
        "--no-check-formats",
        "--dump-single-json",
        "--skip-download",
        "--",
    ]);
    cmd
}
fn parse_public(b: &[u8], s: &Source) -> Fetch<Vec<Item>> {
    let v: Value = serde_json::from_slice(b).map_err(|_| Problem::Missing)?;
    if s.scoped() != (v["mediahub_share"] == true) {
        return Err(Problem::Private);
    }
    for entry in std::iter::once(&v).chain(v["entries"].as_array().into_iter().flatten()) {
        if entry["age_limit"].as_f64().unwrap_or_default() >= 18.0 {
            return Err(Problem::Age);
        }
        if entry["availability"] == "private"
            || entry["user"]["is_private"] == true
            || entry["owner"]["is_private"] == true
        {
            return Err(Problem::Private);
        }
        if entry["availability"]
            .as_str()
            .is_some_and(|a| a != "public")
        {
            return Err(Problem::Audience);
        }
    }
    let items = post_items(&v, s)?;
    if s.scoped() {
        // Only compare the product ID. All requests must use the complete
        // shared link, never a derived short URL or an account session.
        let [it] = items.as_slice() else {
            return Err(Problem::Audience);
        };
        if s.code.len() != 39
            || !it.video
            || it.identity != s.code[..11]
            || cdn_origin(&it.url) != Some(Cdn::Instagram)
        {
            return Err(Problem::Private);
        }
    }
    Ok(items)
}
async fn public_post(app: &App, s: &Source) -> Fetch<Vec<Item>> {
    let parse = |b: &[u8]| parse_public(b, s);
    let seconds = app.cfg.download.min(45);
    let pooled = timeout(
        Duration::from_secs(seconds),
        app.public_worker.try_post(s, parse),
    )
    .await
    .map_err(|_| Problem::Timeout)?;
    let extracted = match pooled {
        Some(Err(e @ (Problem::Tool | Problem::Size | Problem::Invalid))) => return Err(e),
        Some(result) => result,
        None if s.scoped() => return Err(Problem::Private),
        None => {
            let started = Instant::now();
            let result = execute(
                public_command(&app.cfg.ytdlp).arg(s.link()),
                seconds,
                8 << 20,
            )
            .await
            .and_then(|b| parse(&b));
            tracing::info!(
                cli_ms = started.elapsed().as_millis() as u64,
                "anonymous extractor"
            );
            result
        }
    };
    let problem = match extracted {
        Ok(items) => return Ok(items),
        Err(e) if s.scoped() => return Err(e),
        Err(
            e @ (Problem::Age
            | Problem::Audience
            | Problem::Private
            | Problem::Limited
            | Problem::Login),
        ) => {
            // A login redirect already identifies the problem. A second
            // anonymous endpoint can mask it with an unrelated rate limit.
            return Err(e);
        }
        Err(e) => e,
    };
    match native_post(&app.http, INSTAGRAM, s, None).await {
        Ok(v) => Ok(v),
        Err(e @ (Problem::Age | Problem::Audience | Problem::Private | Problem::Limited)) => Err(e),
        Err(e) if matches!(problem, Problem::Unavailable | Problem::Missing) => Err(e),
        _ => Err(problem),
    }
}
fn can_retry(story: bool, permitted: bool, issue: Problem) -> bool {
    permitted
        && (matches!(
            issue,
            Problem::Login | Problem::Age | Problem::Audience | Problem::NotPublic
        ) || (story
            && matches!(
                issue,
                Problem::Unavailable | Problem::Expired | Problem::Missing | Problem::StoryProvider
            )))
}
impl App {
    pub async fn canonical_source(&self, source: &Source) -> Fetch<Source> {
        if source.kind != "share" {
            return Ok(source.clone());
        }
        let response = self
            .http
            .head(source.link())
            .header(header::USER_AGENT, "curl/8.0")
            .timeout(Duration::from_secs(12))
            .send()
            .await
            .map_err(|_| Problem::Unavailable)?;
        if !response.status().is_redirection() {
            return Err(Problem::Missing);
        }
        let location = response
            .headers()
            .get(header::LOCATION)
            .and_then(|v| v.to_str().ok())
            .ok_or(Problem::Missing)?;
        let target = Source::parse(location)?;
        if target.kind == "share" || target.story() {
            return Err(Problem::Invalid);
        }
        Ok(target)
    }
    // Instagram can publish a /p/ URL with a canonical /reel/ URL. Share
    // only a verified single video, never a thumbnail, album or session.
    pub(crate) fn video_alias(s: &Source) -> Option<String> {
        let kind = match s.kind.as_str() {
            "p" => "reel",
            "reel" => "p",
            _ => return None,
        };
        // Do not alias extended links, even with zero-valued leading digits.
        if s.code.len() > 11 {
            return None;
        }
        s.pk()?;
        Some(Source::post(kind, &s.code).ok()?.link())
    }
    pub(crate) fn same_video(s: &Source, it: &Item) -> bool {
        it.video
            && (it.identity == s.code || s.pk().is_some_and(|pk| it.identity == pk.to_string()))
    }

    fn cached_media(&self, s: &Source, key: &str, alias: Option<&str>) -> Option<Vec<Item>> {
        if let Some(items) = self.metadata.get(key) {
            return items.iter().all(Item::valid).then_some(items);
        }
        // Read the original entry in place. A hit must not renew its TTL.
        let items = self.metadata.get(alias?)?;
        let [it] = items.as_slice() else {
            return None;
        };
        (Self::same_video(s, it) && it.valid()).then_some(items)
    }

    pub(crate) fn invalidate_media(&self, s: &Source) {
        self.metadata.remove(&s.link());
        self.post_gates.remove(&s.link());
        self.authorized_videos.remove(&s.link());
        if let Some(alias) = Self::video_alias(s) {
            self.metadata.remove(&alias);
            self.post_gates.remove(&alias);
            self.authorized_videos.remove(&alias);
        }
    }

    pub async fn resolve(&self, s: &Source, private_admin: bool) -> Fetch<Resolved> {
        self.resolve_inner(s, private_admin, None).await
    }

    // Signed shares are usable only from an owner-bound button or the
    // original private chat delivery. Neither path calls the recovery API.
    pub(crate) async fn resolve_button_media(&self, s: &Source, user: i64) -> Fetch<Resolved> {
        if !s.scoped() {
            return self.resolve(s, self.cfg.private_admin(user, user)).await;
        }
        let mut items = self.scoped_items(s).await?;
        self.check_scoped_variants(&mut items[0]).await;
        Ok(Resolved {
            items,
            session: true,
            metadata_hit: false,
        })
    }

    async fn scoped_items(&self, s: &Source) -> Fetch<Vec<Item>> {
        let _slot = self
            .extractors
            .acquire()
            .await
            .map_err(|_| Problem::Unavailable)?;
        let mut items = public_post(self, s).await?;
        items[0]
            .alternatives
            .retain(|url| cdn_origin(url) == Some(Cdn::Instagram));
        Ok(items)
    }

    pub(crate) async fn resolve_inner(
        &self,
        s: &Source,
        private_admin: bool,
        mut relay: Option<&mut Option<Transfer>>,
    ) -> Fetch<Resolved> {
        if s.scoped() {
            // A full signed share is not a public post. Obtain a fresh,
            // anonymous grant for every private-chat relay. No inline use,
            // aliases, cookies, recovery provider or shared file cache.
            let dst = relay.ok_or(Problem::DirectChat)?;
            let mut items = self.scoped_items(s).await?;
            if self.cfg.stream_first {
                *dst = self
                    .prime_scoped(&mut items[0])
                    .await?
                    .map(|stream| Transfer::Stream(Box::new(stream)));
            } else {
                self.check_scoped_variants(&mut items[0]).await;
            }
            return Ok(Resolved {
                metadata_hit: false,
                items,
                session: true,
            });
        }
        // Only anonymous successes enter this cache, shared by inline and ordinary requests.
        let ttl = if s.story() {
            self.cfg.story_ttl
        } else {
            self.cfg.resolve_ttl
        };
        let key = s.link();
        let alias = if ttl > 0 { Self::video_alias(s) } else { None };
        // Serialize concurrent cold aliases under the same lock while
        // retaining each submitted link for captions.
        let lock_key = alias.as_deref().map_or(key.as_str(), |a| a.min(&key));
        let lock = self.resolving.lock_for(lock_key);
        let _guard = lock.lock().await;
        if let Some(items) = self.cached_media(s, &key, alias.as_deref()) {
            return Ok(Resolved {
                metadata_hit: true,
                items,
                session: false,
            });
        }
        // A prior verified file does not prove a post is still public.
        // Only use this short-lived, anonymous lookup in the chat route,
        // and recheck the current Telegram file and its own TTL in SQL.
        if let Some(slot) = relay.as_deref_mut()
            && ttl > 0
            && !s.story()
            && let Some(it) = self.authorized_videos.get(lock_key)
            && let VideoCache::Verified { key: file_key, id } = self.video_cache(s, &it).await
        {
            *slot = Some(Transfer::File { key: file_key, id });
            return Ok(Resolved {
                metadata_hit: true,
                items: vec![it],
                session: false,
            });
        }
        let _slot = self
            .extractors
            .acquire()
            .await
            .map_err(|_| Problem::Unavailable)?;
        let result = if s.story() {
            match self.cfg.provider.as_str() {
                "insnoop" => insnoop(&self.http, s).await,
                "storysaver" => provider(&self.http, s).await,
                "instagram" if private_admin && self.cfg.story_session => Err(Problem::Login),
                "instagram" => instagram_story(&self.http, INSTAGRAM, s, None).await,
                _ => Err(Problem::Login),
            }
        } else if let Some(reason) = self.post_gates.get(&key) {
            // Only a decision about this exact post. Keep the separate
            // opt-in admin flow below, never share a session or video.
            Err(reason)
        } else {
            let lookup = public_post(self, s).await;
            if ttl > 0
                && s.code.len() <= 11
                && let Err(issue @ (Problem::Audience | Problem::Age | Problem::Private)) = lookup
            {
                self.post_gates.put(key.clone(), issue, ttl.min(15));
            }
            lookup
        };
        let problem = match result {
            Ok(mut items) => {
                if !s.story() {
                    let mut prepared = if let [item] = items.as_mut_slice() {
                        self.reuse_header(s, item)
                    } else {
                        false
                    };
                    if prepared {
                        tracing::info!("reused verified MP4 header");
                    } else if let (Some(slot), [item]) = (relay, items.as_mut_slice())
                        && item.video
                        && item.valid()
                        && cdn_origin(&item.url) == Some(Cdn::Instagram)
                    {
                        match self.video_cache(s, item).await {
                            VideoCache::Verified { key: file_key, id } => {
                                // The current rendition can be silent, with a
                                // different URL. Only Telegram may reuse the
                                // verified audio. Do not cache the raw item in
                                // the inspected source cache used by /audio.
                                if ttl > 0 {
                                    self.authorized_videos.put(
                                        lock_key.to_owned(),
                                        item.clone(),
                                        ttl,
                                    );
                                }
                                *slot = Some(Transfer::File { key: file_key, id });
                                tracing::info!("public access confirmed for saved video");
                                return Ok(Resolved {
                                    metadata_hit: false,
                                    items,
                                    session: false,
                                });
                            }
                            VideoCache::Miss
                                if self.cfg.stream_first && !self.needs_audio_search(item) =>
                            {
                                let start = Instant::now();
                                let mut stream = None;
                                prepared = self.prepare_stream(s, item, &mut stream).await?;
                                *slot = stream.map(|p| Transfer::Stream(Box::new(p)));
                                tracing::info!(
                                    prime_ms = start.elapsed().as_millis() as u64,
                                    primed = slot.is_some(),
                                    "public MP4 stream"
                                );
                            }
                            _ => {}
                        }
                    }
                    if !prepared {
                        let started = Instant::now();
                        self.inspect_post_videos(s, &mut items).await;
                        if items.iter().any(|it| it.video) {
                            tracing::info!(
                                inspect_ms = started.elapsed().as_millis() as u64,
                                "public MP4 inspection"
                            );
                        }
                    }
                }
                if ttl > 0 {
                    self.metadata.put(key, items.clone(), ttl)
                }
                return Ok(Resolved {
                    metadata_hit: false,
                    items,
                    session: false,
                });
            }
            Err(e) => e,
        };
        let allowed = private_admin
            && if s.story() {
                self.cfg.story_session
            } else {
                self.cfg.restricted
            };
        if !can_retry(s.story(), allowed, problem) {
            return Err(problem);
        }
        let raw = tokio::fs::read_to_string(&self.cfg.cookie)
            .await
            .map_err(|_| Problem::Session)?;
        let cookie = cookies(&raw, now())?;
        let items = if s.story() {
            instagram_story(&self.http, INSTAGRAM, s, Some(&cookie)).await
        } else {
            native_post(&self.http, INSTAGRAM, s, Some(&cookie)).await
        }?;
        Ok(Resolved {
            metadata_hit: false,
            items,
            session: true,
        })
    }
    pub async fn download_videos(&self, src: &Source, dir: &Path) -> Result<()> {
        let started = Instant::now();
        // The standalone command never sends by URL or needs Telegram
        // dimensions. Still inspect when tracks can change the chosen file.
        // Never cache uninspected items or skip anonymous access checks.
        let (items, metadata_ms) = if src.story() {
            (self.resolve(src, false).await?.items, None)
        } else {
            let _slot = self
                .extractors
                .acquire()
                .await
                .map_err(|_| Problem::Unavailable)?;
            let mut items = public_post(self, src).await?;
            let metadata_ms = started.elapsed().as_millis();
            if !src.scoped() {
                self.inspect_download_videos(src, &mut items).await;
            }
            (items, Some(metadata_ms))
        };
        let resolve_ms = started.elapsed().as_millis();
        ensure!(
            items.iter().any(|item| item.video),
            "Bu havolada video topilmadi."
        );
        tokio::fs::create_dir_all(dir).await?;
        for (index, item) in items.iter().enumerate().filter(|(_, it)| it.video) {
            // A filename may outlive the message. Do not embed a share grant.
            let name = if src.scoped() {
                format!("shared-{}", &crate::state::hash(&src.code)[..16])
            } else {
                src.code.clone()
            };
            let path = dir.join(format!("instagram-{name}-{}.mp4", index + 1));
            if path.try_exists()? {
                println!(
                    "Fayl mavjud. Yangi nusxa uchun boshqa papkani tanlang — {}",
                    path.display()
                );
                continue;
            }
            let temp = tempfile::NamedTempFile::new_in(dir)?.into_temp_path();
            let download = Instant::now();
            let (bytes, first) = self.save_media(item, &temp).await?;
            let mut header = [0; 8];
            tokio::fs::File::open(&temp)
                .await?
                .read_exact(&mut header)
                .await?;
            ensure!(&header[4..] == b"ftyp", "MP4 fayli topilmadi.");
            temp.persist_noclobber(&path)
                .context("Videoni saqlab bo‘lmadi")?;
            println!(
                "{}",
                json!({
                    "file":path,"bytes":bytes,"resolve_ms":resolve_ms,
                    "metadata_ms":metadata_ms,"first_body_ms":first.duration_since(started).as_millis(),
                    "download_ms":download.elapsed().as_millis(),"total_ms":started.elapsed().as_millis()
                })
            );
        }
        Ok(())
    }
    pub async fn save_media(&self, it: &Item, path: &Path) -> Result<(u64, Instant)> {
        let response = self.media_response(it, None).await?;
        self.save_response(it, response, path).await
    }

    async fn save_response(
        &self,
        it: &Item,
        response: Response,
        path: &Path,
    ) -> Result<(u64, Instant)> {
        MediaDownload::open(it, response, path, self.cfg.size)
            .await?
            .finish()
            .await
    }
    pub async fn media_response(&self, item: &Item, range: Option<&str>) -> Fetch<Response> {
        let response = self.cdn_response(&item.url, range).await?;
        validate_media(&response, item.video, range.is_some())?;
        Ok(response)
    }
    pub async fn cdn_response(&self, url: &str, range: Option<&str>) -> Fetch<Response> {
        let referer = match cdn_origin(url).ok_or(Problem::Invalid)? {
            Cdn::InSnoop => "https://insnoop.com/",
            Cdn::StorySaver => "https://storysaver.org/",
            Cdn::Instagram => "https://www.instagram.com/",
        };
        let mut r = self
            .http
            .get(url)
            .timeout(Duration::from_secs(self.cfg.download))
            .header(header::REFERER, referer)
            .header(header::ACCEPT_ENCODING, "identity");
        if let Some(range) = range {
            r = r.header(header::RANGE, range)
        }
        let response = r.send().await.map_err(|_| Problem::Unavailable)?;
        validate_cdn(&response, self.cfg.size)?;
        Ok(response)
    }
}

fn validate_media(response: &Response, video: bool, partial: bool) -> Fetch<()> {
    if video
        && response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|s| s.as_bytes().get(..6))
            .is_some_and(|s| s.eq_ignore_ascii_case(b"image/"))
    {
        return Err(Problem::Missing);
    }
    if !partial
        && (response.status() == reqwest::StatusCode::PARTIAL_CONTENT
            || response.headers().contains_key(header::CONTENT_RANGE))
    {
        return Err(Problem::Unavailable);
    }
    Ok(())
}
fn validate_cdn(response: &Response, size: u64) -> Fetch<()> {
    match response.status().as_u16() {
        200 | 206 => {}
        403 | 404 | 410 => return Err(Problem::Expired),
        429 => return Err(Problem::Limited),
        _ => return Err(Problem::Unavailable),
    }
    if response.content_length().is_some_and(|n| n > size) {
        return Err(Problem::Size);
    }
    if response
        .headers()
        .get(header::CONTENT_ENCODING)
        .is_some_and(|v| !v.as_bytes().eq_ignore_ascii_case(b"identity"))
    {
        return Err(Problem::Unavailable);
    }
    if response
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|s| s.to_str().ok())
        .is_some_and(|s| {
            let mime = s.to_ascii_lowercase();
            mime.starts_with("text/")
                || mime.contains("json")
                || mime.contains("mpegurl")
                || mime.starts_with("application/dash+xml")
        })
    {
        return Err(Problem::Missing);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn download_reads_one_complete_response_and_rejects_partial_or_oversized_media() {
        use axum::{Router, routing::get};
        const DATA: &[u8] = b"0000ftypisom0000";
        let base = crate::regressions::server(
            Router::new()
                .route("/file", get(async || DATA))
                .route("/empty", get(async || ""))
                .route(
                    "/partial",
                    get(async || ([(header::CONTENT_RANGE, "bytes 0-15/64")], DATA)),
                ),
        )
        .await;
        let mut app = crate::regressions::app();
        let mut it = item(
            &json!({"video_url":"https://a.cdninstagram.com/v.mp4"}),
            "reel",
        )
        .unwrap();
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("video.mp4");
        let client = crate::state::client().unwrap();
        let fetch = |name: &str| client.get(format!("{base}/{name}")).send();
        let start = Instant::now();
        let (n, first) = app
            .save_response(&it, fetch("file").await.unwrap(), &path)
            .await
            .unwrap();
        assert!(first >= start && first <= Instant::now());
        assert_eq!(n as usize, DATA.len());
        assert_eq!(std::fs::read(&path).unwrap(), DATA);
        for name in ["partial", "empty"] {
            assert!(
                app.save_response(&it, fetch(name).await.unwrap(), &path)
                    .await
                    .is_err()
            );
        }
        it.mp4_bytes = Some(64);
        assert!(
            app.save_response(&it, fetch("file").await.unwrap(), &path)
                .await
                .is_err()
        );
        it.mp4_bytes = None;
        std::sync::Arc::get_mut(&mut app.0).unwrap().cfg.size = 8;
        let err = app
            .save_response(&it, fetch("file").await.unwrap(), &path)
            .await
            .unwrap_err();
        assert_eq!(err.downcast_ref::<Problem>(), Some(&Problem::Size));
    }

    #[tokio::test]
    async fn authenticated_media_requires_eligible_session_and_correct_owner() {
        use axum::{Json, Router, http::HeaderMap, routing::get};
        let router=Router::new().route("/media/123/info/",get(async |headers:HeaderMap|{
            if headers.get("cookie").and_then(|h|h.to_str().ok())!=Some("sessionid=fixture"){
                return Json(json!({"status":"fail","message":"Restricted Video: confirm your age"}))
            }
            Json(json!({"items":[{"id":"123_99","user":{"username":"fixture","is_private":false},"video_versions":[{"url":"https://a.fbcdn.net/movie.mp4"}]}]}))
        })).route("/media/456/info/", get(async ||Json(json!({"items":[{"pk":"456","product_type":"story","user":{"username":"fixture","is_private":false},"taken_at":now()-5,"image_versions2":{"candidates":[{"url":"https://a.cdninstagram.com/slide.jpg"}]}}]}))));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        let client = crate::state::client().unwrap();
        let post = Source::parse("https://instagram.com/reel/B7/").unwrap();
        assert!(matches!(
            native_post(&client, &base, &post, None).await,
            Err(Problem::Age)
        ));
        let cookie = Some("sessionid=fixture");
        let found = native_post(&client, &base, &post, cookie).await.unwrap();
        assert_eq!(found[0].url, "https://a.fbcdn.net/movie.mp4");
        let mut story = Source::parse("https://instagram.com/stories/fixture/456/").unwrap();
        let slide = instagram_story(&client, &base, &story, cookie)
            .await
            .unwrap();
        assert_eq!(slide[0].identity, "456");
        assert!(!slide[0].video);
        story.code = "different".into();
        assert!(
            instagram_story(&client, &base, &story, cookie)
                .await
                .is_err()
        );
    }
    #[tokio::test]
    async fn single_public_video_reuses_alias_without_extending_lifetime() {
        let app = crate::regressions::app();
        let p = Source::post("p", "B7").unwrap();
        let reel = Source::post("reel", "B7").unwrap();
        for (first, next, id) in [(&p, &reel, "B7"), (&reel, &p, "123")] {
            let mut video = item(
                &json!({"id":id,"video_url":"https://a.cdninstagram.com/v.mp4"}),
                "p",
            )
            .unwrap();
            video.dimensions = Some((480, 854));
            video.audible = Some(true);
            app.metadata.put(first.link(), vec![video.clone()], 30);
            let hit = app.resolve(next, false).await.unwrap();
            assert!(hit.metadata_hit && !hit.session);
            assert_eq!(hit.items[0].url, video.url);
            assert_eq!(hit.items[0].dimensions, video.dimensions);
            assert_eq!(hit.items[0].audible, video.audible);
            assert!(app.metadata.get(&next.link()).is_none());
            app.invalidate_media(next);
            assert!(app.metadata.get(&first.link()).is_none());
        }
    }

    #[tokio::test]
    async fn aliases_exclude_unverified_items_and_expired_entries() {
        let app = crate::regressions::app();
        let p = Source::post("p", "B7").unwrap();
        let reel = Source::post("reel", "B7").unwrap();
        let alias = App::video_alias(&reel).unwrap();
        assert_eq!(alias, p.link());
        let miss = || {
            assert!(
                app.cached_media(&reel, &reel.link(), Some(&alias))
                    .is_none()
            )
        };
        let mut video = item(
            &json!({"id":"B7","video_url":"https://a.cdninstagram.com/v.mp4"}),
            "p",
        )
        .unwrap();
        app.metadata.put(p.link(), vec![video.clone()], 0);
        miss();
        app.metadata
            .put(p.link(), vec![video.clone(), video.clone()], 30);
        miss();
        video.video = false;
        app.metadata.put(p.link(), vec![video.clone()], 30);
        miss();
        video.video = true;
        video.expires = Some(now());
        app.metadata.put(p.link(), vec![video.clone()], 30);
        miss();
        video.expires = None;
        for id in ["", "b7", "124"] {
            video.identity = id.into();
            app.metadata.put(p.link(), vec![video.clone()], 30);
            miss();
        }
        for url in [
            "stories/account/123",
            "share/B7",
            "tv/B7",
            "p/ABCDEFGHIJKLMNOPQRST",
            "reel/AAAAAAAAAAAB7",
        ] {
            let s = Source::parse(&format!("https://www.instagram.com/{url}/")).unwrap();
            assert!(App::video_alias(&s).is_none());
        }
    }

    #[test]
    fn session_cookie_is_scoped_and_expires() {
        let src = "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tfixture\ninstagram.com.evil\tTRUE\t/\tTRUE\t0\tmid\tbad\n.instagram.com\tTRUE\t/\tTRUE\t5\tcsrftoken\told";
        assert_eq!(cookies(src, 10).unwrap(), "sessionid=fixture");
        assert_eq!(
            cookies(&src.replace("0\tsessionid", "9\tsessionid"), 10),
            Err(Problem::Session)
        );
    }
    #[test]
    fn public_gate_checks_album_entries_before_picking_a_format() {
        let src = Source::post("p", "Fixture").unwrap();
        for (bad, expected) in [
            (json!({"age_limit":18}), Problem::Age),
            (json!({"availability":"needs_auth"}), Problem::Audience),
            (json!({"owner":{"is_private":true}}), Problem::Private),
        ] {
            let bytes = serde_json::to_vec(&json!({"entries":[{},bad]})).unwrap();
            assert_eq!(parse_public(&bytes, &src).err(), Some(expected));
        }
    }
    #[test]
    fn never_retry_private_or_unpermitted() {
        for issue in [Problem::Private, Problem::Limited, Problem::Missing] {
            assert!(!can_retry(false, true, issue))
        }
        assert!(!can_retry(false, false, Problem::Age));
        assert!(can_retry(false, true, Problem::Age));
        assert!(can_retry(true, true, Problem::Expired));
        assert!(!can_retry(true, false, Problem::Expired))
    }
}
