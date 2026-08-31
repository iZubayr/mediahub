import asyncio
import logging

import asyncpg

from .config import Settings
from .db import DOWNLOAD_ADMISSION_LOCK_KEY, DOWNLOAD_ADMISSION_LOCK_NAMESPACE
from .errors import QueueFull
from .models import DownloadJob
from .runtime_settings import get_int


logger = logging.getLogger(__name__)


class DownloadQueue:
    """Postgres-backed replacement for the original Redis list queue.

    Uses `SELECT ... FOR UPDATE SKIP LOCKED` so multiple worker processes can
    poll the same table concurrently without claiming the same job twice.
    This is the standard job-queue pattern for Postgres and needs no extra
    service beyond the Supabase database AlwaysData already has network
    access to.
    """

    def __init__(self, pool: asyncpg.Pool, settings: Settings) -> None:
        self.pool = pool
        self.settings = settings

    async def size(self) -> int:
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT count(*) FROM mediahub_jobs WHERE status = 'queued'"
            )
        return int(value)

    async def enqueue(self, job: DownloadJob) -> None:
        """Legacy queue-only admission; production uses enqueue_with_slot."""
        limit = await get_int(self.pool, "max_queue_size", self.settings)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Legacy queue-only callers must not bypass the capacity gate
                # shared with atomic slot + queue admission.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock($1, $2)",
                    DOWNLOAD_ADMISSION_LOCK_NAMESPACE, DOWNLOAD_ADMISSION_LOCK_KEY,
                )
                # Postgres disallows FOR UPDATE combined with an aggregate
                # like count(*), so lock the matching rows and count them in
                # Python instead of in SQL.
                rows = await conn.fetch(
                    "SELECT 1 FROM mediahub_jobs WHERE status = 'queued' FOR UPDATE"
                )
                current_size = len(rows)
                if current_size >= limit:
                    raise QueueFull("Download queue is full")
                await conn.execute(
                    """
                    INSERT INTO mediahub_jobs
                        (job_id, user_id, chat_id, status_message_id, source_url, status)
                    VALUES ($1, $2, $3, $4, $5, 'queued')
                    """,
                    job.job_id,
                    job.user_id,
                    job.chat_id,
                    job.status_message_id,
                    job.source_url,
                )
        logger.info("job_enqueued job_id=%s queue_size=%s", job.job_id, current_size + 1)

    async def enqueue_with_slot(self, job: DownloadJob) -> bool:
        """Atomically reserve a user slot and persist its job before returning.

        False means the active-job limit; QueueFull means queue capacity. A
        database error rolls back both writes. Never retry an uncertain result
        or compensate by deleting a slot: the server may have committed both.
        """
        active_limit, queue_limit = await asyncio.gather(
            get_int(self.pool, "max_active_jobs_per_user", self.settings),
            get_int(self.pool, "max_queue_size", self.settings),
        )
        async with self.pool.acquire() as conn:
            # The function runs in one implicit transaction. Returning after
            # this call confirms commit without client-side BEGIN/COMMIT trips.
            row = await conn.fetchrow(
                "SELECT * FROM mediahub_enqueue_download($1, $2, $3, $4, $5, $6, $7)",
                job.job_id, job.user_id, job.chat_id, job.status_message_id,
                job.source_url, active_limit, queue_limit,
            )
        outcome = row["outcome"] if row is not None else None
        if outcome == "active_limit":
            return False
        if outcome == "queue_full":
            raise QueueFull("Download queue is full")
        if outcome != "accepted":
            raise RuntimeError("Unexpected database download-admission outcome")
        logger.info("job_enqueued job_id=%s queue_size=%s", job.job_id, row["queue_size"])
        return True

    async def claim(self) -> DownloadJob | None:
        async with self.pool.acquire() as conn:
            # One atomic statement replaces BEGIN, SELECT, UPDATE, COMMIT.
            # RETURNING candidate.* retains the pre-claim interrupted status
            # so an uncertain upload is reported instead of being replayed.
            row = await conn.fetchrow("""
                WITH candidate AS (
                    SELECT * FROM mediahub_jobs
                    WHERE status IN ('queued', 'interrupted')
                    ORDER BY created_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE mediahub_jobs AS claimed
                SET status = 'processing', claimed_at = now()
                FROM candidate WHERE claimed.job_id = candidate.job_id
                RETURNING candidate.*,
                    EXTRACT(EPOCH FROM (clock_timestamp() - candidate.created_at)) * 1000 AS queue_wait_ms
            """)
        if row is None:
            return None
        logger.info("job_claimed job_id=%s queue_wait_ms=%s", row["job_id"], row.get("queue_wait_ms"))
        return DownloadJob.from_row(row)

    async def acknowledge(self, job: DownloadJob) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM mediahub_jobs WHERE job_id = $1", job.job_id
            )

    async def touch(self, job: DownloadJob) -> None:
        """Long downloads/transcodes are alive, not abandoned jobs."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE mediahub_jobs SET claimed_at = now() "
                "WHERE job_id = $1 AND status = 'processing'", job.job_id,
            )

    async def interrupt(self, job: DownloadJob) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE mediahub_jobs SET status = 'interrupted', claimed_at = NULL "
                "WHERE job_id = $1 AND status = 'processing'", job.job_id,
            )

    async def recover_stuck(self) -> int:
        """Keep abandoned jobs durable until a worker reports interruption.

        Replaying an uncertain Telegram upload can duplicate files or repeatedly
        crash a small host on the same video. Report failure instead of retrying.
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE mediahub_jobs
                SET status = 'interrupted', claimed_at = NULL
                WHERE status = 'processing'
                  AND claimed_at < now() - $1 * interval '1 second'
                """,
                self.settings.stuck_job_timeout_seconds,
            )
            # Legacy in-memory jobs have no queue row or recoverable message
            # ID. Release their orphaned rate-limit slots, never valid jobs.
            await conn.execute(
                """
                DELETE FROM mediahub_active_jobs AS active
                WHERE active.created_at < now() - $1 * interval '1 second'
                  AND NOT EXISTS (SELECT 1 FROM mediahub_jobs AS job WHERE job.job_id = active.job_id)
                """,
                self.settings.stuck_job_timeout_seconds,
            )
        count = int(result.split()[-1]) if result else 0
        if count:
            logger.warning("interrupted_jobs_detected count=%s", count)
        return count
