"""Conservative admission checks; no extra process or monitoring dependency."""

from pathlib import Path
import re


def _integer(path):
    try:
        value = Path(path).read_text().strip()
        return int(value) if value.isascii() and value.isdecimal() else None
    except (OSError, ValueError):
        return None


def _release_unused_memory():
    """Return already-free glibc arenas before a memory-sensitive child."""
    try:
        import gc
        import ctypes
        import sys
        if sys.platform.startswith("linux"):
            gc.collect()
            trim = ctypes.CDLL(None).malloc_trim
            trim.argtypes = [ctypes.c_size_t]
            trim.restype = ctypes.c_int
            trim(0)
    except (AttributeError, OSError):
        pass


def audio_memory_available(reserve_mb=48):
    """Reject new heavy work when a visible cgroup has too little headroom."""
    reserve = reserve_mb * 1024 * 1024
    visible_limit = False
    for limit_path, usage_path in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ):
        limit, usage = _integer(limit_path), _integer(usage_path)
        if limit is not None and usage is not None and 0 < limit < 2**60:
            visible_limit = True
            if limit - usage < reserve:
                return False
    try:
        match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", Path("/proc/self/status").read_text())
        # When the host hides its cgroup, reserve space for the child inside
        # the supported 256 MiB budget instead of checking the parent alone.
        if match and not visible_limit:
            usage = int(match.group(1)) * 1024
            if usage + reserve > 240 * 1024 * 1024:
                _release_unused_memory()
                refreshed = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", Path("/proc/self/status").read_text())
                if refreshed:
                    usage = int(refreshed.group(1)) * 1024
            if usage + reserve > 256 * 1024 * 1024:
                return False
    except OSError:
        pass
    return True
