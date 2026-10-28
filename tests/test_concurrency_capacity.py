import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import db, webhook_inbox
from app.config import Settings
from app.worker_state import WorkerActivityTracker


def configured_settings(**overrides) -> Settings:
    values = {
        "TELEGRAM_BOT_TOKEN": "123:test",
        "DATABASE_URL": "postgresql://unused",
        "PUBLIC_BASE_URL": "https://bot.example",
        "TELEGRAM_WEBHOOK_SECRET": "s" * 32,
        **overrides,
    }
    return Settings(_env_file=None, **values)


def test_database_pool_auto_sizes_for_all_concurrency_sources() -> None:
    settings = configured_settings(
        WORKER_CONCURRENCY=2,
        WEBHOOK_UPDATE_WORKERS=4,
        WEBHOOK_MAX_CONNECTIONS=2,
    )

    # 2*3 media finalization + 4*2 update work + 2 ingress +
    # 3 maintenance loops + one health/headroom slot.
    assert settings.effective_database_pool_max_size == 20
    assert settings.effective_database_pool_min_size == 2


def test_explicit_pool_cap_is_respected_without_invalid_minimum() -> None:
    settings = configured_settings(DATABASE_POOL_MAX_SIZE=1, DATABASE_POOL_MIN_SIZE=4)
    assert settings.effective_database_pool_max_size == 1
    assert settings.effective_database_pool_min_size == 1


@pytest.mark.asyncio
async def test_create_pool_uses_derived_capacity_and_query_initializer(monkeypatch) -> None:
    conn = MagicMock(execute=AsyncMock())
    raw_pool = MagicMock(close=AsyncMock())
    raw_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    raw_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    create = AsyncMock(return_value=raw_pool)
    monkeypatch.setattr(db.asyncpg, "create_pool", create)
    settings = configured_settings(WORKER_CONCURRENCY=3, WEBHOOK_UPDATE_WORKERS=2)

    observed = await db.create_pool(settings)

    kwargs = create.await_args.kwargs
    assert kwargs["min_size"] == settings.effective_database_pool_min_size
    assert kwargs["max_size"] == settings.effective_database_pool_max_size
    assert callable(kwargs["init"])
    assert isinstance(observed, db.ObservedPool)


@pytest.mark.asyncio
async def test_worker_tracker_logs_work_that_arrives_when_all_slots_are_busy(caplog) -> None:
    tracker = WorkerActivityTracker(capacity=2, name="media")
    await tracker.enter()
    await tracker.enter()

    with caplog.at_level(logging.INFO, logger="app.worker_state"):
        tracker.notify_queued()

    assert tracker.is_saturated
    assert "work_queued_while_saturated worker_pool=media active=2 capacity=2" in caplog.text
    await tracker.exit()
    assert not tracker.is_saturated


class _FakeAcquire:
    async def __aenter__(self):
        await asyncio.sleep(0)
        return object()

    async def __aexit__(self, *_exc_info):
        return False

    def __await__(self):
        return self.__aenter__().__await__()


class _SaturatedPool:
    def acquire(self, *, timeout=None):
        return _FakeAcquire()

    def get_size(self):
        return 5

    def get_idle_size(self):
        return 0

    def get_max_size(self):
        return 5


@pytest.mark.asyncio
async def test_pool_saturation_and_acquire_wait_are_visible(caplog) -> None:
    pool = db.ObservedPool(_SaturatedPool(), wait_log_ms=0)

    with caplog.at_level(logging.INFO, logger="app.db"):
        async with pool.acquire():
            pass

    assert "database_pool_saturated size=5 idle=0 max_size=5" in caplog.text
    assert "database_pool_acquire wait_ms=" in caplog.text
    assert "saturated=True" in caplog.text


def test_query_timing_never_logs_arguments(caplog) -> None:
    secret_argument = "https://signed.example/private-token"
    record = SimpleNamespace(
        query="SELECT file_id FROM mediahub_telegram_file_cache WHERE source_key=$1",
        args=(secret_argument,),
        elapsed=0.012,
        exception=None,
    )

    with caplog.at_level(logging.INFO, logger="app.db"):
        db._log_query(record, slow_query_ms=250, log_all=True)

    assert "database_query query_id=" in caplog.text
    assert "elapsed_ms=12.0" in caplog.text
    assert secret_argument not in caplog.text


def test_fast_query_is_debug_by_default_but_slow_query_is_warning(caplog) -> None:
    fast = SimpleNamespace(query="SELECT 1", args=(), elapsed=0.012, exception=None)
    slow = SimpleNamespace(query="SELECT 1", args=(), elapsed=0.300, exception=None)

    with caplog.at_level(logging.INFO, logger="app.db"):
        db._log_query(fast, slow_query_ms=250)
        db._log_query(slow, slow_query_ms=250)

    assert caplog.text.count("database_query query_id=") == 1
    assert "elapsed_ms=300.0" in caplog.text


def test_disabled_query_log_skips_sql_normalization_and_hashing(monkeypatch, caplog):
    summary = MagicMock(side_effect=AssertionError("Disabled log must not inspect SQL"))
    monkeypatch.setattr(db, "_query_summary", summary)
    record = SimpleNamespace(query="SELECT 1", args=(), elapsed=0.001, exception=None)
    with caplog.at_level(logging.INFO, logger="app.db"):
        db._log_query(record, slow_query_ms=250)
    summary.assert_not_called()


@pytest.mark.parametrize("elapsed,error,log_all,level", [
    (0.001, None, False, logging.DEBUG),
    (0.001, None, True, logging.INFO),
    (0.300, None, False, logging.WARNING),
    (0.001, RuntimeError("private detail"), False, logging.WARNING),
])
def test_query_diagnostics_remain_available_at_the_enabled_level(caplog, elapsed, error, log_all, level):
    record = SimpleNamespace(query="SELECT 1", args=("private argument",), elapsed=elapsed, exception=error)
    with caplog.at_level(level, logger="app.db"):
        db._log_query(record, slow_query_ms=250, log_all=log_all)
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == level
    assert "private" not in caplog.text


@pytest.mark.asyncio
async def test_inbox_worker_counts_active_handler_slots(monkeypatch) -> None:
    class OneUpdateInbox:
        def __init__(self) -> None:
            self.activity = WorkerActivityTracker(capacity=1, name="webhook_update")
            self.settings = SimpleNamespace(poll_interval_seconds=1)

        async def claim(self):
            return {"update_id": 1}

    inbox = OneUpdateInbox()

    async def cancel_during_update(current_inbox, _dispatcher, _bot, _row):
        assert current_inbox.activity.active_count == 1
        assert current_inbox.activity.is_saturated
        raise asyncio.CancelledError

    monkeypatch.setattr(webhook_inbox, "process_update", cancel_during_update)
    with pytest.raises(asyncio.CancelledError):
        await webhook_inbox.inbox_worker(inbox, MagicMock(), MagicMock())
    assert inbox.activity.active_count == 0
