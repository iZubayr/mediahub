import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import worker
from app.config import Settings
from app.models import DownloadJob
from app.queue import DownloadQueue
from app.worker_state import WorkerActivityTracker


def fake_pool(conn):
    @asynccontextmanager
    async def acquire():
        yield conn

    @asynccontextmanager
    async def transaction():
        yield

    conn.transaction = transaction
    return MagicMock(acquire=acquire)


def job():
    return DownloadJob.create(user_id=1, chat_id=2, status_message_id=42, source_url="https://instagram.com/p/x/")


@pytest.mark.asyncio
async def test_stale_jobs_keep_message_ids_and_do_not_return_to_upload_queue():
    conn = MagicMock(
        fetchrow=AsyncMock(return_value={"interrupted_count": 2, "released_slot_count": 1}),
        execute=AsyncMock(),
    )
    queue = DownloadQueue(fake_pool(conn), Settings(STUCK_JOB_TIMEOUT_SECONDS=120))
    assert await queue.recover_stuck() == 2
    query, threshold = conn.fetchrow.await_args.args
    assert "SET status = 'interrupted'" in query
    assert "WHERE status = 'processing'" in query and "claimed_at <" in query
    assert threshold == 120
    assert "NOT EXISTS" in query and "active.created_at <" in query
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_claim_interrupted_job_preserves_original_chat_and_status_message():
    original = job()
    conn = MagicMock(fetchrow=AsyncMock(return_value={
        "job_id": original.job_id, "user_id": 1, "chat_id": 2, "status_message_id": 42,
        "source_url": original.source_url, "created_at": datetime.now(timezone.utc), "status": "interrupted",
    }), execute=AsyncMock())
    claimed = await DownloadQueue(fake_pool(conn), Settings()).claim()
    assert claimed.interrupted and claimed.status_message_id == 42 and claimed.chat_id == 2
    query = conn.fetchrow.await_args.args[0]
    assert "'interrupted'" in query and "FOR UPDATE SKIP LOCKED" in query


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_shutdown_handoff_preserves_interrupted_delivery_state(interrupted):
    original = job()
    original.interrupted = interrupted
    conn = MagicMock(execute=AsyncMock())
    await DownloadQueue(fake_pool(conn), Settings()).requeue_unstarted(original)
    query, *arguments = conn.execute.await_args.args
    assert arguments == [original.job_id, "interrupted" if interrupted else "queued"]
    assert "SET status = $2" in query and "status = 'processing'" in query


@pytest.fixture
def delivery(monkeypatch):
    bot = MagicMock(edit_message_text=AsyncMock(), delete_message=AsyncMock())
    downloader = MagicMock(resolve=AsyncMock(), cleanup=AsyncMock())
    queue = MagicMock(acknowledge=AsyncMock(), touch=AsyncMock(), interrupt=AsyncMock())
    limiter = MagicMock(release_job_slot=AsyncMock())
    history = AsyncMock()
    monkeypatch.setattr(worker, "get_text", AsyncMock(return_value="checking"))
    return bot, MagicMock(), queue, limiter, downloader, Settings(), job(), history


@pytest.mark.asyncio
async def test_interrupted_upload_gets_final_warning_without_redownload(delivery):
    bot, _, queue, limiter, downloader, _, original, history = delivery
    original.interrupted = True
    await worker.process_job(*delivery[:-1])
    downloader.resolve.assert_not_awaited()
    warning = bot.edit_message_text.await_args.kwargs
    assert warning["message_id"] == 42 and warning["chat_id"] == 2
    assert "server uzilishi" in warning["text"] and warning["text"].startswith("❌")
    bot.delete_message.assert_not_awaited()
    queue.acknowledge.assert_awaited_once_with(original)
    limiter.release_job_slot.assert_not_awaited()


@pytest.mark.asyncio
async def test_shutdown_preserves_unfinished_job_for_restart(delivery):
    _, _, queue, limiter, downloader, _, original, history = delivery
    started = asyncio.Event()

    async def resolve(*args):
        started.set()
        await asyncio.Event().wait()

    downloader.resolve.side_effect = resolve
    task = asyncio.create_task(worker.process_job(*delivery[:-1]))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    queue.interrupt.assert_awaited_once_with(original)
    queue.acknowledge.assert_not_awaited()
    limiter.release_job_slot.assert_not_awaited()
    history.assert_not_awaited()
    assert str(original.job_id) not in worker._status_tasks


@pytest.mark.asyncio
async def test_new_durable_job_wakes_sleeping_worker_without_extra_worker():
    tracker = WorkerActivityTracker()
    waiter = asyncio.create_task(tracker.wait_for_work(timeout=10))
    await asyncio.sleep(0)
    tracker.notify_queued()
    await asyncio.wait_for(waiter, timeout=0.5)
    assert tracker.is_idle


@pytest.mark.asyncio
async def test_queue_wakeup_before_wait_is_not_lost():
    tracker = WorkerActivityTracker()
    tracker.notify_queued()
    await asyncio.wait_for(tracker.wait_for_work(timeout=10), timeout=0.5)


@pytest.mark.asyncio
async def test_recovery_loop_checks_every_30_seconds_even_with_old_timeout(monkeypatch):
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    queue = MagicMock(recover_stuck=AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        await worker.stuck_job_recovery_loop(queue, Settings(STUCK_JOB_TIMEOUT_SECONDS=600))
    assert sleep.await_args_list[0].args == (30,)
    queue.recover_stuck.assert_awaited_once()
