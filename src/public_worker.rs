//! Long-lived anonymous Instagram extractors on private, framed pipes.
use crate::media::{Fetch, Problem, Source, classify};
use std::{
    ffi::OsString,
    process::Stdio,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::{Child, Command},
    sync::Mutex,
};

const HELPER: &str = include_str!("public_worker.py");
const HEALTH_CHECK: Duration = Duration::from_secs(5);
#[derive(Default)]
pub struct Pool(Option<Arc<Workers>>);
struct Workers {
    launch: Launch,
    slots: Vec<Mutex<Option<Worker>>>,
    limited_until: std::sync::Mutex<Option<Instant>>,
}
struct Launch {
    python: String,
    args: Vec<OsString>,
    warm_session: bool,
}

struct Worker {
    child: Child,
    uses: u64,
}
impl Worker {
    async fn start(launch: &Launch) -> Fetch<Self> {
        tokio::time::timeout(Duration::from_secs(20), Self::spawn(launch))
            .await
            .map_err(|_| Problem::Timeout)?
    }
    async fn spawn(launch: &Launch) -> Fetch<Self> {
        let mut cmd = Command::new(&launch.python);
        cmd.env_clear()
            .args(["-I", "-u", "-c", HELPER])
            .args(&launch.args);
        if launch.warm_session {
            cmd.env("MEDIAHUB_WARM_SESSION", "1");
        }
        for key in [
            "PATH",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "WINDIR",
            "PROGRAMDATA",
            "TEMP",
            "TMP",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        ] {
            if let Some(v) = std::env::var_os(key) {
                cmd.env(key, v);
            }
        }
        let child = cmd
            .kill_on_drop(true)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| Problem::Tool)?;
        let mut worker = Self { child, uses: 0 };
        let (tag, body, init) = worker.frame().await?;
        if tag != b'R' || !body.is_empty() || init != 0 {
            return Err(Problem::Tool);
        }
        Ok(worker)
    }
    async fn frame(&mut self) -> Fetch<(u8, Vec<u8>, u32)> {
        let out = self.child.stdout.as_mut().ok_or(Problem::Tool)?;
        let tag = out.read_u8().await.map_err(|_| Problem::Tool)?;
        let size = out.read_u32().await.map_err(|_| Problem::Tool)?;
        let init = out.read_u32().await.map_err(|_| Problem::Tool)?;
        if tag == b'L' && size != 4 {
            return Err(Problem::Tool);
        }
        if size > 8 << 20 || (tag == b'E' && size > 65536) {
            return Err(Problem::Size);
        }
        let mut buf = vec![0; size as usize];
        out.read_exact(&mut buf).await.map_err(|_| Problem::Tool)?;
        Ok((tag, buf, init))
    }
    fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}
impl Workers {
    fn retry_after(&self) -> u64 {
        self.limited_until
            .lock()
            .unwrap()
            .and_then(|until| until.checked_duration_since(Instant::now()))
            .map_or(0, |left| left.as_secs() + 1)
    }

    fn limit(&self, seconds: u32) {
        let until = Instant::now() + Duration::from_secs(seconds.max(1).into());
        let mut guard = self.limited_until.lock().unwrap();
        *guard = Some(guard.map_or(until, |prev| prev.max(until)));
    }

