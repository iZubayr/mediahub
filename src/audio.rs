use crate::{
    App,
    config::identifier,
    extract::{MediaDownload, bounded, downloader, execute},
    media::*,
    state::hash,
    telegram::escape,
};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::{LazyLock, Mutex},
    time::Duration,
};
use tokio::{
    process::Command,
    sync::{Mutex as AsyncMutex, Notify, oneshot},
    time::{sleep, timeout},
};
use uuid::Uuid;

#[path = "music_timing.rs"]
mod music_timing;
use music_timing::{Stage, Timing};
#[path = "mp3.rs"]
mod codec;
use codec::mp3;
#[path = "automatic_music.rs"]
mod automatic_music;
#[path = "video_buttons.rs"]
mod video_buttons;

#[cfg(test)]
#[path = "spec/sound.rs"]
mod sound;

#[cfg(test)]
#[path = "spec/recordings.rs"]
mod recordings;

#[cfg(test)]
#[path = "spec/music_reliability.rs"]
mod music_reliability;

#[derive(Default)]
struct Occupancy {
    running: usize,
    limit: Option<usize>,
}

#[derive(Default)]
struct Slots {
    counts: Mutex<Occupancy>,
    front: AsyncMutex<()>,
    changed: Notify,
}

struct Slot<'a>(&'a Slots);

impl Drop for Slot<'_> {
    fn drop(&mut self) {
        self.0.counts.lock().unwrap().running -= 1;
        self.0.changed.notify_one();
    }
}

impl Slots {
    fn resize(&self, limit: i32) {
        let mut counts = self.counts.lock().unwrap();
        let new = limit.max(1) as usize;
        if counts.limit.replace(new) != Some(new) {
            self.changed.notify_one();
        }
    }

    fn running(&self) -> usize {
        self.counts.lock().unwrap().running
    }

    async fn take(&self, fallback: i32) -> Slot<'_> {
        // Tokio's mutex queues waiters FIFO. Only the front one sleeps on
        // changed, so a cancelled request cannot consume someone else's slot.
        let _front = self.front.lock().await;
        loop {
            {
                let mut counts = self.counts.lock().unwrap();
                if counts.running < counts.limit.unwrap_or(fallback.max(1) as usize) {
                    counts.running += 1;
                    return Slot(self);
                }
            }
            self.changed.notified().await;
        }
    }
}
#[derive(Default)]
pub struct Queue {
    users: Mutex<HashSet<i64>>,
    rate: Mutex<HashMap<(i64, bool), (u64, i32)>>,
    music: Slots,
    heavy: Slots,
    youtube: Slots,
}
impl Queue {
    pub(crate) fn resize(&self, key: &str, value: i32) {
        match key {
            "music_concurrency" => self.music.resize(value),
            "music_full_concurrency" => self.youtube.resize(value),
            "audio_concurrency" => self.heavy.resize(value),
            _ => {}
        }
    }

    pub(crate) fn usage(&self) -> (usize, usize) {
        let active = self.music.running();
        let admitted = self.users.lock().unwrap().len();
        (active, admitted.saturating_sub(active))
    }

    pub(crate) fn processing(&self) -> (usize, usize) {
        (self.youtube.running(), self.heavy.running())
    }

    fn allow(&self, user: i64, find: bool, limit: i32) -> bool {
        let minute = now() / 60;
        let mut rate = self.rate.lock().unwrap();
        rate.retain(|_, v| v.0 == minute);
        let count = rate.entry((user, find)).or_insert((minute, 0));
        count.1 += 1;
        count.1 <= limit
    }
}
struct Waiting<'a>(&'a Queue, i64);
impl Drop for Waiting<'_> {
    fn drop(&mut self) {
        self.0.users.lock().unwrap().remove(&self.1);
    }
}
pub fn buttons(s: &Source, i: usize, music: bool) -> Value {
    if !matches!(s.kind.as_str(), "p" | "reel" | "tv") || i > 999 {
        return Value::Null;
    }
    let code = format!("{}:{}:{i}", s.kind, s.code);
    let mut row = vec![];
    if music {
        row.push(json!({"text":"🎵 Qo‘shiqni topish","callback_data":format!("music:find:{code}")}))
    }
    row.push(json!({"text":"🎧 Video audiosi","callback_data":format!("audio:post:{code}")}));
    json!({"inline_keyboard":[row]})
}
fn parse_button(data: &str) -> Option<(bool, Source, usize)> {
    let parts: Vec<_> = data.split(':').collect();
    let [a, b, kind, code, i] = parts.as_slice() else {
        return None;
    };
    let find = match (*a, *b) {
        ("audio", "post") => false,
        ("music", "find" | "audio") => true,
        _ => return None,
    };
    if i.len() > 3 || !numeric(i) || data.len() > 64 {
        return None;
    }
    Some((find, Source::post(kind, code).ok()?, i.parse().ok()?))
}
fn words(s: &str) -> HashSet<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(String::from)
        .collect()
}
fn provider_blocked(err: &anyhow::Error) -> bool {
    matches!(
        err.downcast_ref::<Problem>(),
        Some(Problem::YoutubeSignIn | Problem::Limited)
    )
}

