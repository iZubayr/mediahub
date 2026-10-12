"""Expired quota rows must not accumulate or erase current usage."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import Settings
from app.limits import RateLimiter
from test_atomic_admission import admission_db  # noqa: F401


@pytest.mark.asyncio
async def test_cleanup_includes_daily_retention_without_an_extra_round_trip():
    conn = MagicMock(execute=AsyncMock())
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    await RateLimiter(pool, Settings()).cleanup_old_buckets()

    conn.execute.assert_awaited_once()
    query, _, day = conn.execute.await_args.args
    assert "DELETE FROM mediahub_rate_daily" in query
    assert day == datetime.now(timezone.utc).date() - timedelta(days=2)


@pytest.mark.asyncio
async def test_cleanup_preserves_current_and_recent_quotas(admission_db):
    now = datetime.now(timezone.utc)
    today = now.date()
    bucket = int(now.timestamp() // 60)
    async with admission_db.pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO mediahub_rate_daily(user_id, day, count) VALUES(1, $1, 7)",
            [(today - timedelta(days=offset),) for offset in (0, 1, 2, 3, 100)],
        )
        await conn.executemany(
            "INSERT INTO mediahub_rate_minute(user_id, bucket, count) VALUES(1, $1, 3)",
            [(bucket,), (bucket - 4,), (bucket - 100,)],
        )

    await RateLimiter(admission_db.pool, Settings()).cleanup_old_buckets()

    async with admission_db.pool.acquire() as conn:
        days = await conn.fetch("SELECT day, count FROM mediahub_rate_daily ORDER BY day DESC")
        minutes = await conn.fetch("SELECT bucket, count FROM mediahub_rate_minute ORDER BY bucket DESC")
    assert [(row["day"], row["count"]) for row in days] == [
        (today - timedelta(days=offset), 7) for offset in (0, 1, 2)
    ]
    assert [(row["bucket"], row["count"]) for row in minutes] == [(bucket, 3), (bucket - 4, 3)]
