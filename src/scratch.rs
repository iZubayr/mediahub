//! Private, bounded scratch space for media tools. Video delivery streams
//! directly to Telegram and never creates a scratch copy.
use std::{io, path::Path};
use tempfile::TempDir;

fn private_dir(root: &Path) -> io::Result<TempDir> {
    let mut builder = tempfile::Builder::new();
    builder.prefix("mediahub-");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        builder.permissions(std::fs::Permissions::from_mode(0o700));
    }
    builder.tempdir_in(root)
}

pub(crate) struct Scratch {
    dir: TempDir,
    #[cfg(target_os = "linux")]
    _reservation: Option<ram::Reservation>,
}

impl Scratch {
    pub(crate) fn path(&self) -> &Path {
        self.dir.path()
    }

    // After validation the input is no longer needed. A slow upload should
    // only hold the MP3's bytes, not the full input and output reservations.
    pub(crate) async fn ready(&mut self, source: &str, output: &Path) {
        #[cfg(target_os = "linux")]
        if let Some(reservation) = &mut self._reservation
            && matches!(source, "source.mp4" | "input.media")
            && output.parent() == Some(self.dir.path())
            && let Ok(meta) = tokio::fs::metadata(output).await
            && tokio::fs::remove_file(self.dir.path().join(source))
                .await
                .is_ok()
        {
            reservation.shrink(meta.len());
        }
        #[cfg(not(target_os = "linux"))]
        let _ = (source, output);
    }

    pub(crate) fn in_ram(&self) -> bool {
        #[cfg(target_os = "linux")]
        return self._reservation.is_some();
        #[cfg(not(target_os = "linux"))]
        false
    }

    pub(crate) fn new(disk: &Path, budget: u64, bytes: u64) -> io::Result<Self> {
        #[cfg(target_os = "linux")]
        if budget > 0
            && let Some(temp) = ram::create(bytes, budget)
        {
            return Ok(temp);
        }
        #[cfg(not(target_os = "linux"))]
        let _ = (budget, bytes);
        Ok(Self {
            dir: private_dir(disk)?,
            #[cfg(target_os = "linux")]
            _reservation: None,
        })
    }
}

pub(crate) struct Tool;

pub(crate) async fn reserve_tool() -> Tool {
    #[cfg(target_os = "linux")]
    ram::acquire().await;
    Tool
}

impl Drop for Tool {
    fn drop(&mut self) {
        #[cfg(target_os = "linux")]
        ram::release();
    }
}

/// Temporary-file reservations, not measurements of the system's free RAM.
pub(crate) fn usage() -> (u64, u64, u64) {
    #[cfg(target_os = "linux")]
    return ram::usage();
    #[cfg(not(target_os = "linux"))]
    (0, 0, 0)
}

#[cfg(target_os = "linux")]
mod ram {
    use super::*;
    use std::{fs, sync::Mutex};

    const SHM: &str = "/dev/shm";
    const TMPFS_MAGIC: i64 = 0x0102_1994;
    const MARGIN: u64 = 64 << 20;
    // Conservative allowance for a newly started yt-dlp process. The
    // resident extractor is already included in observed memory usage.
    const PER_TOOL: u64 = 64 << 20;
    struct Usage {
        files: u64,
        peak: u64,
        tools: u64,
    }
    static USED: Mutex<Usage> = Mutex::new(Usage {
        files: 0,
        peak: 0,
        tools: 0,
    });
    static CHANGED: tokio::sync::Notify = tokio::sync::Notify::const_new();

    pub(super) fn usage() -> (u64, u64, u64) {
        let u = USED.lock().unwrap();
        (u.files, u.peak, u.tools)
    }

    impl Usage {
        fn can_start(&self, free: Option<u64>) -> bool {
            // Always allow the first command to make progress, even if
            // the parent holds a file reservation until that command ends.
            self.tools == 0
                || free.is_some_and(|n| {
                    n.saturating_sub(self.files) >= MARGIN + PER_TOOL * (self.tools + 1)
                })
        }
    }

    pub(super) async fn acquire() {
        loop {
            let wake = CHANGED.notified();
            let free = memory_available();
            {
                let mut used = USED.lock().unwrap();
                if used.can_start(free) {
                    used.tools += 1;
                    return;
                }
            }
            wake.await;
        }
    }

    pub(super) fn release() {
        USED.lock().unwrap().tools -= 1;
        CHANGED.notify_waiters();
    }

    pub(super) struct Reservation(u64);
    impl Reservation {
        pub(super) fn shrink(&mut self, bytes: u64) {
            let released = self.0.saturating_sub(bytes.saturating_add(2 << 20));
            self.0 -= released;
            USED.lock().unwrap().files -= released;
            CHANGED.notify_waiters();
        }
    }
    impl Drop for Reservation {
        fn drop(&mut self) {
            if let Ok(mut used) = USED.lock() {
                used.files -= self.0;
            }
            CHANGED.notify_waiters();
        }
    }

