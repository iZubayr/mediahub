import asyncio
import logging

import asyncpg

from .config import Settings
from .errors import QueueFull
from .models import DownloadJob
from .runtime_settings import get_int


logger = logging.getLogger(__name__)


class DownloadQueue:
    """Postgres-backed replacement for the original Redis list queue.

    Uses `SELECT ... FOR UPDATE SKIP LOCKED` so multiple worker processes can
    poll the same table concurrently without claiming the same job twice.
    This is the standard job-queue pattern for Postgres and needs no extra
    service beyond the configured PostgreSQL database.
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

    async def _admit(self, conn, job: DownloadJob, active_limit: int, queue_limit: int,
                     start_immediately: bool = False):
        arguments = [job.job_id, job.user_id, job.chat_id, job.status_message_id,
                     job.source_url, active_limit, queue_limit]
        if start_immediately or job.audio_only or job.source_message_id is not None:
            arguments.extend([job.audio_only, job.source_message_id, job.source_link_count])
        if start_immediately:
            arguments.append(True)
        placeholders = ", ".join(f"${index}" for index in range(1, len(arguments) + 1))
        # Both signatures commit admission and request metadata on the server.
        # Audio used to need BEGIN, admission, UPDATE and COMMIT round trips.
        return await conn.fetchrow(f"SELECT * FROM mediahub_enqueue_download({placeholders})", *arguments)

    async def enqueue(self, job: DownloadJob) -> None:
        """Legacy queue-only admission; production uses enqueue_with_slot."""
        limit = await get_int(self.pool, "max_queue_size", self.settings)
        async with self.pool.acquire() as conn:
            # Reuse the server-side admission gate with an effectively
            # unbounded per-user limit.  This replaces BEGIN + lock + full-row
            # fetch + INSERT + COMMIT with one database round trip.
            row = await self._admit(conn, job, 2_147_483_647, limit)
        outcome = row["outcome"] if row is not None else None
        if outcome == "queue_full":
            raise QueueFull("Download queue is full")
        if outcome != "accepted":
            raise RuntimeError("Unexpected database download-admission outcome")
        logger.info("job_enqueued job_id=%s queue_size=%s", job.job_id, row["queue_size"])

    async def enqueue_with_slot(self, job: DownloadJob, *, start_immediately: bool = False,
                                enforce_user_limit: bool = True) -> bool:
        """Atomically reserve a user slot and persist its job before returning.

        False means the active-job limit; QueueFull means queue capacity. The
        durable queue row is also the active slot. Never retry an uncertain
        result: the server may have committed it before the response was lost.
        Production schedulers disable the legacy per-user outstanding cap;
        global running capacity and waiting capacity are enforced separately.
        """
        if enforce_user_limit:
            active_limit, queue_limit = await asyncio.gather(
                get_int(self.pool, "max_active_jobs_per_user", self.settings),
                get_int(self.pool, "max_queue_size", self.settings),
            )
        else:
            # The scheduler owns global execution capacity. An overflow row
            # is waiting work, not a reason to reject this user's next link.
            active_limit = 2_147_483_647
            queue_limit = await get_int(self.pool, "max_queue_size", self.settings)
        async with self.pool.acquire() as conn:
            # The function runs in one implicit transaction. Returning after
            # this call confirms commit without client-side BEGIN/COMMIT trips.
            row = await self._admit(conn, job, active_limit, queue_limit, start_immediately)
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

    async def claim_job(self, job_id) -> DownloadJob | None:
        """Claim a known overflow request without scanning the whole queue."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                WITH candidate AS (
                    SELECT * FROM mediahub_jobs
                    WHERE job_id = $1 AND status IN ('queued', 'interrupted')
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE mediahub_jobs AS claimed SET status = 'processing', claimed_at = now()
                FROM candidate WHERE claimed.job_id = candidate.job_id RETURNING candidate.*
            """, job_id)
        return DownloadJob.from_row(row) if row is not None else None

    async def interrupt_running(self) -> int:
        """Only called after acquiring the exclusive process guard at startup."""
        async with self.pool.acquire() as conn:
            count = await conn.fetchval("""
                WITH interrupted AS (
                    UPDATE mediahub_jobs SET status = 'interrupted', claimed_at = NULL
                    WHERE status = 'processing' RETURNING 1
                ) SELECT count(*) FROM interrupted
            """)
        return int(count or 0)

    async def requeue_unstarted(self, job: DownloadJob) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE mediahub_jobs SET status = $2, claimed_at = NULL "
                "WHERE job_id = $1 AND status = 'processing'", job.job_id,
                "interrupted" if job.interrupted else "queued",
            )

    async def acknowledge(self, job: DownloadJob, *, status: str = "completed") -> int | None:
        async with self.pool.acquire() as conn:
            if job.source_message_id is not None:
                return await conn.fetchval(
                    "SELECT mediahub_finish_download($1, $2, $3)",
                    job.job_id, job.user_id, status == "completed",
                )
            await conn.execute(
                """
                WITH acknowledged AS (
                    DELETE FROM mediahub_jobs WHERE job_id = $1
                    RETURNING job_id
                )
                DELETE FROM mediahub_active_jobs
                WHERE user_id = $2 AND job_id = $1
                """,
                job.job_id,
                job.user_id,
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
            row = await conn.fetchrow(
                """
                WITH interrupted AS (
                    UPDATE mediahub_jobs
                    SET status = 'interrupted', claimed_at = NULL
                    WHERE status = 'processing'
                      AND claimed_at < now() - $1 * interval '1 second'
                    RETURNING 1
                ),
                released_legacy_slots AS (
                    DELETE FROM mediahub_active_jobs AS active
                    WHERE active.created_at < now() - $1 * interval '1 second'
                      AND NOT EXISTS (
                          SELECT FROM mediahub_jobs AS job
                          WHERE job.job_id = active.job_id
                      )
                    RETURNING 1
                )
                SELECT
                    (SELECT count(*) FROM interrupted) AS interrupted_count,
                    (SELECT count(*) FROM released_legacy_slots) AS released_slot_count
                """,
                self.settings.stuck_job_timeout_seconds,
            )
        count = int(row["interrupted_count"]) if row is not None else 0
        if count:
            logger.warning("interrupted_jobs_detected count=%s", count)
        return count
