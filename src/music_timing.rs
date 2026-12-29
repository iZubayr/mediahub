//! One anonymous record per music request. Only closed sets of labels,
//! counters and elapsed times can reach the log, including on stage timeouts.
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug)]
pub(super) enum Stage {
    Admission,
    Queue,
    Resolve,
    SourceLock,
    ResultCache,
    HeavyQueue,
    Video,
    Sample,
    Fingerprint,
    Shazam,
    SongLock,
    FileCache,
    FileApi,
    YoutubeQueue,
    Search,
    Download,
    Probe,
    Encode,
    Validate,
    Upload,
    Text,
    Other,
}

pub(super) struct Timing {
    started: Instant,
    pub handler_started: Option<Instant>,
    changed: Instant,
    stage: Stage,
    elapsed: [Duration; Stage::Other as usize + 1],
    pub public: bool,
    pub find: bool,
    pub metadata_hit: bool,
    pub result_hit: bool,
    pub youtube_hit: bool,
    pub denial_hit: bool,
    pub video_bytes: u64,
    pub ram_dirs: u32,
    pub disk_dirs: u32,
    pub encoder_time: Duration,
    pub decode_time: Duration,
    pub parallel: bool,
    pub samples: u32,
    pub lookups: u32,
    pub attempts: u32,
    pub candidates: usize,
    pub verified: bool,
    pub probe_fallback: bool,
    pub decoder_fallback: bool,
    pub failure: Option<Stage>,
    accepted: Option<(Instant, &'static str)>,
}

impl Timing {
    pub fn new() -> Self {
        let started = Instant::now();
        Self {
            started,
            handler_started: None,
            changed: started,
            stage: Stage::Admission,
            elapsed: [Duration::ZERO; Stage::Other as usize + 1],
            public: false,
            find: false,
            metadata_hit: false,
            result_hit: false,
            youtube_hit: false,
            denial_hit: false,
            video_bytes: 0,
            ram_dirs: 0,
            disk_dirs: 0,
            encoder_time: Duration::ZERO,
            decode_time: Duration::ZERO,
            parallel: false,
            samples: 0,
            lookups: 0,
            attempts: 0,
            candidates: 0,
            verified: false,
            probe_fallback: false,
            decoder_fallback: false,
            failure: None,
            accepted: None,
        }
    }

    // Time through the next transition, even if timeout() drops a future.
    pub fn enter(&mut self, stage: Stage) {
        let now = Instant::now();
        self.elapsed[self.stage as usize] += now - self.changed;
        self.changed = now;
        self.stage = stage;
    }

    pub fn failed(&mut self) {
        self.failure = Some(self.stage);
    }

    pub fn accepted(&mut self, route: &'static str) {
        self.accepted = Some((Instant::now(), route));
        self.enter(Stage::Other);
    }

    pub fn delivered(&self) -> bool {
        self.accepted.is_some()
    }

    pub fn report(&mut self, received: Option<Instant>, success: bool) {
        use Stage::*;
        if !self.public {
            return;
        }
        if !success && self.failure.is_none() {
            self.failed();
        }
        self.enter(Other);
        let ms = |step: Stage| self.elapsed[step as usize].as_millis() as u64;
        let (end, route) = self.accepted.unwrap_or((self.changed, "failed"));
        tracing::info!(
            route, mode = if self.find { "song" } else { "post" }, failure = ?self.failure,
            metadata_hit = self.metadata_hit, result_hit = self.result_hit,
            youtube_hit = self.youtube_hit, denial_hit = self.denial_hit,
            verify = self.verified, samples = self.samples, shazam_calls = self.lookups,
            probe_fallback = self.probe_fallback, decoder_fallback = self.decoder_fallback,
            candidates = self.candidates, attempts = self.attempts, video_bytes = self.video_bytes,
            ram_dirs = self.ram_dirs, disk_dirs = self.disk_dirs,
            before_audio_ms = received.map(|v| self.started.saturating_duration_since(v).as_millis() as u64),
            inbox_ms = received.zip(self.handler_started).map(|(v, handler)| handler.saturating_duration_since(v).as_millis() as u64),
            access_ms = self.handler_started.map(|v| self.started.saturating_duration_since(v).as_millis() as u64),
            admission_ms = ms(Admission), queue_ms = ms(Queue), resolve_ms = ms(Resolve),
            source_lock_ms = ms(SourceLock), result_cache_ms = ms(ResultCache),
            heavy_queue_ms = ms(HeavyQueue), video_ms = ms(Video),
            sample_ms = ms(Sample), fingerprint_ms = ms(Fingerprint), shazam_ms = ms(Shazam),
            song_lock_ms = ms(SongLock), file_cache_ms = ms(FileCache), file_api_ms = ms(FileApi),
            youtube_queue_ms = ms(YoutubeQueue), search_ms = ms(Search),
            download_ms = ms(Download), probe_ms = ms(Probe),
            transcode_ms = ms(Encode), mp3_ms = self.encoder_time.as_millis() as u64,
            decode_ms = self.decode_time.as_millis() as u64, parallel = self.parallel,
            validate_ms = ms(Validate),
            upload_ms = ms(Upload), text_ms = ms(Text),
            total_ms = end.duration_since(self.started).as_millis() as u64,
            webhook_to_api_ms = received.zip(self.accepted).map(|(v, (api, _))|
                api.saturating_duration_since(v).as_millis() as u64),
            "music timing"
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn music_reports_only_public_stage_counters() {
        let file = tempfile::NamedTempFile::new().unwrap();
        let log = tracing_subscriber::fmt()
            .without_time()
            .with_ansi(false)
            .with_target(false)
            .with_writer(std::sync::Mutex::new(file.reopen().unwrap()))
            .finish();
        tracing::subscriber::with_default(log, || {
            let mut private = Timing::new();
            private.accepted("private-sentinel");
            private.report(None, true);
            let mut t = Timing::new();
            t.public = true;
            t.handler_started = Some(t.started - Duration::from_millis(21));
            t.enter(Stage::Download);
            t.attempts += 1;
            t.failed();
            t.enter(Stage::Text);
            t.accepted("text");
            t.report(Some(t.started - Duration::from_millis(126)), true);
        });
        let log = std::fs::read_to_string(file.path()).unwrap();
        assert_eq!(log.lines().count(), 1);
        assert!(log.contains("music timing") && log.contains("failure=Some(Download)"));
        for key in [
            "attempts=1",
            "inbox_ms=105",
            "access_ms=21",
            "before_audio_ms=126",
            "queue_ms=",
            "download_ms=",
            "transcode_ms=",
            "mp3_ms=",
            "validate_ms=",
            "webhook_to_api_ms=",
        ] {
            assert!(log.contains(key), "{key}");
        }
        for forbidden in [
            "private-sentinel",
            "user_id",
            "chat_id",
            "title",
            "artist",
            "http",
            "token",
        ] {
            assert!(!log.contains(forbidden));
        }
    }
}
