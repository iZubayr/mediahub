import asyncio
from collections import OrderedDict
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import scheduler as module
from app.config import Settings
from app.models import DownloadJob
from app.worker_state import WorkerActivityTracker


def job(user):
    return DownloadJob.create(user_id=user, chat_id=user, status_message_id=1,
                              source_url=f"https://instagram.com/p/item{user}/")


class Queue:
    def __init__(self):
        self.rows = OrderedDict()
        self.admissions = []
        self.claims = 0
        self.specific_claims = 0

    async def enqueue_with_slot(self, request, *, start_immediately=False, enforce_user_limit=True):
        assert not enforce_user_limit
        self.admissions.append(start_immediately)
        self.rows[request.job_id] = [request, "processing" if start_immediately else "queued"]
        await asyncio.sleep(0)
        return True

    async def claim(self):
        self.claims += 1
        for row in self.rows.values():
            if row[1] == "queued":
                row[1] = "processing"
                return row[0]
        return None

    async def claim_job(self, key):
        self.specific_claims += 1
        row = self.rows.get(key)
        if row and row[1] == "queued":
            row[1] = "processing"
            return row[0]
        return None

    async def interrupt(self, request):
        if request.job_id in self.rows:
            self.rows[request.job_id][1] = "interrupted"

    async def requeue_unstarted(self, request):
        self.rows[request.job_id][1] = "queued"

    async def acknowledge(self, request, *, status="completed"):
        self.rows.pop(request.job_id, None)


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


def scheduler(queue, capacity=10):
    settings = Settings(WORKER_CONCURRENCY=capacity)
    activity = WorkerActivityTracker(capacity)
    return module.DownloadScheduler(MagicMock(), MagicMock(), queue, MagicMock(), MagicMock(), settings, activity)


@pytest.mark.asyncio
async def test_ten_start_directly_eleventh_waits_and_idle_does_not_poll_database(monkeypatch):
    queue = Queue()
    manager = scheduler(queue)
    releases = {user: asyncio.Event() for user in range(11)}
    started = []

    async def process(*args):
        request = args[-1]
        started.append(request.user_id)
        await releases[request.user_id].wait()
        queue.rows.pop(request.job_id)

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await until(lambda: not manager._scan_requested)
        baseline = queue.claims
        assert all(await asyncio.gather(*(manager.submit(job(user)) for user in range(10))))
        await until(lambda: len(started) == 10)
        assert queue.admissions == [True] * 10
        assert queue.claims == baseline and queue.specific_claims == 0
        assert manager.activity.active_count == 10
        assert await manager.submit(job(10))
        assert queue.admissions[-1] is False
        await asyncio.sleep(0)
        assert 10 not in started
        releases[0].set()
        await until(lambda: 10 in started)
        assert manager.activity.active_count == 10
        assert queue.specific_claims == 1
        for release in releases.values():
            release.set()
        await until(lambda: not manager._active)
        for _ in range(30):
            await asyncio.sleep(0)
        assert queue.claims == baseline
    finally:
        await manager.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_admission_reservations_prevent_oversubscription_under_a_burst(monkeypatch):
    queue = Queue()
    manager = scheduler(queue)
    started = set()
    maximum = 0
    release = asyncio.Event()

    async def process(*args):
        nonlocal maximum
        request = args[-1]
        started.add(request.job_id)
        maximum = max(maximum, manager.activity.active_count)
        await release.wait()
        queue.rows.pop(request.job_id)

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await until(lambda: not manager._scan_requested)
        # One user may submit the whole burst; the old per-user cap must not
        # turn waiting work into a rejection before it reaches overflow.
        requests = [job(777) for _ in range(35)]
        await asyncio.gather(*(manager.submit(request) for request in requests))
        await until(lambda: len(started) == 10)
        assert queue.admissions.count(True) == 10
        assert manager.pending_count == 25
        release.set()
        await until(lambda: len(started) == 35 and not manager._active)
        assert maximum <= 10 and not queue.rows
    finally:
        await manager.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_failed_task_does_not_cancel_sibling_and_capacity_is_reused(monkeypatch):
    queue = Queue()
    manager = scheduler(queue, 2)
    release = asyncio.Event()
    done = []

    async def process(*args):
        request = args[-1]
        if request.user_id == 1:
            raise RuntimeError("fixture failure")
        await release.wait()
        done.append(request.user_id)
        queue.rows.pop(request.job_id)

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await until(lambda: not manager._scan_requested)
        await asyncio.gather(manager.submit(job(1)), manager.submit(job(2)), manager.submit(job(3)))
        await until(lambda: manager.activity.active_count == 2)
        assert not done
        release.set()
        await until(lambda: set(done) == {2, 3})
        assert not runner.done()
    finally:
        await manager.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_shutdown_interrupts_active_jobs_and_preserves_queued_jobs(monkeypatch):
    queue = Queue()
    manager = scheduler(queue, 1)
    blocked = asyncio.Event()

    async def process(*args):
        await blocked.wait()

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await until(lambda: not manager._scan_requested)
        first, second = job(1), job(2)
        await manager.submit(first)
        await manager.submit(second)
        await until(lambda: manager.activity.active_count == 1)
        await manager.close()
        assert queue.rows[first.job_id][1] == "interrupted"
        assert queue.rows[second.job_id][1] == "queued"
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_recovery_scan_reserves_its_slot_during_concurrent_admission(monkeypatch):
    queue = Queue()
    existing = job(0)
    queue.rows[existing.job_id] = [existing, "queued"]
    entered, proceed = asyncio.Event(), asyncio.Event()
    original = queue.claim

    async def delayed_claim():
        entered.set()
        await proceed.wait()
        return await original()

    queue.claim = delayed_claim
    manager = scheduler(queue, 1)
    block = asyncio.Event()

    async def process(*args):
        await block.wait()

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await entered.wait()
        await manager.submit(job(1))
        assert queue.admissions == [False]
        proceed.set()
        await until(lambda: manager.activity.active_count == 1)
        assert len(manager._active) == 1
    finally:
        await manager.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
