"""FIFO audio capacity and read-only memory diagnostics."""

from pathlib import Path
import re
import os
from itertools import islice
import asyncio
from collections import deque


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


def _child_index():
    """Bounded same-user PPID lookup on Linux without CONFIG_PROC_CHILDREN."""
    index = {}
    try:
        with os.scandir("/proc") as entries:
            for entry in islice(entries, 1024):
                if not entry.name.isdecimal():
                    continue
                try:
                    if entry.stat(follow_symlinks=False).st_uid != os.getuid():
                        continue
                    # Only the numeric parent ID from stat. Never read cmdline or environ.
                    fields = Path(entry.path, "stat").read_bytes().rsplit(b") ", 1)[-1].split()
                    if len(fields) >= 2 and fields[1].isdigit():
                        index.setdefault(fields[1].decode(), []).append(entry.name)
                except OSError:
                    continue
    except OSError:
        pass
    return index


def _children_memory(*, include_pss=True):
    """Count live descendants, including children launched from worker threads."""
    pending, seen = [str(os.getpid())], set()
    rss = pss = 0
    index = None
    while pending and len(seen) < 128:
        parent = pending.pop()
        children = []
        try:
            tasks = list(Path(f"/proc/{parent}/task").glob("*/children"))
        except OSError:
            continue
        if not tasks:
            if index is None:
                index = _child_index()
            children = index.get(parent, ())
        else:
            for task in tasks:
                try:
                    children.extend(task.read_text().split())
                except OSError:
                    continue
        for child in children:
            if len(seen) >= 128:
                break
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
    # RSS can count shared pages more than once. This is a diagnostic estimate,
    # never an admission rule or a reason to stop a running job.
    children_rss, children_pss = _children_memory()
    usage = rss + children_rss if rss is not None else (
        pss + children_pss if pss is not None else None)
    return FALLBACK_BUDGET, usage, "process_tree_rss" if rss is not None else "pss", rss, pss


def _safe_limit(limit, basis):
    return limit if basis == "cgroup" else max(0, limit - FALLBACK_HEADROOM)


def audio_memory_snapshot():
    limit, usage, basis, rss, pss = _memory_budget()
    def mb(value):
        return round(value / (1024 * 1024), 1) if value is not None else None
    safe_limit = _safe_limit(limit, basis)
    return {"enforced":False, "basis":basis, "used_mb":mb(usage), "budget_mb":mb(limit), "safe_budget_mb":mb(safe_limit),
            "headroom_mb":mb(safe_limit - usage) if usage is not None else None,
            "rss_mb":mb(rss), "pss_mb":mb(pss)}