fn listen_link(id: Option<&str>, title: &str, artist: &str) -> String {
    if let Some(id) = id.filter(|id| id.len() == 11 && identifier(id)) {
        return format!("https://www.youtube.com/watch?v={id}");
    }
    let mut link = url::Url::parse("https://www.youtube.com/results").unwrap();
    link.query_pairs_mut()
        .append_pair("search_query", &format!("{artist} - {title}"));
    link.into()
}

fn retry_offsets(duration: Option<f64>) -> Vec<u64> {
    // Use full 12 s windows where possible. On short clips an offset of
    // exactly 12 s often yielded an empty or unusably short sample.
    match duration
        .filter(|v| v.is_finite() && *v > 0.)
        .map(|v| v as u64)
    {
        Some(0..=12) => vec![],
        Some(n @ 13..=21) => vec![(n - 12).max(2)],
        Some(n @ 22..=29) => vec![n - 12, (n - 12) / 2],
        Some(n) => vec![12, (n - n / 3).min(n - 12)],
        None => vec![12],
    }
}
fn candidate(entry: &Value, title: &str, artist: &str, max: u64) -> Option<(usize, String)> {
    let id = entry["id"].as_str()?;
    let seconds = entry["duration"].as_f64()?;
    if id.len() != 11
        || !identifier(id)
        || seconds < 60.
        || seconds > max as f64
        || entry["is_live"] == true
    {
        return None;
    }
    static FEATURE: LazyLock<regex::Regex> =
        LazyLock::new(|| regex::Regex::new(r"(?i)\((?:feat|ft)\.?\s+([^)]+)\)").unwrap());
    let song = words(&FEATURE.replace_all(title, " "));
    let performer = words(artist);
    let actual = words(entry["title"].as_str()?);
    let channel = match &entry["channel"] {
        Value::Null => HashSet::new(),
        value => words(value.as_str()?),
    };
    let credits = &actual | &channel;
    // A generic live performance can share 75% of the words of an
    // acoustic live release. Do not link a different recording in its place.
    if ["live", "acoustic"]
        .iter()
        .any(|&kind| !performer.contains(kind) && actual.contains(kind) != song.contains(kind))
    {
        return None;
    }
    let count = actual.intersection(&song).count();
    let artists = credits.intersection(&performer).count();
    let featured_match = || {
        FEATURE.captures_iter(title).any(|m| {
            let guest = words(&m[1]);
            !guest.is_empty() && credits.intersection(&guest).count() * 4 >= guest.len() * 3
        })
    };
    if song.is_empty()
        || performer.is_empty()
        || count * 4 < song.len() * 3
        || (artists * 2 < performer.len() && !featured_match())
    {
        return None;
    }
    if [
        "remix",
        "cover",
        "live",
        "instrumental",
        "slowed",
        "sped",
        "nightcore",
        "reaction",
        "karaoke",
        "кавер",
        "караоке",
    ]
    .iter()
    .any(|&v| actual.contains(v) && !song.contains(v))
    {
        return None;
    }
    Some((
        count * 4
            + artists * 2
            + usize::from(channel.contains("topic") || channel.contains("official")),
        id.into(),
    ))
}
fn ffmpeg(binary: &str, src: &Path) -> Command {
    let mut c = Command::new(binary);
    c.args([
        "-nostdin",
        "-v",
        "error",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
    ])
    .arg(src)
    .args(["-map", "0:a:0", "-vn", "-sn", "-dn"]);
    c
}
impl App {
    async fn audio_admission(&self, user: i64, find: bool) -> Option<(Waiting<'_>, i32)> {
        let [slots, limit, queue, _, _] = self
            .load_settings([
                "music_concurrency",
                if find {
                    "music_requests_per_minute"
                } else {
                    "music_downloads_per_minute"
                },
                "music_queue_size",
                "audio_concurrency",
                "music_full_concurrency",
            ])
            .await;
        let cap = slots + queue;
        let accepted = {
            let mut users = self.audio.users.lock().unwrap();
            if users.len() >= cap as usize
                || users.contains(&user)
                || !self.audio.allow(user, find, limit)
            {
                false
            } else {
                users.insert(user);
                true
            }
        };
        accepted.then(|| (Waiting(&self.audio, user), slots))
    }

