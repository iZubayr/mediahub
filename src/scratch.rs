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

    pub(crate) fn new(disk: &Path, use_ram: bool, bytes: u64) -> io::Result<Self> {
        #[cfg(target_os = "linux")]
        if use_ram && let Some(temp) = ram::create(bytes) {
            return Ok(temp);
        }
        #[cfg(not(target_os = "linux"))]
        let _ = (use_ram, bytes);
        Ok(Self {
            dir: private_dir(disk)?,
            #[cfg(target_os = "linux")]
            _reservation: None,
        })
    }
}

#[cfg(target_os = "linux")]
mod ram {
    use super::*;
    use std::{fs, sync::Mutex};

    const SHM: &str = "/dev/shm";
    const TMPFS_MAGIC: i64 = 0x0102_1994;
    static RESERVED: Mutex<u64> = Mutex::new(0);

    pub(super) struct Reservation(u64);
    impl Drop for Reservation {
        fn drop(&mut self) {
            if let Ok(mut total) = RESERVED.lock() {
                *total -= self.0;
            }
        }
    }

    fn number(file: &str) -> Option<u64> {
        fs::read_to_string(file).ok()?.trim().parse().ok()
    }
    fn memory_available() -> Option<u64> {
        let mem = fs::read_to_string("/proc/meminfo").ok()?;
        let host = mem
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
                "/sys/fs/cgroup/memory/memory.limit_in_bytes",
                "/sys/fs/cgroup/memory/memory.usage_in_bytes",
            ),
        ] {
            if let Some(limit) = number(limit) {
                return Some(host.min(limit.saturating_sub(number(usage)?)));
            }
        }
        Some(host)
    }
    fn room(disk: u64, mem: u64, reserved: u64, needed: u64) -> bool {
        let Some(total) = reserved.checked_add(needed) else {
            return false;
        };
        total <= disk.saturating_sub(8 << 20) && total <= mem.saturating_sub(64 << 20)
    }
    pub(super) fn create(bytes: u64) -> Option<Scratch> {
        // Include a margin for encoders, partial files and filesystem blocks.
        let needed = bytes.checked_add(2 << 20)?;
        let fs = rustix::fs::statfs(SHM).ok()?;
        if fs.f_type as i64 != TMPFS_MAGIC {
            return None;
        }
        let vfs = rustix::fs::statvfs(SHM).ok()?;
        let free = vfs.f_bavail.checked_mul(vfs.f_frsize)?;
        let memory = memory_available()?;
        let mut total = RESERVED.lock().ok()?;
        if !room(free, memory, *total, needed) {
            return None;
        }
        let dir = private_dir(Path::new(SHM)).ok()?;
        *total += needed;
        Some(Scratch {
            dir,
            _reservation: Some(Reservation(needed)),
        })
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
        for (enabled, size) in [(false, 1), (true, u64::MAX)] {
            let dir = Scratch::new(fallback.path(), enabled, size).unwrap();
            assert_eq!(dir.path().parent(), Some(fallback.path()));
            let test = dir.path().join("part");
            std::fs::write(&test, b"data").unwrap();
            drop(dir);
            assert!(!test.exists());
        }
    }
    #[cfg(target_os = "linux")]
    #[test]
    fn real_tmpfs_is_private_and_released() {
        use std::os::unix::fs::PermissionsExt;
        let Some(dir) = ram::create(1 << 20) else {
            eprintln!("RAM disk unavailable, disk fallback active");
            return;
        };
        assert_eq!(dir.path().parent(), Some(Path::new("/dev/shm")));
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
