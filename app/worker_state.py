import asyncio
import logging


logger = logging.getLogger(__name__)


class WorkerActivityTracker:
    """Local worker activity and wakeup hints; Postgres owns all job state.

    Missing a wakeup only delays a poll. It can never lose a download.
    """

    def __init__(self, capacity: int | None = None, name: str = "worker") -> None:
        if capacity is not None and capacity < 1:
            raise ValueError("Worker capacity must be positive")
        self._active_count = 0
        self._capacity = capacity
        self._name = name
        self._lock = asyncio.Lock()
        self._queued = asyncio.Event()

    def notify_queued(self) -> None:
        """Wake fixed worker tasks only after the job is durable in Postgres."""
        self._queued.set()
        if self.is_saturated:
            logger.info(
                "work_queued_while_saturated worker_pool=%s active=%s capacity=%s",
                self._name,
                self._active_count,
                self._capacity,
            )

    async def wait_for_work(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._queued.wait(), timeout=timeout)
            self._queued.clear()
        except TimeoutError:
            pass

    @property
    def is_idle(self) -> bool:
        return self._active_count == 0

    @property
    def is_saturated(self) -> bool:
        return self._capacity is not None and self._active_count >= self._capacity

    @property
    def active_count(self) -> int:
        return self._active_count

    @property
    def capacity(self) -> int | None:
        return self._capacity

    async def enter(self) -> None:
        async with self._lock:
            self._active_count += 1

    async def exit(self) -> None:
        async with self._lock:
            self._active_count = max(0, self._active_count - 1)
