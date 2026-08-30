import asyncio


class WorkerActivityTracker:
    """Local worker activity and wakeup hints; Postgres owns all job state.

    Missing a wakeup only delays a poll. It can never lose a download.
    """

    def __init__(self) -> None:
        self._active_count = 0
        self._lock = asyncio.Lock()
        self._queued = asyncio.Event()

    def notify_queued(self) -> None:
        """Wake fixed worker tasks only after the job is durable in Postgres."""
        self._queued.set()

    async def wait_for_work(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._queued.wait(), timeout=timeout)
            self._queued.clear()
        except TimeoutError:
            pass

    @property
    def is_idle(self) -> bool:
        return self._active_count == 0

    async def enter(self) -> None:
        async with self._lock:
            self._active_count += 1

    async def exit(self) -> None:
        async with self._lock:
            self._active_count = max(0, self._active_count - 1)