    pub async fn audio_action(
        &self,
        user: i64,
        data: &str,
        message: &Value,
        received: Option<std::time::Instant>,
        handler_started: std::time::Instant,
    ) -> Result<()> {
        let mut timing = Timing::new();
        timing.handler_started = Some(handler_started);
        let Some((find, src, i)) = self.button_target(user, data, message) else {
            if data.contains(":link:") {
                self.say(
                    user,
                    "Bu tugma eskirgan. Instagram havolasini qayta yuboring.",
                )
                .await?;
            }
            return Ok(());
        };
        if find && !self.cfg.music {
            return Ok(());
        }
        let Some((waiting, slots)) = self.audio_admission(user, find).await else {
            self.say(
                user,
                &self
                    .text(if find {
                        "music_busy"
                    } else {
                        "post_audio_busy"
                    })
                    .await,
            )
            .await?;
            return Ok(());
        };
        let (ready, notice) = oneshot::channel();
        let work = async {
            // The status message can finish after sendAudio. Its cleanup
            // must not occupy an admission or count as a queued song.
            let _waiting = waiting;
            timing.enter(Stage::Queue);
            let _work = self.audio.music.take(slots).await;
            let result = self
                .audio_for(user, &src, i, find.then_some(ready), &mut timing)
                .await;
            timing.report(received, result.is_ok());
            result
        };
        let (result, status) = self.audio_progress(user, find, notice, work).await;
        match result {
            Ok(()) if status != 0 => {
                self.delete(user, status).await;
            }
            Ok(()) => {}
            Err(e) => {
                let key = match e.downcast_ref::<Problem>() {
                    Some(Problem::Audio) => "music_no_audio",
                    Some(Problem::Timeout) => "music_timeout",
                    Some(Problem::Missing) if find => "music_not_found",
                    Some(Problem::Limited) if find => "music_busy",
                    _ if find => "music_error",
                    _ => "post_audio_error",
                };
                let detail = e
                    .downcast_ref::<Problem>()
                    .copied()
                    .map(Problem::message)
                    .unwrap_or("");
                self.status_notice(
                    user,
                    status,
                    &self.text(key).await.replace("{detail}", detail),
                )
                .await;
            }
        }
        Ok(())
    }
    async fn preparing_text(&self, track: &Value) -> String {
        self.text("music_preparing")
            .await
            .replace("{title}", track["title"].as_str().unwrap_or_default())
            .replace("{artist}", track["artist"].as_str().unwrap_or_default())
            .replace("<b>", "")
            .replace("</b>", "")
    }
    async fn audio_progress(
        &self,
        user: i64,
        find: bool,
        mut ready: oneshot::Receiver<Value>,
        work: impl Future<Output = Result<()>>,
    ) -> (Result<()>, i64) {
        tokio::pin!(work);
        if !self.cfg.progress_delay.is_zero() {
            tokio::select! {
                biased;
                result = &mut work => return (result, 0),
                _ = sleep(self.cfg.progress_delay) => {}
            }
        }
        let track = ready.try_recv().ok();
        let notice = async {
            let text = if let Some(t) = &track {
                self.preparing_text(t).await
            } else {
                self.text(if find {
                    "music_searching"
                } else {
                    "post_audio_preparing"
                })
                .await
            };
            self.say(user, &text).await
        };
        // Keep sending the audio while collecting the ID of any in-flight
        // progress message. Never let a failed notification cancel delivery.
        let notice = timeout(Duration::from_secs(2), notice);
        tokio::pin!(notice);
        let status = tokio::select! {
            biased;
            id = &mut notice => id.ok().and_then(Result::ok).unwrap_or(0),
            result = &mut work => return (result, notice.await.ok().and_then(Result::ok).unwrap_or(0)),
        };
        if status != 0 && track.is_none() && find && self.cfg.full {
            let edit = async {
                if let Ok(t) = ready.await {
                    self.edit(user, status, &self.preparing_text(&t).await)
                        .await;
                }
            };
            tokio::select! {
                biased;
                result = &mut work => return (result, status),
                _ = edit => {}
            }
        }
        (work.await, status)
    }
    pub(crate) async fn post_audio(&self, user: i64, src: &Source, i: usize) -> Result<()> {
        let mut timing = Timing::new();
        let result = self.audio_for(user, src, i, None, &mut timing).await;
        timing.report(None, result.is_ok());
        result
    }
    async fn recognize_track(
        &self,
        key: &str,
        it: &Item,
        cache: bool,
        timing: &mut Timing,
    ) -> Result<Value> {
        timing.enter(Stage::ResultCache);
        let cached = if cache {
            sqlx::query_scalar::<_,Value>("SELECT payload FROM mediahub_audio_result_cache WHERE cache_key=$1 AND expires_at>now() AND updated_at>now()-$2::bigint*interval '1 second'").bind(key).bind(self.cfg.music_ttl as i64).fetch_optional(&self.db).await?
        } else {
            None
        };
        let track = if let Some(v) = cached {
            timing.result_hit = true;
            v
        } else {
            timing.enter(Stage::HeavyQueue);
            let heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let dir = self.scratch(self.source_space(it), timing)?;
            let src_path = dir.path().join("source.mp4");
            let t = timeout(Duration::from_secs(self.cfg.music_timeout), async {
                timing.enter(Stage::Video);
                let response = self.media_response(it, None).await?;
                let (pcm, pending) = self
                    .first_sample(it, response, &src_path, timing.public, timing)
                    .await?;
                if let Some(track) = self.match_sample(pcm, timing).await? {
                    return Ok::<_, anyhow::Error>(track);
                }
                if let Some(rest) = pending {
                    timing.enter(Stage::Video);
                    timing.video_bytes = rest.finish().await?.0;
                }
                for at in retry_offsets(codec::duration(&src_path).await) {
                    if let Some(track) = self.recognize(&src_path, at, timing).await? {
                        return Ok(track);
                    }
                }
                Err(Problem::Missing.into())
            })
            .await
            .map_err(|_| Problem::Timeout)??;
            drop(heavy);
            timing.enter(Stage::ResultCache);
            if cache {
                let _=sqlx::query("INSERT INTO mediahub_audio_result_cache(cache_key,payload,expires_at) VALUES($1,$2,now()+$3::bigint*interval '1 second') ON CONFLICT(cache_key) DO UPDATE SET payload=$2,expires_at=EXCLUDED.expires_at,updated_at=now()")
                    .bind(key).bind(&t).bind(self.cfg.music_ttl as i64).execute(&self.db).await;
            }
            t
        };
        Ok(track)
    }

