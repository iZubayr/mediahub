use crate::{
    App,
    config::identifier,
    extract::{bounded, downloader, execute},
    media::*,
    state::hash,
    telegram::escape,
};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::{
        Arc, LazyLock, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{process::Command, sync::Semaphore, time::timeout};
use uuid::Uuid;

#[cfg(test)]
#[path = "spec/sound.rs"]
mod sound;

#[cfg(test)]
#[path = "spec/recordings.rs"]
mod recordings;

#[derive(Default)]
struct Slots(Mutex<HashMap<usize, Arc<Semaphore>>>);
impl Slots {
    async fn take(&self, n: i32) -> tokio::sync::OwnedSemaphorePermit {
        loop {
            let pool: Vec<_> = {
                let mut map = self.0.lock().unwrap();
                (0..n.max(1) as usize)
                    .map(|i| {
                        map.entry(i)
                            .or_insert_with(|| Arc::new(Semaphore::new(1)))
                            .clone()
                    })
                    .collect()
            };
            let tasks = pool.into_iter().map(|s| Box::pin(s.acquire_owned()));
            if let (Ok(permit), _, _) = futures_util::future::select_all(tasks).await {
                return permit;
            }
        }
    }
}
#[derive(Default)]
pub struct Queue {
    users: Mutex<HashSet<i64>>,
    rate: Mutex<HashMap<(i64, bool), (u64, i32)>>,
    active: AtomicUsize,
    music: Slots,
    heavy: Slots,
    youtube: Slots,
}
impl Queue {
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
        self.0.active.fetch_sub(1, Ordering::Relaxed);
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
async fn mp3(binary: &str, src: &Path, out: &Path, seconds: u64, max: u64) -> Result<()> {
    let mut c = ffmpeg(binary, src);
    c.args([
        "-map_metadata",
        "-1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "160k",
        "-fs",
        &(max + 1).to_string(),
        "-y",
    ])
    .arg(out);
    execute(&mut c, seconds, 1024).await?;
    let n = tokio::fs::metadata(out).await?.len();
    ensure!(n > 0 && n <= max, Problem::Size);
    Ok(())
}
impl App {
    pub async fn audio_action(&self, user: i64, data: &str, _message: &Value) -> Result<()> {
        let Some((find, src, i)) = parse_button(data) else {
            return Ok(());
        };
        if find && !self.cfg.music {
            return Ok(());
        }
        let slots = self.setting("music_concurrency").await;
        let limit = self
            .setting(if find {
                "music_requests_per_minute"
            } else {
                "music_downloads_per_minute"
            })
            .await;
        let cap = slots + self.setting("music_queue_size").await;
        let accepted = {
            let mut users = self.audio.users.lock().unwrap();
            if users.len() >= cap as usize
                || users.contains(&user)
                || !self.audio.allow(user, find, limit)
            {
                false
            } else {
                users.insert(user);
                self.audio.active.fetch_add(1, Ordering::Relaxed);
                true
            }
        };
        if !accepted {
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
        }
        let _waiting = Waiting(&self.audio, user);
        let status = self
            .say(
                user,
                &self
                    .text(if find {
                        "music_searching"
                    } else {
                        "post_audio_preparing"
                    })
                    .await,
            )
            .await?;
        let _work = self.audio.music.take(slots).await;
        match self.audio_for(user, &src, i, find, status).await {
            Ok(()) => {
                self.delete(user, status).await;
            }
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
                self.edit(
                    user,
                    status,
                    &self.text(key).await.replace("{detail}", detail),
                )
                .await;
            }
        }
        Ok(())
    }
    pub async fn audio_for(
        &self,
        user: i64,
        src: &Source,
        i: usize,
        find: bool,
        status: i64,
    ) -> Result<()> {
        let r = self
            .resolve(src, self.cfg.private_admin(user, user))
            .await?;
        let it = r
            .items
            .get(i)
            .filter(|v| v.video && v.valid())
            .context("video")?;
        ensure!(it.audible != Some(false), Problem::Audio);
        let key = hash(format!(
            "audio:v3:{}:{}:{i}:{find}",
            self.cfg.bot,
            src.link()
        ));
        let guard = self.resolving.lock_for(&key);
        let _guard = guard.lock().await;
        let ttl = if r.session { 0 } else { self.cfg.full_ttl };
        if !find {
            let fields = json!({"chat_id":user,"title":"Video audiosi","performer":format!("@{}",self.username),"caption":self.caption(src).await,"parse_mode":"HTML"});
            if self
                .cached(&key, ttl, "sendAudio", "audio", &fields)
                .await?
            {
                return Ok(());
            }
            let heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let dir = self.scratch(self.cfg.size * 2)?;
            let src_path = dir.path().join("source.mp4");
            self.save_media(it, &src_path).await?;
            let out = dir.path().join("audio.mp3");
            mp3(
                &self.cfg.ffmpeg,
                &src_path,
                &out,
                self.cfg.process,
                self.cfg.size,
            )
            .await?;
            drop(heavy);
            let id = self.send_audio(&out, &fields, "Instagram.mp3").await?;
            self.put_file(&key, &id, "audio", ttl).await;
            return Ok(());
        }
        let cache = self.cfg.music_ttl > 0 && !r.session;
        let cached = if cache {
            sqlx::query_scalar::<_,Value>("SELECT payload FROM mediahub_audio_result_cache WHERE cache_key=$1 AND expires_at>now() AND updated_at>now()-$2::bigint*interval '1 second'").bind(&key).bind(self.cfg.music_ttl as i64).fetch_optional(&self.db).await?
        } else {
            None
        };
        let track = if let Some(v) = cached {
            v
        } else {
            let _heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let dir = self.scratch(self.cfg.size)?;
            let src_path = dir.path().join("source.mp4");
            let t = timeout(Duration::from_secs(self.cfg.music_timeout), async {
                self.save_media(it, &src_path).await?;
                for start in [0, 12] {
                    if let Some(track) = self.recognize(&src_path, start).await? {
                        return Ok::<_, anyhow::Error>(track);
                    }
                }
                Err(Problem::Missing.into())
            })
            .await
            .map_err(|_| Problem::Timeout)??;
            if cache {
                let _=sqlx::query("INSERT INTO mediahub_audio_result_cache(cache_key,payload,expires_at) VALUES($1,$2,now()+$3::bigint*interval '1 second') ON CONFLICT(cache_key) DO UPDATE SET payload=$2,expires_at=EXCLUDED.expires_at,updated_at=now()")
                    .bind(&key).bind(&t).bind(self.cfg.music_ttl as i64).execute(&self.db).await;
            }
            t
        };
        let title = track["title"].as_str().context("title")?;
        let artist = track["artist"].as_str().context("artist")?;
        let found = self
            .text("music_found")
            .await
            .replace("{title}", &escape(title))
            .replace("{artist}", &escape(artist));
        if self.cfg.full {
            let status_text = self
                .text("music_preparing")
                .await
                .replace("{title}", title)
                .replace("{artist}", artist)
                .replace("<b>", "")
                .replace("</b>", "");
            self.edit(user, status, &status_text).await;
            let outcome = timeout(
                Duration::from_secs(self.cfg.full_timeout),
                self.song(user, &track, ttl),
            )
            .await;
            if matches!(outcome, Ok(Ok(()))) {
                return Ok(());
            }
            let why = match outcome {
                Ok(Err(e)) if e.downcast_ref() == Some(&Problem::Limited) => {
                    "music_source_unavailable"
                }
                Ok(Err(e)) if e.downcast_ref() == Some(&Problem::Missing) => "full_music_not_found",
                _ => "full_music_error",
            };
            self.tg("sendMessage",json!({"chat_id":user,"text":format!("{found}\n{}",escape(&self.text(why).await)),"parse_mode":"HTML"})).await?;
        } else {
            self.tg(
                "sendMessage",
                json!({"chat_id":user,"text":found,"parse_mode":"HTML"}),
            )
            .await?;
        }
        Ok(())
    }
    async fn recognize(&self, path: &Path, start: u64) -> Result<Option<Value>> {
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
        let pcm = execute(&mut cmd, 20, 384000)
            .await
            .map_err(|_| Problem::Audio)?;
        let ms = pcm.len() / 32;
        let Some(uri) =
            tokio::task::spawn_blocking(move || crate::fingerprint::signature(&pcm)).await?
        else {
            return Ok(None);
        };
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
    fn scratch(&self, bytes: u64) -> std::io::Result<crate::scratch::Scratch> {
        crate::scratch::Scratch::new(&self.cfg.temp, self.cfg.ram_temp, bytes)
    }
    async fn song(&self, chat: i64, t: &Value, ttl: u64) -> Result<()> {
        let title = t["title"].as_str().context("title")?;
        let artist = t["artist"].as_str().context("artist")?;
        let label = format!("{title} - {artist}");
        let key = hash(format!(
            "song:v1:{}:{}:{}",
            self.cfg.bot, self.cfg.verify, t["id"]
        ));
        let lock = self.resolving.lock_for(&key);
        let _guard = lock.lock().await;
        let fields = json!({"chat_id":chat,"title":label,"performer":format!("@{}",self.username)});
        if self
            .cached(&key, ttl, "sendAudio", "audio", &fields)
            .await?
        {
            return Ok(());
        }
        let _slot = self
            .audio
            .youtube
            .take(self.setting("music_full_concurrency").await)
            .await;
        let mut search = downloader(&self.cfg.ytdlp);
        search
            .args(["--flat-playlist", "-J", "--"])
            .arg(format!("ytsearch10:{artist} - {title} full audio"));
        let entries: Value = serde_json::from_slice(&execute(&mut search, 40, 2 << 20).await?)?;
        let mut ids: Vec<_> = entries["entries"]
            .as_array()
            .context("search")?
            .iter()
            .filter_map(|e| candidate(e, title, artist, self.cfg.duration))
            .collect();
        ids.sort_by_key(|v| std::cmp::Reverse(v.0));
        for (_, id) in ids.into_iter().take(3) {
            let heavy = self
                .audio
                .heavy
                .take(self.setting("audio_concurrency").await)
                .await;
            let temp = self.scratch(self.cfg.song_size * 2)?;
            match self.prepare(&id, t, temp.path()).await {
                Ok(out) => {
                    drop(heavy);
                    drop(_slot);
                    let filename = format!(
                        "{}.mp3",
                        label
                            .replace(['\\', '/', ':', '*', '?', '"', '<', '>', '|'], "_")
                            .chars()
                            .take(100)
                            .collect::<String>()
                    );
                    let file = self.send_audio(&out, &fields, &filename).await?;
                    self.put_file(&key, &file, "audio", ttl).await;
                    return Ok(());
                }
                Err(e) if e.downcast_ref() == Some(&Problem::Limited) => return Err(e),
                _ => continue,
            }
        }
        bail!(Problem::Missing)
    }
    async fn prepare(&self, id: &str, track: &Value, dir: &Path) -> Result<PathBuf> {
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
        ensure!(
            tokio::fs::metadata(&path).await?.len() <= self.cfg.song_size,
            Problem::Size
        );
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
        let duration = String::from_utf8(execute(&mut cmd, 15, 1024).await?)?
            .trim()
            .parse::<f64>()?;
        ensure!(
            (60.0..=self.cfg.duration as f64).contains(&duration),
            "duration"
        );
        if self.cfg.verify {
            for offset in [duration as u64 / 4, duration as u64 / 2] {
                let actual = self
                    .recognize(&path, offset)
                    .await?
                    .context("verification")?;
                ensure!(actual["id"] == track["id"], "wrong song")
            }
        }
        let out = dir.join("song.mp3");
        mp3(
            &self.cfg.ffmpeg,
            &path,
            &out,
            self.cfg.process,
            self.cfg.song_size.min(self.cfg.size),
        )
        .await?;
        let mut check = ffmpeg(&self.cfg.ffmpeg, &out);
        check.args(["-f", "null", "-"]);
        execute(&mut check, self.cfg.process, 1024).await?;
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
    async fn ffmpeg_produces_audio() {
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
        mp3("ffmpeg", &src, &out, 15, 1 << 20).await.unwrap();
        assert!(std::fs::metadata(out).unwrap().len() > 30000);
    }
}