    // Never take a busy pipe away from its owner. A timeout, cancellation,
    // broken pipe or crashed interpreter leaves a slot empty for recovery.
    async fn repair(&self) {
        for slot in &self.slots {
            if self.retry_after() > 0 {
                return;
            }
            let Ok(mut slot) = slot.try_lock() else {
                continue;
            };
            if !slot.as_mut().is_some_and(Worker::alive) {
                slot.take();
                match Worker::start(&self.launch).await {
                    Ok(worker) => {
                        *slot = Some(worker);
                        tracing::info!("anonymous extractor restarted");
                    }
                    Err(_) => tracing::warn!("anonymous extractor restart failed"),
                }
            }
        }
    }
}
impl Pool {
    pub(crate) fn retry_after(&self) -> u64 {
        self.0.as_ref().map_or(0, |pool| pool.retry_after())
    }
    pub(crate) fn capacity(&self) -> usize {
        self.0.as_ref().map_or(0, |workers| workers.slots.len())
    }
    pub async fn checked(
        python: &str,
        cli: &Command,
        count: usize,
        warm_session: bool,
    ) -> Fetch<Self> {
        let started = Instant::now();
        let launch = Launch {
            python: python.to_owned(),
            args: cli.as_std().get_args().map(OsString::from).collect(),
            warm_session,
        };
        let workers = futures_util::future::try_join_all(
            (0..count.clamp(1, 3)).map(|_| Worker::start(&launch)),
        )
        .await?;
        let pool = Arc::new(Workers {
            launch,
            limited_until: Default::default(),
            slots: workers.into_iter().map(|w| Mutex::new(Some(w))).collect(),
        });
        let weak = Arc::downgrade(&pool);
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(HEALTH_CHECK).await;
                let Some(workers) = weak.upgrade() else {
                    return;
                };
                workers.repair().await;
            }
        });
        tracing::info!(
            workers = pool.slots.len(),
            startup_ms = started.elapsed().as_millis() as u64,
            warm_session,
            "anonymous extractor ready"
        );
        Ok(Self(Some(pool)))
    }

    pub async fn try_post<T>(
        &self,
        s: &Source,
        parse: impl FnOnce(&[u8]) -> Fetch<T>,
    ) -> Option<Fetch<T>> {
        if !matches!(s.kind.as_str(), "reel" | "p" | "tv") {
            return Some(Err(Problem::Invalid));
        }
        let workers = self.0.as_ref()?;
        if self.retry_after() > 0 {
            return Some(Err(Problem::Limited));
        }
        Some(
            async {
                // Queue behind the first available interpreter. The caller's
                // deadline covers queueing, recovery, writing and reading.
                let queued = Instant::now();
                let mut slot = if workers.slots.len() == 1 {
                    workers.slots[0].lock().await
                } else {
                    let (guard, _, pending) = futures_util::future::select_all(
                        workers.slots.iter().map(|slot| Box::pin(slot.lock())),
                    )
                    .await;
                    drop(pending);
                    guard
                };
                let queue_ms = queued.elapsed().as_millis() as u64;
                // A preceding request can receive a Retry-After while we wait.
                if workers.retry_after() > 0 {
                    return Err(Problem::Limited);
                }
                let start = Instant::now();
                // Ownership across awaits prevents an abandoned frame from ever
                // being consumed by the next request.
                let mut idle = slot.take();
                let ready = idle.as_mut().is_some_and(Worker::alive);
                let mut worker = match idle.filter(|_| ready) {
                    Some(w) => w,
                    None => Worker::start(&workers.launch).await?,
                };
                let startup_ms = start.elapsed().as_millis() as u64;
                let request = Instant::now();
                worker
                    .child
                    .stdin
                    .as_mut()
                    .ok_or(Problem::Tool)?
                    .write_all(format!("{}\n", s.link()).as_bytes())
                    .await
                    .map_err(|_| Problem::Tool)?;
                let (tag, body, init_ms) = worker.frame().await?;
                let result = match tag {
                    b'V' => parse(&body),
                    b'L' => {
                        let wait = u32::from_be_bytes(body.try_into().map_err(|_| Problem::Tool)?);
                        workers.limit(wait);
                        Err(Problem::Limited)
                    }
                    b'E' => Err(classify(&String::from_utf8_lossy(&body))),
                    b'S' => Err(Problem::Size),
                    _ => return Err(Problem::Tool),
                };
                let lookup_ms =
                    (request.elapsed().as_millis() as u64).saturating_sub(init_ms.into());
                tracing::info!(
                    queue_ms,
                    startup_ms,
                    init_ms,
                    lookup_ms,
                    process_ready = ready,
                    reused = worker.uses > 0,
                    success = result.is_ok(),
                    reason = ?result.as_ref().err(),
                    retry_after_s = workers.retry_after(),
                    "anonymous extractor"
                );
                worker.uses = worker.uses.saturating_add(1);
                *slot = Some(worker);
                result
            }
            .await,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    fn source() -> Source {
        Source::post("p", "Test").unwrap()
    }

    #[tokio::test]
    async fn refuses_story() {
        let pool = Pool::default();
        let story = Source::parse("https://instagram.com/stories/fixture/").unwrap();
        assert_eq!(
            pool.try_post(&story, |_| Ok(())).await,
            Some(Err(Problem::Invalid))
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn contention_waits_for_an_open_pipe_instead_of_spawning_cli() {
        let pool =
            fixture(r#"while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done"#)
                .await;
        let guard = pool.0.as_ref().unwrap().slots[0].lock().await;
        let post = source();
        let lookup = pool.try_post(&post, |b| Ok(b[0]));
        tokio::pin!(lookup);
        assert!(
            tokio::time::timeout(Duration::from_millis(25), &mut lookup)
                .await
                .is_err()
        );
        drop(guard);
        assert_eq!(lookup.await, Some(Ok(b'X')));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn instagram_wait_stops_the_next_queued_lookup() {
        let pool = fixture(
            r#"read -r line
printf 'L\000\000\000\004\000\000\000\000\000\000\000\052'
while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done"#,
        )
        .await;
        let first = source();
        let second = Source::post("reel", "Another").unwrap();
        let (a, b) = tokio::join!(
            pool.try_post(&first, |_| Ok(())),
            pool.try_post(&second, |_| Ok(()))
        );
        assert_eq!(a, Some(Err(Problem::Limited)));
        assert_eq!(b, Some(Err(Problem::Limited)));
        let workers = pool.0.as_ref().unwrap();
        assert_eq!(workers.slots[0].lock().await.as_ref().unwrap().uses, 1);
        workers.limit(1);
        assert!((40..=42).contains(&pool.retry_after()));
        *workers.limited_until.lock().unwrap() = Some(Instant::now() - Duration::from_secs(1));
        assert_eq!(pool.retry_after(), 0);
        assert_eq!(pool.try_post(&second, |b| Ok(b[0])).await, Some(Ok(b'X')));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn one_process_survives_multiple_client_rotations() {
        let pool =
            fixture(r#"while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done"#)
                .await;
        let pid = pool.0.as_ref().unwrap().slots[0]
            .lock()
            .await
            .as_ref()
            .unwrap()
            .child
            .id();
        for i in 1..=75 {
            assert_eq!(
                pool.try_post(&source(), |b| Ok(b[0])).await,
                Some(Ok(b'X')),
                "request {i}"
            );
        }
        assert_eq!(
            pool.0.as_ref().unwrap().slots[0]
                .lock()
                .await
                .as_ref()
                .unwrap()
                .child
                .id(),
            pid
        );
    }

    #[cfg(unix)]
    async fn fixture(script: &str) -> Pool {
        let child = Command::new("sh")
            .arg("-c")
            .arg(script)
            .kill_on_drop(true)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        Pool(Some(Arc::new(Workers {
            limited_until: Default::default(),
            launch: Launch {
                python: "/no/second/process".into(),
                args: Vec::new(),
                warm_session: false,
            },
            slots: vec![Mutex::new(Some(Worker { child, uses: 0 }))],
        })))
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn second_lane_remains_available_and_dead_process_is_repaired() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let script = dir.path().join("worker");
        std::fs::write(
            &script,
            r#"#!/bin/sh
printf 'R\000\000\000\000\000\000\000\000'
while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done
"#,
        )
        .unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700)).unwrap();
        let pool = Pool::checked(script.to_str().unwrap(), &Command::new("unused"), 2, false)
            .await
            .unwrap();
        assert_eq!(pool.capacity(), 2);
        let workers = pool.0.as_ref().unwrap();
        let mut busy = workers.slots[0].lock().await;
        let result = tokio::time::timeout(
            Duration::from_secs(2),
            pool.try_post(&source(), |b| Ok(b[0])),
        )
        .await;
        assert_eq!(result.unwrap(), Some(Ok(b'X')));
        let first = busy.as_mut().unwrap();
        let old_pid = first.child.id();
        first.child.kill().await.unwrap();
        drop(busy);
        workers.repair().await;
        let mut fixed = workers.slots[0].lock().await;
        assert!(fixed.as_mut().unwrap().alive());
        assert_ne!(fixed.as_ref().unwrap().child.id(), old_pid);
        assert_eq!(workers.slots[1].lock().await.as_ref().unwrap().uses, 1);
    }
    #[cfg(unix)]
    #[tokio::test]
    async fn checked_helper_serves_first_request_without_respawn() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let script = dir.path().join("fixture");
        std::fs::write(
            &script,
            r#"#!/bin/sh
printf 'R\000\000\000\000\000\000\000\000'
read -r line
[ "$line" = "https://www.instagram.com/p/Test/" ] || exit 1
printf 'V\000\000\000\001\000\000\000\000X'
read -r line
"#,
        )
        .unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700)).unwrap();
        let pool = Pool::checked(script.to_str().unwrap(), &Command::new("unused"), 1, false)
            .await
            .unwrap();
        assert_eq!(
            pool.0.as_ref().unwrap().slots[0]
                .lock()
                .await
                .as_ref()
                .unwrap()
                .uses,
            0
        );
        assert_eq!(pool.try_post(&source(), |b| Ok(b[0])).await, Some(Ok(b'X')));
        let guard = pool.0.as_ref().unwrap().slots[0].lock().await;
        assert_eq!(guard.as_ref().unwrap().uses, 1);
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn two_leases_parse_twice_and_keep_a_synchronized_pipe_on_rejection() {
        let pool =
            fixture(r#"while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done"#)
                .await;
        assert_eq!(pool.try_post(&source(), |b| Ok(b[0])).await, Some(Ok(b'X')));
        assert_eq!(
            pool.0.as_ref().unwrap().slots[0]
                .lock()
                .await
                .as_ref()
                .unwrap()
                .uses,
            1
        );
        assert_eq!(
            pool.try_post(&source(), |_| Err::<(), _>(Problem::Age))
                .await,
            Some(Err(Problem::Age))
        );
        assert_eq!(
            pool.0.as_ref().unwrap().slots[0]
                .lock()
                .await
                .as_ref()
                .unwrap()
                .uses,
            2
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn failures_drop_worker_and_preserve_gate() {
        for (script, reason) in [
            (
                r#"read -r line; printf 'E\000\000\000\007\000\000\000\000private'"#,
                Problem::Private,
            ),
            (
                r#"read -r line; printf 'V\001\000\000\000\000\000\000\000'"#,
                Problem::Size,
            ),
            (
                r#"read -r line; printf 'V\000\000\000\001\000\000\000\000'"#,
                Problem::Tool,
            ),
        ] {
            let pool = fixture(script).await;
            assert_eq!(
                pool.try_post(&source(), |_| Ok(())).await,
                Some(Err(reason))
            );
            assert_eq!(
                pool.0.as_ref().unwrap().slots[0].lock().await.is_none(),
                reason != Problem::Private
            );
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn cancellation_discards_inflight_pipe() {
        let pool = fixture("read -r line; read -r line").await;
        assert!(
            tokio::time::timeout(
                Duration::from_millis(100),
                pool.try_post(&source(), |_| Ok(()))
            )
            .await
            .is_err()
        );
        assert!(pool.0.as_ref().unwrap().slots[0].lock().await.is_none());
    }
}
