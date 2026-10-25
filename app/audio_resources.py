"""Conservative admission checks; no extra process or monitoring dependency."""

from pathlib import Path
import re


def _integer(path):
    try:
        value = Path(path).read_text().strip()
        return int(value) if value.isascii() and value.isdecimal() else None
    except (OSError, ValueError):
        return None


def audio_memory_available(reserve_mb=80):
    """Reject new heavy work when a visible cgroup has too little headroom."""
    reserve = reserve_mb * 1024 * 1024
    for limit_path, usage_path in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ):
        limit, usage = _integer(limit_path), _integer(usage_path)
        if limit is not None and usage is not None and 0 < limit < 2**60 and limit - usage < reserve:
            return False
    try:
        match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", Path("/proc/self/status").read_text())
        # This is a fallback ceiling for the parent, not a claim about the
        # account's memory quota. Child JS heap and concurrency are bounded too.
        if match and int(match.group(1)) > 248 * 1024:
            return False
    except OSError:
        pass
    return True
