import asyncio
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

import asyncpg

from .config import Settings
from .db import DOWNLOAD_ADMISSION_LOCK_KEY, DOWNLOAD_ADMISSION_LOCK_NAMESPACE
from .runtime_settings import get_int


class RateLimiter:
    """Postgres-backed replacement for the original Redis rate limiter.

    Uses UPSERT (INSERT ... ON CONFLICT) instead of Redis INCR/EXPIRE. The
    normal download path applies minute and daily limits in one statement;
    old minute buckets are removed by a periodic maintenance loop.

    Limit VALUES are read via runtime_settings.get_int(), which returns an
    admin-customized override if one was saved via the admin panel,
    otherwise the .env default — so admins can tune limits live without a
    redeploy.
    """

    def __init__(self, pool: asyncpg.Pool, settings: Settings) -> None:
        self.pool = pool
        self.settings = settings

    async def allow_download(self, user_id: int, *, count: int = 1) -> tuple[bool, bool]:
        """Apply the minute and daily limits in one atomic database call.

        The minute counter records one submitted message. The daily counter
        charges its valid links together, only if the whole batch fits and the
        minute check succeeds. For a single link this is the
        same final state as the old parallel checks followed by a compensating
        ``release_daily_download`` call, without exposing that compensation to
        a connection failure.
        """
        if not isinstance(count, int) or count < 1:
            raise ValueError("Download count must be a positive integer")
        minute_limit, daily_limit = await asyncio.gather(
            get_int(self.pool, "requests_per_minute", self.settings),
            get_int(self.pool, "daily_download_limit", self.settings),
        )
        bucket = int(time.time() // 60)
        day = datetime.now(timezone.utc).date()
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                WITH minute_counter AS (
                    INSERT INTO mediahub_rate_minute (user_id, bucket, count)
                    VALUES ($1, $2, 1)
                    ON CONFLICT (user_id, bucket)
                    DO UPDATE SET count = mediahub_rate_minute.count + 1
                    RETURNING count <= $3 AS allowed
                ),
                daily_counter AS (
                    INSERT INTO mediahub_rate_daily (user_id, day, count)
                    SELECT $1, $4::date, $6::integer
                    FROM minute_counter
                    WHERE allowed AND $5 >= $6
                    ON CONFLICT (user_id, day)
                    DO UPDATE SET count = mediahub_rate_daily.count + EXCLUDED.count
                    WHERE mediahub_rate_daily.count <= $5 - EXCLUDED.count
                    RETURNING true AS allowed
                )
                SELECT
                    minute_counter.allowed AS allowed_per_minute,
                    minute_counter.allowed
                        AND EXISTS (SELECT FROM daily_counter) AS allowed_per_day
                FROM minute_counter
                """,
                user_id,
                bucket,
                minute_limit,
                day,
                daily_limit,
                count,
            )
        if row is None:
            raise RuntimeError("Rate-limit statement returned no decision")
        return bool(row["allowed_per_minute"]), bool(row["allowed_per_day"])

    async def allow_request(self, user_id: int) -> bool:
        limit = await get_int(self.pool, "requests_per_minute", self.settings)
        bucket = int(time.time() // 60)
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(
                """
                INSERT INTO mediahub_rate_minute (user_id, bucket, count)
                VALUES ($1, $2, 1)
                ON CONFLICT (user_id, bucket)
                DO UPDATE SET count = mediahub_rate_minute.count + 1
                RETURNING count
                """,
                user_id,
                bucket,
            )
        return value <= limit

    async def cleanup_old_buckets(self) -> None:
        """Delete expired minute buckets and unused historical daily counters.

        Daily counters only enforce today's limit; retain two previous UTC
        days for delayed operations without accumulating one row per user per
        day forever. Minute cleanup used to
        run inline on every allow_request() call, adding an extra DB
        round-trip to every single incoming message for a cleanup that only
        needs to happen occasionally. Call this periodically (e.g. from a
        background loop) instead."""
        bucket = int(time.time() // 60)
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                WITH expired_minutes AS (
                    DELETE FROM mediahub_rate_minute WHERE bucket < $1
                ), expired_inputs AS (
                    DELETE FROM mediahub_source_messages AS source
                    WHERE source.created_at < now() - interval '2 days'
                      AND NOT EXISTS (
                          SELECT FROM mediahub_jobs AS job
                          WHERE job.chat_id = source.chat_id AND job.source_message_id = source.message_id
                      )
                )
                DELETE FROM mediahub_rate_daily WHERE day < $2
                """,
                bucket - 5,
                datetime.now(timezone.utc).date() - timedelta(days=2),
            )

    async def allow_daily_download(self, user_id: int) -> bool:
        limit = await get_int(self.pool, "daily_download_limit", self.settings)
        if limit <= 0:
            return False
        day = datetime.now(timezone.utc).date()
        async with self.pool.acquire() as conn:
            # PostgreSQL locks/rechecks the conflicting row atomically. A
            # rejected request does not increment, so no rollback UPDATE or
            # explicit transaction round trips are needed.
            value = await conn.fetchval(
                """
                INSERT INTO mediahub_rate_daily (user_id, day, count)
                VALUES ($1, $2, 1)
                ON CONFLICT (user_id, day)
                DO UPDATE SET count = mediahub_rate_daily.count + 1
                WHERE mediahub_rate_daily.count < $3
                RETURNING count
                """,
                user_id, day, limit,
            )
        return value is not None

    async def release_daily_download(self, user_id: int) -> None:
        """Roll back a legacy standalone daily-download increment.

        The combined ``allow_download`` path never needs compensation because
        its minute and daily changes are atomic.
        """
        day = datetime.now(timezone.utc).date()
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE mediahub_rate_daily SET count = count - 1 "
                "WHERE user_id = $1 AND day = $2",
                user_id,
                day,
            )

    async def acquire_job_slot(self, user_id: int, job_id: UUID) -> bool:
        """Reserve a legacy standalone slot.

        New downloads use ``DownloadQueue.enqueue_with_slot`` and need no
        duplicate slot row.  This method remains for compatibility with old
        callers and participates in the same admission lock as the queue.
        """
        limit = await get_int(self.pool, "max_active_jobs_per_user", self.settings)
        if limit <= 0:
            return False
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # A stable advisory lock also protects the initially-empty
                # case, which row locks alone cannot serialize.  The bounded
                # aggregate avoids transferring every matching row to Python.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock($1, $2)",
                    DOWNLOAD_ADMISSION_LOCK_NAMESPACE,
                    DOWNLOAD_ADMISSION_LOCK_KEY,
                )
                at_limit = await conn.fetchval(
                    """
                    SELECT count(*) >= $2
                    FROM (
                        SELECT job.job_id
                        FROM mediahub_jobs AS job
                        WHERE job.user_id = $1
                          AND job.status IN ('queued', 'processing', 'interrupted')
                        UNION ALL
                        SELECT active.job_id
                        FROM mediahub_active_jobs AS active
                        WHERE active.user_id = $1
                          AND NOT EXISTS (
                              SELECT FROM mediahub_jobs AS job
                              WHERE job.job_id = active.job_id
                          )
                        LIMIT $2
                    ) AS current_jobs
                    """,
                    user_id,
                    limit,
                )
                if at_limit:
                    return False
                await conn.execute(
                    "INSERT INTO mediahub_active_jobs (user_id, job_id) VALUES ($1, $2) "
                    "ON CONFLICT DO NOTHING",
                    user_id,
                    job_id,
                )
        return True

    async def release_job_slot(self, user_id: int, job_id: UUID) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM mediahub_active_jobs WHERE user_id = $1 AND job_id = $2",
                user_id,
                job_id,
            )