    async fn audio_for(
        &self,
        user: i64,
        src: &Source,
        i: usize,
        ready: Option<oneshot::Sender<Value>>,
        timing: &mut Timing,
    ) -> Result<()> {
        let find = ready.is_some();
        timing.find = find;
        timing.enter(Stage::Resolve);
        let r = self.resolve_button_media(src, user).await?;
        timing.public = !r.session && !src.scoped();
        timing.metadata_hit = r.metadata_hit;
        timing.verified = find && self.cfg.full && self.cfg.verify;
        let it = r
            .items
            .get(i)
            .filter(|v| v.video && v.valid())
            .context("video")?;
        ensure!(it.audible != Some(false), Problem::Audio);
        // Match the public video cache only after checking current access.
        // Never reuse a different slide, unverified identity, or session.
        let canonical = if timing.public
            && src.kind == "p"
            && r.items.len() == 1
            && it.audible == Some(true)
            && Self::same_video(src, it)
        {
            Self::video_alias(src)
        } else {
            None
        };
        let link = canonical.unwrap_or_else(|| src.link());
        let key = hash(format!("audio:v3:{}:{link}:{i}:{find}", self.cfg.bot));
        let guard = self.resolving.lock_for(&key);
        timing.enter(Stage::SourceLock);
        let _guard = guard.lock().await;
        let ttl = if r.session { 0 } else { self.cfg.full_ttl };
        let Some(ready) = ready else {
            timing.enter(Stage::FileCache);
            let fields = json!({"chat_id":user,"title":"Video audiosi","performer":format!("@{}",self.username),"caption":self.caption(src).await,"parse_mode":"HTML"});
            if self
                .cached(&key, ttl, "sendAudio", "audio", &fields)
                .await?
            {
                timing.accepted("file_id");
                return Ok(());
            }
            timing.enter(Stage::HeavyQueue);
            let heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let mut dir = self.scratch(self.source_space(it) + self.cfg.size, timing)?;
            let src_path = dir.path().join("source.mp4");
            timing.enter(Stage::Video);
            timing.video_bytes = self.save_media(it, &src_path).await?.0;
            let out = dir.path().join("audio.mp3");
            mp3(
                &self.cfg.ffmpeg,
                &src_path,
                &out,
                self.cfg.process,
                self.cfg.size,
                None,
                timing,
            )
            .await?;
            drop(heavy);
            dir.ready("source.mp4", &out).await;
            timing.enter(Stage::Upload);
            let id = self.send_audio(&out, &fields, "Instagram.mp3").await?;
            timing.accepted("upload");
            self.put_file(&key, &id, "audio", ttl).await;
            return Ok(());
        };
        let track = self
            .recognize_track(&key, it, self.cfg.music_ttl > 0 && !r.session, timing)
            .await?;
        drop(_guard);
        let title = track["title"].as_str().context("title")?;
        let artist = track["artist"].as_str().context("artist")?;
        let mut best_id = None;
        let failure = if self.cfg.full {
            let _ = ready.send(track.clone());
            let outcome = timeout(
                Duration::from_secs(self.cfg.full_timeout),
                // The recognized commercial track has its own key. Never cache
                // the private source, its extracted audio, or its recognition.
                self.song(user, &track, self.cfg.full_ttl, timing, &mut best_id),
            )
            .await;
            // Cache storage may time out after Telegram has confirmed the
            // upload. The user should not then receive a failure message.
            if matches!(outcome, Ok(Ok(()))) || timing.delivered() {
                return Ok(());
            }
            timing.failed();
            let why = match outcome {
                Ok(Err(e)) if provider_blocked(&e) || e.downcast_ref() == Some(&Problem::Login) => {
                    "music_source_unavailable"
                }
                Ok(Err(e)) if e.downcast_ref() == Some(&Problem::Missing) => "full_music_not_found",
                _ => "full_music_error",
            };
            Some(why)
        } else {
            None
        };
        timing.enter(Stage::Text);
        let mut found = self
            .text("music_found")
            .await
            .replace("{title}", &escape(title))
            .replace("{artist}", &escape(artist));
        if let Some(why) = failure {
            found.push('\n');
            found.push_str(&escape(&self.text(why).await));
        }
        let mut msg = json!({"chat_id":user,"text":found,"parse_mode":"HTML"});
        if failure.is_some() {
            let label = if best_id.is_some() {
                "▶️ YouTube’da tinglash"
            } else {
                "🔎 YouTube’da qidirish"
            };
            msg["reply_markup"] = json!({"inline_keyboard":[[{"text":label,
                "url":listen_link(best_id.as_deref(),title,artist)}]]});
        }
        self.tg("sendMessage", msg).await?;
        timing.accepted("text");
        Ok(())
    }
    async fn first_sample(
        &self,
        it: &Item,
        response: reqwest::Response,
        path: &Path,
        public: bool,
        timing: &mut Timing,
    ) -> Result<(Vec<u8>, Option<MediaDownload>)> {
        let mut data = MediaDownload::open(it, response, path, self.cfg.size).await?;
        if public && it.audible == Some(true) && it.mp4_bytes.is_some() && data.has_prefix().await?
        {
            timing.video_bytes = data.written;
            // FFmpeg can exit successfully at a truncated packet. Only a
            // complete 12 s mono sample at 16 kHz is usable before EOF.
            if let Ok(pcm) = self.sample(path, 0, timing).await
                && pcm.len() == 384000
            {
                return Ok((pcm, Some(data)));
            }
            timing.enter(Stage::Video);
        }
        timing.video_bytes = data.finish().await?.0;
        Ok((self.sample(path, 0, timing).await?, None))
    }
    async fn sample(&self, path: &Path, start: u64, timing: &mut Timing) -> Result<Vec<u8>> {
        timing.enter(Stage::Sample);
        timing.samples += 1;
        let mut cmd = ffmpeg(&self.cfg.ffmpeg, path);
        cmd.args([
            "-ss",
            &start.to_string(),
            "-t",
            "12",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ]);
        Ok(execute(&mut cmd, 20, 384000)
            .await
            .map_err(|_| Problem::Audio)?)
    }
    async fn recognize(
        &self,
        path: &Path,
        start: u64,
        timing: &mut Timing,
    ) -> Result<Option<Value>> {
        let pcm = self.sample(path, start, timing).await?;
        self.match_sample(pcm, timing).await
    }
    async fn match_sample(&self, pcm: Vec<u8>, timing: &mut Timing) -> Result<Option<Value>> {
        let ms = pcm.len() / 32;
        timing.enter(Stage::Fingerprint);
        let Some(uri) =
            tokio::task::spawn_blocking(move || crate::fingerprint::signature(&pcm)).await?
        else {
            return Ok(None);
        };
        timing.enter(Stage::Shazam);
        timing.lookups += 1;
        let uuid = || Uuid::new_v4().to_string().to_uppercase();
        let url = format!(
            "https://amp.shazam.com/discovery/v5/en-US/GB/iphone/-/tag/{}/{}?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3&sharehub=true&hubv5minorversion=v5.1&hidelb=true&video=v3",
            uuid(),
            uuid()
        );
        let res=self.http.post(url).header("X-Shazam-Platform","IPHONE").header("X-Shazam-AppVersion","14.1.0")
            .json(&json!({"timezone":"Asia/Tashkent","signature":{"uri":uri,"samplems":ms},"timestamp":now()*1000,"context":{},"geolocation":{}}))
            .send().await.map_err(|e|e.without_url())?;
        if res.status().as_u16() == 429 {
            bail!(Problem::Limited)
        }
        ensure!(res.status().is_success(), Problem::Unavailable);
        let v: Value = serde_json::from_slice(&bounded(res, 256 << 10).await?)?;
        if v["matches"].as_array().context("matches")?.is_empty() {
            return Ok(None);
        }
        let tr = &v["track"];
        let clean = |k: &str| {
            tr[k]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .map(|s| {
                    s.chars()
                        .filter(|c| !c.is_control())
                        .take(200)
                        .collect::<String>()
                })
                .context("metadata")
        };
        Ok(Some(
            json!({"title":clean("title")?,"artist":clean("subtitle")?,"id":clean("key")?}),
        ))
    }
    fn source_space(&self, it: &Item) -> u64 {
        // MediaDownload checks both Content-Length and the actual bytes
        // against this size before handing data to the audio pipeline.
        it.mp4_bytes.unwrap_or(self.cfg.size).min(self.cfg.size)
    }
    fn song_output_limit(&self) -> u64 {
        // 160 kbit/s CBR plus two seconds for the seek header and padding.
        self.cfg
            .song_size
            .min(self.cfg.size)
            .min((self.cfg.duration + 2) * 20_000)
    }
    fn scratch(&self, bytes: u64, timing: &mut Timing) -> std::io::Result<crate::scratch::Scratch> {
        let dir = crate::scratch::Scratch::new(&self.cfg.temp, self.cfg.audio_ram_budget(), bytes)?;
        if dir.in_ram() {
            timing.ram_dirs += 1;
        } else {
            timing.disk_dirs += 1;
        }
        Ok(dir)
    }
    fn song_message(&self, chat: i64, title: &str, artist: &str) -> (Value, String) {
        let label = format!("{title} - {artist}");
        let fields = json!({"chat_id":chat,"title":label,"performer":format!("@{}",self.username)});
        let filename = format!(
            "{}.mp3",
            label
                .replace(['\\', '/', ':', '*', '?', '"', '<', '>', '|'], "_")
                .chars()
                .take(100)
                .collect::<String>()
        );
        (fields, filename)
    }

