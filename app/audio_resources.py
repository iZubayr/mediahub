"""Conservative admission checks; no extra process or monitoring dependency."""

from pathlib import Path
import re
import asyncio
from collections import deque


class AudioSlots:
    """FIFO capacity that can be changed without cancelling running work."""

    def __init__(self, limit=1):
        self._limit = max(1, limit)
        self._active = 0
        self._waiters = deque()

    def set_limit(self, limit):
        self._limit = max(1, limit)
        self._wake()

    def _wake(self):
        while self._waiters and self._active < self._limit:
            waiter = self._waiters.popleft()
            if not waiter.done():
                self._active += 1
                waiter.set_result(True)

    def locked(self):
        return self._active >= self._limit or bool(self._waiters)

    async def acquire(self):
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        self._wake()
        try:
            return await waiter
        except asyncio.CancelledError:
            if not waiter.cancelled():
                self.release()
            else:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                self._wake()
            raise

    def release(self):
        self._active -= 1
        self._wake()

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, *args):
        self.release()


def audio_reserve_mb(slots, reserve_mb):
    # Hidden cgroups expose only the bot's RSS. Reserve a conservative child
    # footprint for every other granted heavy slot, including children that
    # have not finished importing yet. Raising concurrency must not bypass
    # the fallback 256 MiB budget through simultaneous process launches.
    return reserve_mb + max(0, getattr(slots, "_active", 1) - 1) * 64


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
