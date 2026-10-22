"""Immediate local execution with durable storage only for handoff/recovery."""

import asyncio
from collections import deque
import logging
from contextlib import suppress
from uuid import UUID

from .models import DownloadJob
from .worker import process_job, update_status


logger = logging.getLogger(__name__)


class DownloadScheduler:
    def __init__(self, bot, pool, queue, limiter, downloader, settings, activity):
        self.bot, self.pool, self.queue = bot, pool, queue
        self.limiter, self.downloader, self.settings = limiter, downloader, settings
        self.activity = activity
        self.capacity = settings.worker_concurrency
        self._lock = asyncio.Lock()
        self._active: dict[UUID, asyncio.Task] = {}
        self._reserved: set[UUID] = set()
        self._pending: deque[DownloadJob] = deque()
        self._pending_ids: set[UUID] = set()
        self._backlog_admissions = 0
        self._scan_requested = True  # One startup drain, never idle polling.
        self._scan_generation = 0
        self._scanning = False
        self._wake = asyncio.Event()
        self._wake.set()
        self._closing = False

    @property
    def pending_count(self):
        return len(self._pending_ids)

    def request_recovery(self):
        self._scan_generation += 1
        self._scan_requested = True
        self._wake.set()

    async def submit(self, job: DownloadJob) -> bool:
        async with self._lock:
            if self._closing:
                raise RuntimeError("Download scheduler is shutting down")
            if job.job_id in self._active or job.job_id in self._reserved or job.job_id in self._pending_ids:
                return True
            immediate = (not self._pending_ids and not self._scan_requested and not self._backlog_admissions
                         and len(self._active) + len(self._reserved) + int(self._scanning) < self.capacity)
            self._reserved.add(job.job_id)
            if not immediate:
                self._backlog_admissions += 1
        accepted = False
        try:
            accepted = await self.queue.enqueue_with_slot(
                job, start_immediately=immediate, enforce_user_limit=False,
            )
            return accepted
        except BaseException:
            # A lost admission response may still have committed. Recover
            # queued rows; never blindly replay an uncertain active upload.
            self.request_recovery()
            raise
        finally:
            requeue = False
            async with self._lock:
                self._reserved.discard(job.job_id)
                if not immediate:
                    self._backlog_admissions -= 1
                if accepted and not self._closing:
                    if immediate:
                        self._start(job, claim=False)
                    elif job.job_id not in self._active:
                        self._pending.append(job)
                        self._pending_ids.add(job.job_id)
                        self._wake.set()
                elif accepted and immediate and self._closing:
                    requeue = True
                if self._pending_ids or self._scan_requested:
                    self._wake.set()
            if requeue:
                await self.queue.requeue_unstarted(job)

    def _start(self, job: DownloadJob, *, claim: bool):
        if job.job_id in self._active:
            return
        task = asyncio.create_task(self._execute(job, claim), name=f"media-{job.job_id}")
        self._active[job.job_id] = task

    async def _execute(self, job: DownloadJob, claim: bool):
        entered = False
        owned = not claim
        try:
            if claim:
                job = await self.queue.claim_job(job.job_id)
                if job is None:
                    return
                owned = True
            await self.activity.enter()
            entered = True
            await process_job(self.bot, self.pool, self.queue, self.limiter, self.downloader, self.settings, job)
        except asyncio.CancelledError:
            if job is not None:
                try:
                    await self.queue.interrupt(job)
                except Exception:
                    logger.exception("cancelled_job_interruption_record_failed")
            if not self._closing:
                logger.error("media_task_cancelled_unexpectedly")
                self.request_recovery()
            raise
        except Exception:
            logger.exception("media_task_failed_continuing")
            if job is not None and owned:
                with suppress(Exception):
                    await update_status(self.bot, job, "❌ So‘rov bajarilishi tasdiqlanmadi. Qayta yuborishdan avval chatdagi mediani tekshiring.")
                try:
                    await self.queue.acknowledge(job, status="failed")
                except Exception:
                    logger.exception("media_task_interruption_record_failed")
                    with suppress(Exception):
                        await self.queue.interrupt(job)
            self.request_recovery()
        finally:
            if entered:
                await self.activity.exit()
            # Use task identity: a failed claim can replace job with None.
            current = asyncio.current_task()
            async with self._lock:
                for job_id, task in list(self._active.items()):
                    if task is current:
                        self._active.pop(job_id)
                        break
                if self._pending or self._scan_requested:
                    self._wake.set()

    async def run(self):
        while not self._closing:
            await self._wake.wait()
            self._wake.clear()
            try:
                while not self._closing:
                    async with self._lock:
                        if len(self._active) + len(self._reserved) + int(self._scanning) >= self.capacity:
                            break
                        if self._pending and not self._scan_requested:
                            job = self._pending.popleft()
                            if job.job_id not in self._pending_ids:
                                continue
                            self._pending_ids.discard(job.job_id)
                            self._start(job, claim=True)
                            continue
                        scan = self._scan_requested
                        if not scan:
                            break
                        self._scanning = True
                        generation = self._scan_generation
                    # Only startup, a known backlog, or an uncertain handoff
                    # reaches this path. A healthy idle scheduler performs
                    # zero database reads, irrespective of its capacity.
                    try:
                        job = await self.queue.claim()
                    finally:
                        async with self._lock:
                            self._scanning = False
                    if self._closing:
                        if job is not None:
                            await self.queue.requeue_unstarted(job)
                        break
                    async with self._lock:
                        if job is None:
                            if generation == self._scan_generation:
                                self._scan_requested = False
                            else:
                                self._wake.set()
                            break
                        if job.job_id in self._active:
                            continue
                        self._pending_ids.discard(job.job_id)
                        self._start(job, claim=False)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("scheduler_recovery_failed_retrying")
                await asyncio.sleep(2)
                self._wake.set()

    async def close(self):
        self._closing = True
        self._wake.set()
        async with self._lock:
            tasks = list(self._active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
