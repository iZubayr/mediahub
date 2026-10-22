import asyncio

import pytest

from app.worker_state import WorkerActivityTracker


@pytest.mark.asyncio
async def test_starts_idle() -> None:
    tracker = WorkerActivityTracker()
    assert tracker.is_idle is True


@pytest.mark.asyncio
async def test_not_idle_while_a_worker_is_active() -> None:
    tracker = WorkerActivityTracker()
    await tracker.enter()
    assert tracker.is_idle is False


@pytest.mark.asyncio
async def test_idle_again_after_exit() -> None:
    tracker = WorkerActivityTracker()
    await tracker.enter()
    await tracker.exit()
    assert tracker.is_idle is True


@pytest.mark.asyncio
async def test_multiple_workers_all_must_exit_before_idle() -> None:
    tracker = WorkerActivityTracker()
    await tracker.enter()
    await tracker.enter()
    await tracker.exit()
    assert tracker.is_idle is False  # one worker still active
    await tracker.exit()
    assert tracker.is_idle is True


@pytest.mark.asyncio
async def test_exit_never_goes_negative() -> None:
    tracker = WorkerActivityTracker()
    await tracker.exit()  # exit without a matching enter
    assert tracker.is_idle is True


@pytest.mark.asyncio
async def test_notification_during_claim_is_not_lost_before_wait():
    tracker = WorkerActivityTracker()
    generation = tracker.work_generation
    tracker.notify_queued()  # Arrives while the empty database claim is in flight.
    await asyncio.wait_for(tracker.wait_for_work(None, after_generation=generation), timeout=0.2)


@pytest.mark.asyncio
async def test_one_notification_wakes_all_waiting_workers():
    tracker = WorkerActivityTracker()
    waiters = [asyncio.create_task(tracker.wait_for_work(None, after_generation=0)) for _ in range(4)]
    await asyncio.sleep(0)
    tracker.notify_queued()
    await asyncio.wait_for(asyncio.gather(*waiters), timeout=0.2)