    async fn song(
        &self,
        chat: i64,
        t: &Value,
        ttl: u64,
        timing: &mut Timing,
        best_id: &mut Option<String>,
    ) -> Result<()> {
        let title = t["title"].as_str().context("title")?;
        let artist = t["artist"].as_str().context("artist")?;
        let (fields, filename) = self.song_message(chat, title, artist);
        let key = hash(format!(
            "song:v1:{}:{}:{}",
            self.cfg.bot, self.cfg.verify, t["id"]
        ));
        let lock = self.resolving.lock_for(&key);
        let mut rejected = None;
        let _guard = loop {
            timing.enter(Stage::SongLock);
            let guard = lock.lock().await;
            timing.enter(Stage::FileCache);
            let Some(id) = self.get_file(&key, ttl).await else {
                break guard;
            };
            if rejected.as_ref() == Some(&id) {
                break guard;
            }
            // Serialize only preparation. Independent cached sends to different
            // chats can proceed together. A 400 rechecks for a fresh ID.
            drop(guard);
            timing.enter(Stage::FileApi);
            if self
                .send_file_id(&key, &id, "sendAudio", "audio", &fields)
                .await?
            {
                timing.accepted("file_id");
                return Ok(());
            }
            rejected = Some(id);
        };
        if self.deliver_library(t, &fields, &filename, timing).await? {
            return Ok(());
        }
        // Recheck the file cache and licensed library on every request,
        // including waiters for a song just denied by the upstream service.
        if let Some((id, reason)) = self.denied_songs.get(&key) {
            timing.denial_hit = true;
            *best_id = Some(id);
            bail!(reason);
        }
        timing.enter(Stage::YoutubeQueue);
        let _slot = self
            .audio
            .youtube
            .take(self.setting("music_full_concurrency").await)
            .await;
        // Store only the ranked public YouTube IDs, never signed media URLs,
        // user data, or the Reel link. A short refusal is independent of the
        // positive search cache, so expiry allows a new check of the source.
        let ids = if let Some(ids) = self.youtube_matches.get(&key) {
            timing.youtube_hit = true;
            ids
        } else {
            let tool = crate::scratch::reserve_tool().await;
            timing.enter(Stage::Search);
            let mut search = downloader(&self.cfg.ytdlp);
            search
                .args(["--flat-playlist", "-J", "--"])
                .arg(format!("ytsearch10:{artist} - {title} full audio"));
            let entries: Value = serde_json::from_slice(&execute(&mut search, 40, 2 << 20).await?)?;
            drop(tool);
            let mut ids: Vec<_> = entries["entries"]
                .as_array()
                .context("search")?
                .iter()
                .filter_map(|e| candidate(e, title, artist, self.cfg.duration))
                .collect();
            ids.sort_by_key(|v| std::cmp::Reverse(v.0));
            let mut seen = HashSet::new();
            ids.retain(|(_, id)| seen.insert(id.clone()));
            let ids: Vec<_> = ids.into_iter().take(3).map(|(_, id)| id).collect();
            if !ids.is_empty() {
                self.youtube_matches.put(key.clone(), ids.clone(), 600);
            }
            ids
        };
        timing.candidates = ids.len();
        let mut last_error = None;
        for id in ids {
            *best_id = Some(id.clone());
            timing.enter(Stage::HeavyQueue);
            let heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let mut temp = self.scratch(self.cfg.song_size + self.song_output_limit(), timing)?;
            timing.attempts += 1;
            match self.prepare(&id, t, temp.path(), timing).await {
                Ok(out) => {
                    drop(heavy);
                    drop(_slot);
                    temp.ready("input.media", &out).await;
                    timing.enter(Stage::Upload);
                    let file = self.send_audio(&out, &fields, &filename).await?;
                    timing.accepted("upload");
                    self.put_file(&key, &file, "audio", ttl).await;
                    return Ok(());
                }
                Err(e) => {
                    if let Some(&reason @ (Problem::YoutubeSignIn | Problem::Limited)) =
                        e.downcast_ref::<Problem>()
                    {
                        let seconds = if reason == Problem::YoutubeSignIn {
                            180
                        } else {
                            45
                        };
                        self.denied_songs.put(key, (id, reason), seconds);
                        return Err(e);
                    }
                    if matches!(
                        e.downcast_ref::<Problem>(),
                        Some(
                            Problem::Missing
                                | Problem::Login
                                | Problem::Age
                                | Problem::Private
                                | Problem::Audience
                        )
                    ) {
                        *best_id = None;
                    }
                    last_error = Some(e);
                }
            }
        }
        // Discard stale results when all the individual videos failed.
        // A subsequent request must be able to discover fresh matches.
        self.youtube_matches.remove(&key);
        Err(last_error.unwrap_or_else(|| Problem::Missing.into()))
    }
    async fn library_song(
        &self,
        track: &Value,
        timing: &mut Timing,
    ) -> Option<codec::LibraryAudio> {
        let id = track["id"].as_str().filter(|id| numeric(id))?;
        if self.cfg.music_library.is_empty() {
            return None;
        }
        let path = Path::new(&self.cfg.music_library).join(format!("{id}.mp3"));
        let meta = tokio::fs::symlink_metadata(&path).await.ok()?;
        if !meta.is_file() || !(1..=self.cfg.song_size.min(self.cfg.size)).contains(&meta.len()) {
            return None;
        }
        timing.enter(Stage::HeavyQueue);
        let _permit = self
            .audio
            .heavy
            .take(self.setting("audio_concurrency").await)
            .await;
        timing.enter(Stage::Validate);
        let audio = codec::library_audio(
            &path,
            self.cfg.duration,
            self.cfg.song_size.min(self.cfg.size),
        )
        .await?;
        self.verify_song(&path, audio.seconds, track, timing)
            .await
            .ok()?;
        Some(audio)
    }

