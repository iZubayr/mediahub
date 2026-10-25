"""Conservative admission checks; no extra process or monitoring dependency."""

from pathlib import Path
import re
import asyncio
from collections import deque
import logging


logger = logging.getLogger(__name__)
FALLBACK_BUDGET = 256 * 1024 * 1024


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


def _process_memory():
    rss = pss = None
    try:
        match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", Path("/proc/self/status").read_text())
        rss = int(match[1]) * 1024 if match else None
    except OSError:
        pass
    try:
        data = Path("/proc/self/smaps_rollup").read_text()
        match = re.search(r"(?m)^Pss:\s+(\d+)\s+kB", data)
        if match:
            measured = int(match[1]) * 1024
            # A zero/malformed reading must not erase a real process budget.
            if measured > 0 and (rss is None or measured <= rss):
                swap = re.search(r"(?m)^SwapPss:\s+(\d+)\s+kB", data)
                pss = measured + (int(swap[1]) * 1024 if swap else 0)
    except OSError:
        pass
    return rss, pss


def _memory_budget():
    rss, pss = _process_memory()
    cgroups = []
    for limit_path, usage_path in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ):
        limit, usage = _integer(limit_path), _integer(usage_path)
        if limit is not None and usage is not None and 0 < limit < 2**60:
            cgroups.append((limit, usage))
    if cgroups:
        limit, usage = min(cgroups, key=lambda item: item[0] - item[1])
        return limit, usage, "cgroup", rss, pss
    # RSS counts every shared-library page in full. Adding another worker's
    # entire RSS to it rejected the idle 204.9 MiB webhook despite a much
    # smaller physical footprint. Prefer proportional resident memory when
    # the hosting platform hides the account cgroup; retain RSS as fallback.
    return FALLBACK_BUDGET, pss if pss is not None else rss, "pss" if pss is not None else "rss", rss, pss


def audio_memory_snapshot():
    limit, usage, basis, rss, pss = _memory_budget()
    def mb(value):
        return round(value / (1024 * 1024), 1) if value is not None else None
    return {"basis":basis, "used_mb":mb(usage), "budget_mb":mb(limit),
            "headroom_mb":mb(limit - usage) if usage is not None else None,
            "rss_mb":mb(rss), "pss_mb":mb(pss)}


def audio_memory_available(reserve_mb=48):
    """Use account usage when visible, otherwise PSS with a bounded reserve."""
    reserve = reserve_mb * 1024 * 1024
    limit, usage, basis, _, _ = _memory_budget()
    if usage is None:
        return True
    if basis != "cgroup" and usage + reserve > 240 * 1024 * 1024:
        _release_unused_memory()
        limit, usage, basis, _, _ = _memory_budget()
    allowed = usage is None or usage + reserve <= limit
    if not allowed:
        logger.warning("audio_memory_rejected basis=%s used_mb=%.1f reserve_mb=%s budget_mb=%.1f",
                       basis, usage / (1024 * 1024), reserve_mb, limit / (1024 * 1024))
    return allowed
