import asyncio

import pytest

from app import audio_resources as resources


_real_available = resources.audio_reservation_available
MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def real_reservations(monkeypatch):
    monkeypatch.setattr(resources, "audio_reservation_available", _real_available)
    monkeypatch.setattr(resources, "_release_unused_memory", lambda: None)


def budget(monkeypatch, parent, total, basis="process_tree_rss"):
    monkeypatch.setattr(resources, "_memory_budget", lambda:
                        (256*MIB, total*MIB, basis, parent*MIB, parent*MIB))


def test_independent_queues_reserve_children_before_they_have_started(monkeypatch):
    budget(monkeypatch, 155, 155)
    pool = resources.AudioReservations()
    with pool.claim(56) as song:
        assert song
        with pool.claim(32) as post:
            assert not post  # 155 + 56 + 32 exceeds the 240 MiB safe ceiling.
        assert pool.reserved_mb == 56
    assert pool.reserved_mb == 0


def test_running_child_is_not_counted_twice_and_parallel_post_is_admitted(monkeypatch):
    budget(monkeypatch, 150, 150)
    pool = resources.AudioReservations()
    with pool.claim(56) as song:
        assert song
        budget(monkeypatch, 150, 200)
        with pool.claim(32) as post:
            assert post  # max(actual 200, parent 150 + reserves 88) == 238.
            assert pool.reserved_mb == 88
        assert pool.reserved_mb == 56
    assert pool.reserved_mb == 0


def test_actual_usage_and_visible_account_usage_still_bound_reservations(monkeypatch):
    budget(monkeypatch, 150, 245)
    assert not resources.audio_reservation_available(32)
    budget(monkeypatch, 150, 235, basis="cgroup")
    assert not resources.audio_reservation_available(32)


@pytest.mark.asyncio
async def test_cancelled_work_releases_its_memory_reservation(monkeypatch):
    budget(monkeypatch, 150, 150)
    pool, started = resources.AudioReservations(), asyncio.Event()

    async def work():
        with pool.claim(56) as admitted:
            assert admitted
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(work())
    await started.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert pool.reserved_mb == 0
