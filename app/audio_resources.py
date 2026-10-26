"""Conservative admission checks; no extra process or monitoring dependency."""

from pathlib import Path
import re
import asyncio
from collections import deque
import logging
from contextlib import asynccontextmanager, contextmanager, suppress

from .errors import AudioProcessingBusy


logger = logging.getLogger(__name__)
FALLBACK_BUDGET = 256 * 1024 * 1024
FALLBACK_HEADROOM = 16 * 1024 * 1024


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


class AudioReservations:
    """Reserve not-yet-started children across independent audio queues."""

    def __init__(self):
        self.reserved_mb = 0

    @contextmanager
    def claim(self, reserve_mb):
        required = self.reserved_mb + reserve_mb
        allowed = audio_reservation_available(required)
        if not allowed:
            _release_idle_source_workers()
            _release_unused_memory()
            allowed = audio_reservation_available(required)
        if allowed:
            self.reserved_mb += reserve_mb
        try:
            yield allowed
        finally:
            if allowed:
                self.reserved_mb -= reserve_mb


def audio_reservation_available(reserved_mb):
    limit, usage, basis, rss, _ = _memory_budget()
    if usage is None or rss is None:
        return True
    # Hidden cgroups: RSS already includes children that have started. Compare
    # that actual usage with parent + all reservations, avoiding double-count.
    # Visible cgroups include unrelated account usage; remain conservative.
    required = usage + reserved_mb * 1024 * 1024 if basis == "cgroup" else max(
        usage, rss + reserved_mb * 1024 * 1024)
    return required <= _safe_limit(limit, basis)


def _integer(path):
    try:
        value = Path(path).read_text().strip()
        return int(value) if value.isascii() and value.isdecimal() else None
    except (OSError, ValueError):
        return None


def _release_idle_source_workers():
    import sys
    client = sys.modules.get('app.music_source_client')
    if client is not None:
        client.release_idle_workers()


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


def _children_memory(*, include_pss=True):
    """Count live descendants, including children launched from worker threads."""
    pending, seen = ["self"], set()
    rss = pss = 0
    while pending and len(seen) < 128:
        parent = pending.pop()
        try:
            tasks = list(Path(f"/proc/{parent}/task").glob("*/children"))
        except OSError:
            continue
        for task in tasks:
            try:
                children = task.read_text().split()
            except OSError:
                continue
            for child in children:
                if not child.isdecimal() or child in seen:
                    continue
                seen.add(child)
                pending.append(child)
                try:
                    status = Path(f"/proc/{child}/status").read_text()
                    match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", status)
                    rss += int(match[1]) * 1024 if match else 0
                    if include_pss:
                        data = Path(f"/proc/{child}/smaps_rollup").read_text()
                        match = re.search(r"(?m)^Pss:\s+(\d+)\s+kB", data)
                        pss += int(match[1]) * 1024 if match else 0
                except OSError:
                    # An exiting child can disappear between these reads.
                    pass
    return rss, pss


def _cgroup_budget():
    cgroups = []
    for limit_path, usage_path in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ):
        limit, usage = _integer(limit_path), _integer(usage_path)
        if limit is not None and usage is not None and 0 < limit < 2**60:
            cgroups.append((limit, usage))
    if cgroups:
        return min(cgroups, key=lambda item: item[0] - item[1])
    return None


def _memory_budget():
    rss, pss = _process_memory()
    cgroup = _cgroup_budget()
    if cgroup is not None:
        limit, usage = cgroup
        return limit, usage, "cgroup", rss, pss
    # Self PSS shrinks while a forked child shares its pages, and excludes
    # the worker's new allocations entirely. It cannot guard a whole account.
    # With no cgroup, conservatively count RSS for the complete process tree.
    children_rss, children_pss = _children_memory()
    usage = rss + children_rss if rss is not None else (
        pss + children_pss if pss is not None else None)
    return FALLBACK_BUDGET, usage, "process_tree_rss" if rss is not None else "pss", rss, pss


def _safe_limit(limit, basis):
    return limit if basis == "cgroup" else max(0, limit - FALLBACK_HEADROOM)


def _audio_memory_pressure():
    """Cheap running-child check; never perform a GC from the monitor."""
    cgroup = _cgroup_budget()
    if cgroup is not None:
        limit, usage = cgroup
        return usage >= limit - FALLBACK_HEADROOM
    # status is cheap to read; avoid walking page tables via smaps_rollup
    # every 50 ms while a child is running.
    try:
        status = Path("/proc/self/status").read_text()
        match = re.search(r"(?m)^VmRSS:\s+(\d+)\s+kB", status)
        if match:
            rss = int(match[1]) * 1024 + _children_memory(include_pss=False)[0]
            return rss >= FALLBACK_BUDGET - FALLBACK_HEADROOM
    except OSError:
        pass
    return False


def audio_memory_pressure():
    if not _audio_memory_pressure():
        return False
    _release_idle_source_workers()
    return _audio_memory_pressure()


def audio_memory_snapshot():
    limit, usage, basis, rss, pss = _memory_budget()
    def mb(value):
        return round(value / (1024 * 1024), 1) if value is not None else None
    safe_limit = _safe_limit(limit, basis)
    return {"basis":basis, "used_mb":mb(usage), "budget_mb":mb(limit), "safe_budget_mb":mb(safe_limit),
            "headroom_mb":mb(safe_limit - usage) if usage is not None else None,
            "rss_mb":mb(rss), "pss_mb":mb(pss)}


def audio_memory_available(reserve_mb=48):
    """Use account usage when visible, otherwise the whole process tree."""
    reserve = reserve_mb * 1024 * 1024
    limit, usage, basis, _, _ = _memory_budget()
    if usage is None:
        return True
    if basis != "cgroup" and usage + reserve > _safe_limit(limit, basis) - 8 * 1024 * 1024:
        _release_idle_source_workers()
        _release_unused_memory()
        limit, usage, basis, _, _ = _memory_budget()
    elif basis == "cgroup" and usage + reserve > _safe_limit(limit, basis):
        _release_idle_source_workers()
        limit, usage, basis, _, _ = _memory_budget()
    allowed = usage is None or usage + reserve <= _safe_limit(limit, basis)
    if not allowed:
        logger.warning("audio_memory_rejected basis=%s used_mb=%.1f reserve_mb=%s budget_mb=%.1f",
                       basis, usage / (1024 * 1024), reserve_mb, limit / (1024 * 1024))
    return allowed


async def _stop_child(process):
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    await process.wait()


@asynccontextmanager
async def guard_audio_process(process, role, *, stop=None, pressure=None):
    """Watch only a running job; cancellation keeps its original meaning."""
    rejected = False
    stop = stop or _stop_child
    pressure = pressure or audio_memory_pressure

    async def monitor():
        nonlocal rejected
        while process.returncode is None:
            if pressure():
                rejected = True
                logger.warning("audio_child_memory_rejected kind=%s", role)
                await stop(process)
                return
            await asyncio.sleep(0.05)

    watcher = asyncio.create_task(monitor(), name=f"audio-memory-{role}")
    try:
        yield
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
    if rejected:
        raise AudioProcessingBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
