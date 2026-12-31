use crate::{
    config::Config,
    inline::Ticket,
    media::{Item, now},
};
use anyhow::Result;
use sha2::{Digest, Sha256};
use sqlx::PgPool;
use std::{
    collections::HashMap,
    sync::{Arc, Mutex, Weak, atomic::AtomicUsize},
    time::Duration,
};
use tokio::sync::{Mutex as AsyncMutex, Notify, Semaphore};

pub fn hash(key: impl AsRef<[u8]>) -> String {
    hex::encode(Sha256::digest(key))
}
pub struct Cache<V>(Mutex<HashMap<String, (u64, V)>>, usize);
impl<V: Clone> Cache<V> {
    pub fn new(cap: usize) -> Self {
        Self(Mutex::default(), cap)
    }
    pub fn get(&self, k: &str) -> Option<V> {
        self.0
            .lock()
            .unwrap()
            .get(k)
            .filter(|e| e.0 > now())
            .map(|e| e.1.clone())
    }
    pub fn put(&self, k: String, v: V, ttl: u64) {
        let mut map = self.0.lock().unwrap();
        if ttl == 0 || self.1 == 0 {
            map.remove(&k);
            return;
        }
        let time = now();
        map.retain(|_, entry| entry.0 > time);
        if map.len() >= self.1
            && !map.contains_key(&k)
            && let Some(first) = map.iter().min_by_key(|v| v.1.0).map(|e| e.0.clone())
        {
            map.remove(&first);
        }
        map.insert(k, (time.saturating_add(ttl), v));
    }
    pub fn remove(&self, k: &str) {
        self.0.lock().unwrap().remove(k);
    }
    pub fn take(&self, k: &str) -> Option<V> {
        self.0
            .lock()
            .unwrap()
            .remove(k)
            .filter(|(until, _)| *until > now())
            .map(|(_, v)| v)
    }
}
#[derive(Default)]
pub struct Locks(Mutex<HashMap<String, Weak<AsyncMutex<()>>>>);
impl Locks {
    pub fn lock_for(&self, key: &str) -> Arc<AsyncMutex<()>> {
        let mut map = self.0.lock().unwrap();
        map.retain(|_, v| v.strong_count() > 0);
        if let Some(l) = map.get(key).and_then(Weak::upgrade) {
            return l;
        }
        let lock = Arc::new(AsyncMutex::new(()));
        map.insert(key.into(), Arc::downgrade(&lock));
        lock
    }
}
#[derive(Clone)]
pub struct App(pub Arc<Inner>);
impl std::ops::Deref for App {
    type Target = Inner;
    fn deref(&self) -> &Inner {
        &self.0
    }
}
pub struct Inner {
    pub cfg: Config,
    pub db: PgPool,
    pub http: reqwest::Client,
    pub telegram_http: reqwest::Client,
    pub telegram: String,
    pub username: String,
    pub inbox: Notify,
    pub inbox_poll: AsyncMutex<()>,
    pub job_poll: AsyncMutex<()>,
    pub arrivals: Cache<std::time::Instant>,
    pub jobs: Notify,
    pub metadata: Cache<Vec<Item>>,
    pub post_gates: Cache<crate::media::Problem>,
    pub authorized_videos: Cache<Item>,
    pub next_recovery_read: std::sync::atomic::AtomicU64,
    pub video_headers: Cache<crate::mp4::VerifiedHeader>,
    pub rejected_urls: Cache<bool>,
    pub resolving: Locks,
    pub pending: Cache<String>,
    pub tickets: Cache<Ticket>,
    pub link_buttons: Cache<crate::media::Source>,
    pub denied_songs: Cache<(String, crate::media::Problem)>,
    pub youtube_matches: Cache<Vec<String>>,
    pub public_worker: crate::public_worker::Pool,
    pub extractors: Semaphore,
    pub relays: Arc<Semaphore>,
    pub job_count: AtomicUsize,
    pub update_count: AtomicUsize,
    pub audio_updates: Semaphore,
    pub audio: crate::audio::Queue,
    pub messages: Cache<String>,
    pub settings: Cache<i32>,
    pub settings_lock: tokio::sync::RwLock<()>,
    pub alerts: Cache<bool>,
}
impl App {
    #[cfg(test)]
    pub fn new(
        cfg: Config,
        db: PgPool,
        http: reqwest::Client,
        telegram: String,
        username: String,
    ) -> Self {
        Self::with_worker(
            cfg,
            db,
            http.clone(),
            http,
            telegram,
            username,
            Default::default(),
        )
    }
    pub fn with_worker(
        cfg: Config,
        db: PgPool,
        http: reqwest::Client,
        telegram_http: reqwest::Client,
        telegram: String,
        username: String,
        public_worker: crate::public_worker::Pool,
    ) -> Self {
        let slots = cfg.workers.clamp(1, 3);
        // Keep a general-purpose worker when all five music slots and
        // the short in-process queue are occupied. Respect smaller pools.
        let audio_updates = if cfg.updates > 5 {
            cfg.updates - 1
        } else {
            cfg.updates
        };
        Self(Arc::new(Inner {
            cfg,
            db,
            http,
            telegram_http,
            telegram,
            username,
            inbox: Notify::new(),
            inbox_poll: AsyncMutex::new(()),
            job_poll: AsyncMutex::new(()),
            arrivals: Cache::new(2048),
            jobs: Notify::new(),
            metadata: Cache::new(64),
            post_gates: Cache::new(128),
            authorized_videos: Cache::new(64),
            next_recovery_read: std::sync::atomic::AtomicU64::new(0),
            video_headers: Cache::new(128),
            rejected_urls: Cache::new(128),
            resolving: Locks::default(),
            pending: Cache::new(512),
            tickets: Cache::new(512),
            link_buttons: Cache::new(1024),
            denied_songs: Cache::new(256),
            youtube_matches: Cache::new(512),
            public_worker,
            extractors: Semaphore::new(slots),
            relays: Arc::new(Semaphore::new(2)),
            job_count: AtomicUsize::new(0),
            update_count: AtomicUsize::new(0),
            audio_updates: Semaphore::new(audio_updates),
            audio: Default::default(),
            messages: Cache::new(100),
            settings: Cache::new(16),
            settings_lock: Default::default(),
            alerts: Cache::new(32),
        }))
    }
    pub async fn setting(&self, key: &str) -> i32 {
        self.load_settings([key]).await[0]
    }
    // A cold request needs all these limits. Keep each key's own expiry
    // and admin invalidation, but acquire just one connection for misses.
    pub(crate) async fn load_settings<const N: usize>(&self, keys: [&str; N]) -> [i32; N] {
        // An older database read must not overwrite an admin change after
        // that change has committed and woken queued audio requests.
        let _read = self.settings_lock.read().await;
        let cached = keys.map(|key| self.settings.get(key));
        let missing: Vec<_> = keys
            .iter()
            .zip(cached)
            .filter_map(|(&k, v)| v.is_none().then_some(k))
            .collect();
        let result = if missing.is_empty() {
            Ok(Vec::new())
        } else {
            sqlx::query_as::<_, (String, i32)>(
                "SELECT setting_key, setting_value FROM mediahub_runtime_settings WHERE setting_key = ANY($1)"
            ).bind(&missing).fetch_all(&self.db).await
        };
        let cacheable = result.is_ok();
        let rows = result.unwrap_or_default();
        std::array::from_fn(|i| {
            let key = keys[i];
            if let Some(v) = cached[i] {
                return v;
            }
            let v = rows
                .iter()
                .find(|(k, _)| k == key)
                .map(|(_, v)| *v)
                .or_else(|| self.cfg.defaults.get(key).copied())
                .unwrap_or(1);
            let v = crate::ui::limit(key).map_or(v, |def| v.clamp(def.min_value, def.max_value));
            // A transient database error must not prime other settings with defaults.
            if cacheable {
                self.audio.resize(key, v);
                self.settings.put(key.into(), v, 10);
            }
            v
        })
    }
    pub async fn alert(&self, reason: &str) {
        if let Some(id) = self.cfg.alerts
            && self.alerts.get(reason).is_none()
        {
            self.alerts.put(reason.into(), true, 300);
            let _ = self.say(id, &format!("⚠️ MediaHub — {reason}")).await;
        }
    }
}
pub fn client() -> Result<reqwest::Client> {
    Ok(reqwest::Client::builder().user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
        .redirect(reqwest::redirect::Policy::none()).connect_timeout(Duration::from_secs(10)).timeout(Duration::from_secs(30)).build()?)
}

pub fn bot_client(c: &Config) -> Result<reqwest::Client> {
    let mut builder = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .pool_idle_timeout(Duration::from_secs(90))
        .pool_max_idle_per_host(c.workers + c.updates + 2)
        .tcp_keepalive(Duration::from_secs(30))
        .tcp_nodelay(true)
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(30));
    if c.telegram_base != crate::config::CLOUD_BOT_API {
        builder = builder.no_proxy();
    }
    Ok(builder.build()?)
}
