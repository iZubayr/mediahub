//! After a successful public Reel, deliver a matching full track from the
//! operator's authorized collection. Never substitute the Reel's soundtrack.
use super::*;

impl App {
    pub(crate) fn reel_music_task(
        &self,
        job: &crate::db::Job,
        src: &Source,
        media: &Resolved,
    ) -> Option<impl Future<Output = ()> + Send + 'static + use<>> {
        let [item] = media.items.as_slice() else {
            return None;
        };
        if job.audio
            || job.user != job.chat
            || job.user <= 0
            || !self.cfg.music
            || !self.cfg.full
            || self.cfg.music_library.is_empty()
            || src.kind != "reel"
            || src.scoped()
            || media.session
            || !Self::same_video(src, item)
            || !item.valid()
            || item.audible == Some(false)
        {
            return None;
        }
        // Keep the video worker free during recognition and Telegram upload.
        // Reuse the callback limits. A busy/missing source must not override a
        // successful video or trigger a second delivery on webhook retries.
        let app = self.clone();
        let user = job.user;
        let item = item.clone();
        let key = hash(format!("audio:v3:{}:{}:0:true", self.cfg.bot, src.link()));
        Some(async move {
            let Ok(_permit) = app.audio_updates.try_acquire() else {
                return;
            };
            if !tokio::fs::metadata(&app.cfg.music_library)
                .await
                .is_ok_and(|m| m.is_dir())
            {
                return;
            }
            let Some((_waiting, slots)) = app.audio_admission(user, true).await else {
                return;
            };
            let mut timing = Timing::new();
            timing.public = true;
            timing.find = true;
            timing.verified = app.cfg.verify;
            timing.enter(Stage::Queue);
            let _slot = app.audio.music.take(slots).await;
            let result = app.automatic_song(user, &key, &item, &mut timing).await;
            timing.report(None, result.is_ok());
        })
    }

    async fn automatic_song(
        &self,
        user: i64,
        key: &str,
        item: &Item,
        timing: &mut Timing,
    ) -> Result<()> {
        let track = {
            let lock = self.resolving.lock_for(key);
            timing.enter(Stage::SourceLock);
            let _guard = lock.lock().await;
            ensure!(item.valid(), Problem::Missing);
            self.recognize_track(key, item, self.cfg.music_ttl > 0, timing)
                .await?
        };
        timeout(Duration::from_secs(self.cfg.full_timeout), async {
            // Revalidate the configured source on every request. A cached
            // recognition alone never authorizes sending an audio file.
            let title = track["title"].as_str().context("title")?;
            let artist = track["artist"].as_str().context("artist")?;
            let (fields, filename) = self.song_message(user, title, artist);
            ensure!(
                self.deliver_library(&track, &fields, &filename, timing)
                    .await?,
                Problem::Missing
            );
            Ok(())
        })
        .await
        .map_err(|_| Problem::Timeout)?
    }
}