    fn number(file: &str) -> Option<u64> {
        fs::read_to_string(file).ok()?.trim().parse().ok()
    }
    fn memory_available() -> Option<u64> {
        let mem = fs::read_to_string("/proc/meminfo").ok()?;
        let mut available = mem
            .lines()
            .find_map(|line| line.strip_prefix("MemAvailable:"))?
            .split_whitespace()
            .next()?
            .parse::<u64>()
            .ok()?
            .checked_mul(1024)?;
        // A container may have far less memory than the host reports.
        for (limit, usage) in [
            ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
            (
                "/sys/fs/cgroup/memory.high",
                "/sys/fs/cgroup/memory.current",
            ),
            (
                "/sys/fs/cgroup/memory/memory.limit_in_bytes",
                "/sys/fs/cgroup/memory/memory.usage_in_bytes",
            ),
        ] {
            if let Some(limit) = number(limit) {
                available = available.min(limit.saturating_sub(number(usage)?));
            }
        }
        Some(available)
    }
    fn room(disk: u64, mem: u64, reserved: u64, needed: u64) -> bool {
        let Some(total) = reserved.checked_add(needed) else {
            return false;
        };
        total <= disk.saturating_sub(8 << 20) && total <= mem.saturating_sub(MARGIN)
    }
    pub(super) fn create(bytes: u64, budget: u64) -> Option<Scratch> {
        // Include a margin for encoders, partial files and filesystem blocks.
        let needed = bytes.checked_add(2 << 20)?;
        let fs = rustix::fs::statfs(SHM).ok()?;
        if fs.f_type as i64 != TMPFS_MAGIC {
            return None;
        }
        let vfs = rustix::fs::statvfs(SHM).ok()?;
        let free = vfs.f_bavail.checked_mul(vfs.f_frsize)?;
        let memory = memory_available()?;
        let mut used = USED.lock().ok()?;
        let memory = memory.saturating_sub(PER_TOOL * used.tools);
        if used.files.checked_add(needed)? > budget || !room(free, memory, used.files, needed) {
            return None;
        }
        let dir = private_dir(Path::new(SHM)).ok()?;
        used.files += needed;
        used.peak = used.peak.max(used.files);
        Some(Scratch {
            dir,
            _reservation: Some(Reservation(needed)),
        })
    }

    #[test]
    fn extra_processes_must_fit_beside_temp_files() {
        let mut used = Usage {
            files: 20 << 20,
            peak: 0,
            tools: 0,
        };
        assert!(used.can_start(None));
        used.tools = 1;
        assert!(!used.can_start(None));
        assert!(!used.can_start(Some(200 << 20)));
        assert!(used.can_start(Some(256 << 20)));
        used.tools = 4;
        assert!(!used.can_start(Some(384 << 20)));
        assert!(used.can_start(Some(512 << 20)));
    }

    #[test]
    fn honors_both_limits_and_simultaneous_claims() {
        let mib = 1 << 20;
        assert!(room(128 * mib, 256 * mib, 0, 100 * mib));
        assert!(!room(64 * mib, 256 * mib, 0, 100 * mib));
        assert!(!room(128 * mib, 128 * mib, 0, 100 * mib));
        assert!(!room(128 * mib, 256 * mib, 32 * mib, 100 * mib));
        assert!(!room(u64::MAX, u64::MAX, 123, u64::MAX));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn falls_back_when_disabled_or_impossible_and_removes_files() {
        let fallback = tempfile::tempdir().unwrap();
        for (budget, size) in [(0, 1), (1 << 20, 1), (u64::MAX, u64::MAX)] {
            let dir = Scratch::new(fallback.path(), budget, size).unwrap();
            assert!(!dir.in_ram());
            assert_eq!(dir.path().parent(), Some(fallback.path()));
            let test = dir.path().join("part");
            std::fs::write(&test, b"data").unwrap();
            drop(dir);
            assert!(!test.exists());
        }
    }
    #[cfg(target_os = "linux")]
    #[tokio::test]
    async fn validated_audio_releases_its_ram_input_before_upload() {
        let Some(mut dir) = ram::create(10 << 20, 192 << 20) else {
            return;
        };
        let source = dir.path().join("input.media");
        let out = dir.path().join("song.mp3");
        std::fs::write(&source, b"source").unwrap();
        std::fs::write(&out, b"verified").unwrap();
        dir.ready("input.media", &out).await;
        assert!(!source.exists());
        assert_eq!(std::fs::read(&out).unwrap(), b"verified");
    }
    #[cfg(target_os = "linux")]
    #[test]
    fn real_tmpfs_is_private_and_released() {
        use std::os::unix::fs::PermissionsExt;
        let Some(dir) = ram::create(1 << 20, 192 << 20) else {
            eprintln!("RAM disk unavailable, disk fallback active");
            return;
        };
        assert_eq!(dir.path().parent(), Some(Path::new("/dev/shm")));
        assert!(dir.in_ram());
        assert_eq!(
            dir.path().metadata().unwrap().permissions().mode() & 0o777,
            0o700
        );
        let path = dir.path().to_owned();
        std::fs::write(path.join("part"), vec![0; 1 << 20]).unwrap();
        drop(dir);
        assert!(!path.exists());
        eprintln!("verified private /dev/shm scratch and cleanup");
    }
}