    async fn deliver_library(
        &self,
        track: &Value,
        fields: &Value,
        filename: &str,
        timing: &mut Timing,
    ) -> Result<bool> {
        let Some(audio) = self.library_song(track, timing).await else {
            return Ok(false);
        };
        // Never consult a cached ID before checking the live collection.
        // Use a separate namespace from search results and bind each entry
        // to the exact bytes that passed the MP3 and identity checks.
        let key = hash(format!(
            "library:v1:{}:{}:{}:{}",
            self.cfg.bot, self.cfg.verify, track["id"], audio.digest
        ));
        let ttl = self.cfg.full_ttl;
        timing.enter(Stage::FileCache);
        if let Some(id) = self.get_file(&key, ttl).await {
            timing.enter(Stage::FileApi);
            if self
                .send_file_id(&key, &id, "sendAudio", "audio", fields)
                .await?
            {
                timing.accepted("file_id");
                return Ok(true);
            }
        }
        timing.enter(Stage::Upload);
        let file = tokio::fs::File::from_std(audio.file);
        let id = self.send_audio_file(file, fields, filename).await?;
        timing.accepted("library");
        self.put_file(&key, &id, "audio", ttl).await;
        Ok(true)
    }
    async fn verify_song(
        &self,
        path: &Path,
        duration: f64,
        track: &Value,
        timing: &mut Timing,
    ) -> Result<()> {
        if self.cfg.verify {
            for offset in [duration as u64 / 4, duration as u64 / 2] {
                let actual = self
                    .recognize(path, offset, timing)
                    .await?
                    .context("verification")?;
                ensure!(actual["id"] == track["id"], "wrong song")
            }
        }
        Ok(())
    }
    async fn prepare(
        &self,
        id: &str,
        track: &Value,
        dir: &Path,
        timing: &mut Timing,
    ) -> Result<PathBuf> {
        timing.enter(Stage::YoutubeQueue);
        let tool = crate::scratch::reserve_tool().await;
        timing.enter(Stage::Download);
        let mut cmd = downloader(&self.cfg.ytdlp);
        let path = dir.join("input.media");
        cmd.args([
            "--no-playlist",
            "--max-filesize",
            &self.cfg.song_size.to_string(),
            "--match-filter",
            &format!(
                "duration >= 60 & duration <= {} & !is_live",
                self.cfg.duration
            ),
            "-f",
            "bestaudio[protocol=https]",
            "-o",
        ])
        .arg(&path)
        .arg("--")
        .arg(format!("https://www.youtube.com/watch?v={id}"));
        execute(&mut cmd, self.cfg.full_timeout, 65536).await?;
        drop(tool);
        ensure!(
            tokio::fs::metadata(&path).await?.len() <= self.cfg.song_size,
            Problem::Size
        );
        timing.enter(Stage::Probe);
        let duration = if let Some(duration) = codec::duration(&path).await {
            duration
        } else {
            timing.probe_fallback = true;
            let mut cmd = Command::new(&self.cfg.probe);
            cmd.args([
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
            ])
            .arg(&path);
            String::from_utf8(execute(&mut cmd, 15, 1024).await?)?
                .trim()
                .parse::<f64>()?
        };
        ensure!(
            (60.0..=self.cfg.duration as f64).contains(&duration),
            "duration"
        );
        self.verify_song(&path, duration, track, timing).await?;
        let out = dir.join("song.mp3");
        mp3(
            &self.cfg.ffmpeg,
            &path,
            &out,
            self.cfg.process,
            self.song_output_limit(),
            Some(duration),
            timing,
        )
        .await?;
        Ok(out)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn matches_recording() {
        let mut song = json!({"duration":210,"id":"abcdefghijk","title":"Artist - Song"});
        assert!(candidate(&song, "Song", "Artist", 600).is_some());
        song["title"] = json!("Artist - Song Cover");
        assert!(candidate(&song, "Song", "Artist", 600).is_none());
        assert!(parse_button("audio:post:stories:test:3").is_none());
    }
    #[tokio::test]
    async fn rust_produces_audio() {
        let dir = tempfile::tempdir().unwrap();
        let src = dir.path().join("tone.mp4");
        let out = dir.path().join("track.mp3");
        let mut cmd = Command::new("ffmpeg");
        cmd.args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:a",
            "aac",
        ])
        .arg(&src);
        execute(&mut cmd, 15, 1024).await.unwrap();
        mp3("unused", &src, &out, 15, 1 << 20, None, &mut Timing::new())
            .await
            .unwrap();
        assert!(std::fs::metadata(out).unwrap().len() > 30000);
    }
}
