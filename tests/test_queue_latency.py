from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import Settings
from app.limits import RateLimiter
from app.models import DownloadJob
from app.queue import DownloadQueue
from app.webhook_inbox import WebhookInbox


def pool_for(conn):
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool


@pytest.mark.asyncio
async def test_idle_inbox_does_not_lock_out_incoming_commands():
    conn = MagicMock(fetchval=AsyncMock(return_value=False), execute=AsyncMock())
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)

    assert await inbox.claim() is None
    conn.transaction.assert_not_called()
    conn.execute.assert_not_awaited()
    conn.fetchval.assert_awaited_once()


@pytest.mark.asyncio
async def test_inbox_probe_is_only_a_hint_and_does_not_dispatch_stale_candidate():
    # A different worker can claim the update between the unlocked probe
    # and our admission lock. The locked claim's result is authoritative.
    conn = MagicMock(fetchval=AsyncMock(return_value=True),
                     fetchrow=AsyncMock(return_value=None), execute=AsyncMock())
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)

    assert await inbox.claim() is None
    conn.transaction.assert_called_once()
    conn.fetchrow.assert_awaited_once()
    conn.execute.assert_awaited_once_with("SELECT pg_advisory_xact_lock($1)", 123)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, "queued", "interrupted"])
async def test_media_claim_uses_one_round_trip_and_preserves_interruption(status):
    job = DownloadJob.create(user_id=1, chat_id=2, status_message_id=3,
                             source_url="https://instagram.com/p/test/")
    row = None if status is None else {
        "job_id": job.job_id, "user_id": 1, "chat_id": 2, "status_message_id": 3,
        "source_url": job.source_url, "created_at": datetime.now(timezone.utc), "status": status,
    }
    conn = MagicMock(fetchrow=AsyncMock(return_value=row), execute=AsyncMock())
    claimed = await DownloadQueue(pool_for(conn), Settings()).claim()

    if status is None:
        assert claimed is None
    else:
        assert claimed.job_id == job.job_id
        assert claimed.interrupted is (status == "interrupted")
    conn.fetchrow.assert_awaited_once()
    conn.execute.assert_not_awaited()
    conn.transaction.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("value,allowed", [(1, True), (10, True), (None, False)])
async def test_daily_limit_does_not_need_increment_then_undo(monkeypatch, value, allowed):
    monkeypatch.setattr("app.limits.get_int", AsyncMock(return_value=10))
    conn = MagicMock(fetchval=AsyncMock(return_value=value), execute=AsyncMock())

    assert await RateLimiter(pool_for(conn), Settings()).allow_daily_download(123) is allowed
    conn.fetchval.assert_awaited_once()
    conn.execute.assert_not_awaited()
    conn.transaction.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row,expected",
    [
        ({"allowed_per_minute": True, "allowed_per_day": True}, (True, True)),
        ({"allowed_per_minute": True, "allowed_per_day": False}, (True, False)),
        ({"allowed_per_minute": False, "allowed_per_day": False}, (False, False)),
    ],
)
async def test_combined_limits_use_one_atomic_database_call(monkeypatch, row, expected):
    async def get_limit(pool, key, settings):
        return {"requests_per_minute": 10, "daily_download_limit": 100}[key]

    monkeypatch.setattr("app.limits.get_int", get_limit)
    conn = MagicMock(fetchrow=AsyncMock(return_value=row), execute=AsyncMock())

    assert await RateLimiter(pool_for(conn), Settings()).allow_download(123) == expected

    conn.fetchrow.assert_awaited_once()
    query, user_id, _bucket, minute_limit, _day, daily_limit, count = conn.fetchrow.await_args.args
    assert "INSERT INTO mediahub_rate_minute" in query
    assert "INSERT INTO mediahub_rate_daily" in query
    assert "FROM minute_counter" in query
    assert (user_id, minute_limit, daily_limit) == (123, 10, 100)
    assert count == 1
    conn.execute.assert_not_awaited()
    conn.transaction.assert_not_called()
