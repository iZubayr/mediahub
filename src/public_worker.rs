//! One optional anonymous yt-dlp lease. The caller still checks every post.
use crate::media::{Fetch, Problem, Source, classify};
use std::{
    process::Stdio,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::{Child, Command},
    sync::Mutex,
};

const IDLE: Duration = Duration::from_secs(120);
const HELPER: &str = include_str!("public_worker.py");
#[derive(Default)]
pub struct Pool(Arc<Mutex<Option<Worker>>>);
struct Worker {
    child: Child,
    last: Instant,
    uses: u8,
}
impl Worker {
    async fn start(python: &str, cli: &Command) -> Fetch<Self> {
        let mut cmd = Command::new(python);
        cmd.env_clear()
            .args(["-I", "-u", "-c", HELPER])
            .args(cli.as_std().get_args());
        for key in [
            "PATH",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "SYSTEMROOT",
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
        let mut worker = Self {
            child,
            last: Instant::now(),
            uses: 0,
        };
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
        if size > 8 << 20 || (tag == b'E' && size > 65536) {
            return Err(Problem::Size);
        }
        let mut buf = vec![0; size as usize];
        out.read_exact(&mut buf).await.map_err(|_| Problem::Tool)?;
        Ok((tag, buf, init))
    }
}
impl Pool {
    // Keep the child that passed the startup check. No URL is written and
    // no Instagram connection is opened until a real request leases it.
    pub async fn checked(python: &str, cli: &Command) -> Fetch<Self> {
        let worker = tokio::time::timeout(Duration::from_secs(15), Worker::start(python, cli))
            .await
            .map_err(|_| Problem::Timeout)??;
        let pool = Self::default();
        pool.park(&mut *pool.0.lock().await, worker);
        Ok(pool)
    }

    fn park(&self, slot: &mut Option<Worker>, mut w: Worker) {
        w.last = Instant::now();
        *slot = Some(w);
        let weak = Arc::downgrade(&self.0);
        tokio::spawn(async move {
            tokio::time::sleep(IDLE).await;
            if let Some(pool) = weak.upgrade() {
                let mut slot = pool.lock().await;
                if slot.as_ref().is_some_and(|w| w.last.elapsed() >= IDLE) {
                    slot.take();
                }
            }
        });
    }

    // Contention uses the original CLI within the existing extractor semaphore.
    // Take ownership across awaits: cancellation or any failure drops the child.
    pub async fn try_post<T>(
        &self,
        python: &str,
        cli: &Command,
        s: &Source,
        parse: impl FnOnce(&[u8]) -> Fetch<T>,
    ) -> Option<Fetch<T>> {
        let mut slot = self.0.try_lock().ok()?;
        Some(
            async {
                if !matches!(s.kind.as_str(), "reel" | "p" | "tv") {
                    return Err(Problem::Invalid);
                }
                let start = Instant::now();
                let mut idle = slot.take();
                let ready = idle.as_mut().is_some_and(|w| {
                    w.last.elapsed() < IDLE && matches!(w.child.try_wait(), Ok(None))
                });
                let mut w = match idle.filter(|_| ready) {
                    Some(w) => w,
                    None => Worker::start(python, cli).await?,
                };
                let startup_ms = start.elapsed().as_millis() as u64;
                let request = Instant::now();
                w.child
                    .stdin
                    .as_mut()
                    .ok_or(Problem::Tool)?
                    .write_all(format!("{}\n", s.link()).as_bytes())
                    .await
                    .map_err(|_| Problem::Tool)?;
                let (tag, body, init_ms) = w.frame().await?;
                let item = match tag {
                    b'V' => parse(&body)?,
                    b'E' => return Err(classify(&String::from_utf8_lossy(&body))),
                    b'S' => return Err(Problem::Size),
                    _ => return Err(Problem::Tool),
                };
                let lookup_ms =
                    (request.elapsed().as_millis() as u64).saturating_sub(init_ms.into());
                tracing::info!(
                    startup_ms,
                    init_ms,
                    lookup_ms,
                    process_ready = ready,
                    reused = w.uses > 0,
                    "anonymous extractor"
                );
                w.uses += 1;
                if w.uses < 24 {
                    self.park(&mut slot, w);
                }
                Ok(item)
            }
            .await,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn source() -> Source {
        Source::post("p", "Test").unwrap()
    }

    #[tokio::test]
    async fn refuses_story_and_does_not_queue_on_busy_worker() {
        let pool = Pool::default();
        let cmd = Command::new("unused");
        let story = Source::parse("https://instagram.com/stories/fixture/").unwrap();
        assert_eq!(
            pool.try_post("unused", &cmd, &story, |_| Ok(())).await,
            Some(Err(Problem::Invalid))
        );
        let _guard = pool.0.lock().await;
        assert!(
            pool.try_post("unused", &cmd, &source(), |_| Ok(()))
                .await
                .is_none()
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
        let pool = Pool::default();
        *pool.0.lock().await = Some(Worker {
            child,
            last: Instant::now(),
            uses: 0,
        });
        pool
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
        let cmd = Command::new("unused");
        let pool = Pool::checked(script.to_str().unwrap(), &cmd).await.unwrap();
        assert_eq!(pool.0.lock().await.as_ref().unwrap().uses, 0);
        assert_eq!(
            pool.try_post("/no/second/process", &cmd, &source(), |b| Ok(b[0]))
                .await,
            Some(Ok(b'X'))
        );
        let mut guard = pool.0.lock().await;
        let child = guard.as_mut().unwrap();
        assert_eq!(child.uses, 1);
        child.last = Instant::now() - IDLE;
        drop(guard);
        assert_eq!(
            pool.try_post("/no/second/process", &cmd, &source(), |_| Ok(()))
                .await,
            Some(Err(Problem::Tool))
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn two_leases_parse_twice_and_discard_on_rejection() {
        let pool =
            fixture(r#"while read -r line; do printf 'V\000\000\000\001\000\000\000\000X'; done"#)
                .await;
        let cmd = Command::new("unused");
        assert_eq!(
            pool.try_post("unused", &cmd, &source(), |b| Ok(b[0])).await,
            Some(Ok(b'X'))
        );
        assert_eq!(pool.0.lock().await.as_ref().unwrap().uses, 1);
        assert_eq!(
            pool.try_post("unused", &cmd, &source(), |_| Err::<(), _>(Problem::Age))
                .await,
            Some(Err(Problem::Age))
        );
        assert!(pool.0.lock().await.is_none());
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
                pool.try_post("unused", &Command::new("unused"), &source(), |_| Ok(()))
                    .await,
                Some(Err(reason))
            );
            assert!(pool.0.lock().await.is_none());
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn cancellation_discards_inflight_pipe() {
        let pool = fixture("read -r line; read -r line").await;
        let cmd = Command::new("unused");
        assert!(
            tokio::time::timeout(
                Duration::from_millis(100),
                pool.try_post("unused", &cmd, &source(), |_| Ok(()))
            )
            .await
            .is_err()
        );
        assert!(pool.0.lock().await.is_none());
    }
}
