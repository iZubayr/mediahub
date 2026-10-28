"""Atomic admission contracts and isolated, opt-in real PostgreSQL tests.

TEST_DATABASE_URL must explicitly name a local mediahub_test database. These
tests never read DATABASE_URL/.env, and only drop their own random test schema.
ACL tests also create random NOLOGIN roles in a rollback-only transaction;
the test connection needs CREATEROLE/SET ROLE permission (CI uses postgres).
"""

import asyncio
from dataclasses import dataclass, replace
import os
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit
from uuid import uuid4
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio

from app.config import Settings
from app.db import DOWNLOAD_ADMISSION_LOCK_KEY, DOWNLOAD_ADMISSION_LOCK_NAMESPACE, SCHEMA
from app.errors import QueueFull
from app.limits import RateLimiter
from app.models import DownloadJob
from app.queue import DownloadQueue


ADMISSION_SIGNATURE = "mediahub_enqueue_download(uuid,bigint,bigint,bigint,text,integer,integer)"


@pytest.mark.asyncio
@pytest.mark.parametrize("variant,scope,url,kind", [
    ("media", None, "https://instagram.com/reel/CacheRace/", "video"),
    ("audio:test", None, "https://instagram.com/reel/CacheRace/", "audio"),
    ("media", "public:123", "https://instagram.com/stories/person/123/", "photo"),
])
async def test_late_media_cache_rejection_preserves_a_parallel_replacement(admission_db, variant, scope, url, kind):
    from time import time
    from app.media_cache import CachedTelegramMedia, invalidate_cached_media, load_cached_media, store_cached_media

    pool = admission_db.pool
    options = dict(variant=variant, story_scope=scope)
    expiry = time() + 300 if scope else None
    old = CachedTelegramMedia("rejected-id", kind, expiry)
    new = CachedTelegramMedia("new-confirmed-id", kind, expiry)
    assert await store_cached_media(pool, url, old, 3600, **options)
    rejected = await load_cached_media(pool, url, 3600, **options)
    assert rejected is not None and rejected.file_id == old.file_id
    # A second upload is confirmed while the first request waits for Telegram.
    assert await store_cached_media(pool, url, new, 3600, **options)
    await invalidate_cached_media(pool, url, file_id=rejected.file_id, **options)
    replacement = await load_cached_media(pool, url, 3600, **options)
    assert replacement is not None and replacement.file_id == new.file_id
    # A rejection of the current ID must still remove it.
    await invalidate_cached_media(pool, url, file_id=new.file_id, **options)
    assert await load_cached_media(pool, url, 3600, **options) is None


def quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def make_job(user_id: int = 1) -> DownloadJob:
    return DownloadJob.create(
        user_id=user_id, chat_id=user_id, status_message_id=10,
        source_url="https://www.instagram.com/reel/EXAMPLE/",
    )


def mock_queue(monkeypatch, row=None, error=None):
    conn = MagicMock(fetchrow=AsyncMock(return_value=row, side_effect=error), execute=AsyncMock())
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    settings = Settings(_env_file=None, MAX_ACTIVE_JOBS_PER_USER=2, MAX_QUEUE_SIZE=25)

    async def get_limit(_pool, key, _settings):
        return getattr(settings, key)

    monkeypatch.setattr("app.queue.get_int", get_limit)
    return DownloadQueue(pool, settings), conn


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [("accepted", True), ("active_limit", False), ("queue_full", QueueFull)])
async def test_atomic_admission_binds_fields_and_uses_one_database_call(monkeypatch, outcome, expected):
    queue, conn = mock_queue(monkeypatch, {"outcome": outcome, "queue_size": 3})
    job = replace(make_job(), source_url="https://www.instagram.com/reel/EXAMPLE/?label='quoted'")
    if expected is QueueFull:
        with pytest.raises(QueueFull):
            await queue.enqueue_with_slot(job)
    else:
        assert await queue.enqueue_with_slot(job) is expected
    conn.fetchrow.assert_awaited_once()
    query, *arguments = conn.fetchrow.call_args.args
    assert job.source_url not in query
    assert arguments == [job.job_id, job.user_id, job.chat_id, job.status_message_id, job.source_url, 2, 25]
    conn.transaction.assert_not_called()
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_enqueue_reuses_one_call_atomic_admission(monkeypatch):
    queue, conn = mock_queue(monkeypatch, {"outcome": "accepted", "queue_size": 1})
    job = make_job()

    await queue.enqueue(job)

    conn.fetchrow.assert_awaited_once()
    query, *arguments = conn.fetchrow.await_args.args
    assert "mediahub_enqueue_download" in query
    assert arguments[:5] == [
        job.job_id,
        job.user_id,
        job.chat_id,
        job.status_message_id,
        job.source_url,
    ]
    assert arguments[-2:] == [2_147_483_647, 25]
    conn.transaction.assert_not_called()
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduled_admission_ignores_legacy_per_user_limit(monkeypatch):
    queue, conn = mock_queue(monkeypatch, {"outcome": "accepted", "queue_size": 0})
    keys = []

    async def read_limit(pool, key, settings):
        keys.append(key)
        assert key == "max_queue_size"
        return 25

    monkeypatch.setattr("app.queue.get_int", read_limit)
    assert await queue.enqueue_with_slot(make_job(), start_immediately=True, enforce_user_limit=False)
    assert conn.fetchrow.await_args.args[6:8] == (2_147_483_647, 25)
    assert keys == ["max_queue_size"]


@pytest.mark.asyncio
async def test_acknowledge_removes_job_and_legacy_slot_in_one_call(monkeypatch):
    queue, conn = mock_queue(monkeypatch)
    job = make_job()

    await queue.acknowledge(job)

    conn.execute.assert_awaited_once()
    query, job_id, user_id = conn.execute.await_args.args
    assert "DELETE FROM mediahub_jobs" in query
    assert "DELETE FROM mediahub_active_jobs" in query
    assert (job_id, user_id) == (job.job_id, job.user_id)
    conn.fetchrow.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [None, {"outcome": "unexpected", "queue_size": 1}, {"outcome": None}])
async def test_atomic_admission_rejects_unknown_database_outcome(monkeypatch, row):
    queue, conn = mock_queue(monkeypatch, row)
    with pytest.raises(RuntimeError, match="Unexpected database download-admission outcome"):
        await queue.enqueue_with_slot(make_job())
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_uncertain_admission_is_not_retried_or_compensated(monkeypatch):
    queue, conn = mock_queue(monkeypatch, error=asyncpg.ConnectionDoesNotExistError("Response lost"))
    with pytest.raises(asyncpg.ConnectionDoesNotExistError):
        await queue.enqueue_with_slot(make_job())
    conn.fetchrow.assert_awaited_once()
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_audio_mode_is_committed_with_admission_and_restored_on_claim(monkeypatch):
    queue, conn = mock_queue(monkeypatch, {"outcome": "accepted", "queue_size": 1})
    job = replace(make_job(), audio_only=True)
    assert await queue.enqueue_with_slot(job)
    conn.transaction.assert_not_called()
    conn.execute.assert_not_awaited()
    assert conn.fetchrow.await_args.args[-3:] == (True, None, 1)
    from datetime import datetime, timezone
    conn.fetchrow.return_value = {
        "job_id": job.job_id, "user_id": job.user_id, "chat_id": job.chat_id,
        "status_message_id": job.status_message_id, "source_url": job.source_url,
        "created_at": datetime.now(timezone.utc), "status": "queued", "audio_only": True,
    }
    claimed = await queue.claim()
    assert claimed.audio_only is True


@pytest.mark.asyncio
async def test_source_message_is_persisted_in_one_admission_call(monkeypatch):
    queue, conn = mock_queue(monkeypatch, {"outcome": "accepted", "queue_size": 1})
    job = replace(make_job(), source_message_id=45, source_link_count=2)
    assert await queue.enqueue_with_slot(job)
    assert conn.fetchrow.await_args.args[-3:] == (False, 45, 2)
    conn.transaction.assert_not_called()
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_audio_job_does_not_write_mode(monkeypatch):
    queue, conn = mock_queue(monkeypatch, {"outcome": "active_limit", "queue_size": 1})
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    assert not await queue.enqueue_with_slot(replace(make_job(), audio_only=True))
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_postgres_source_batch_is_deleted_only_after_both_parallel_completions(admission_db):
    queue = admission_db.queue()
    jobs = [replace(make_job(), source_message_id=123, source_link_count=2, audio_only=True) for _ in range(2)]
    for job in jobs:
        assert await queue.enqueue_with_slot(job)
    claimed = [await queue.claim(), await queue.claim()]
    assert all(job.source_message_id == 123 and job.audio_only for job in claimed)
    results = await asyncio.gather(*(queue.acknowledge(job) for job in claimed))
    assert results.count(123) == 1 and results.count(None) == 1
    await admission_db.assert_consistent(0)
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM mediahub_source_messages") == 0
    # An uncertain response can be checked again without double-completing.
    assert await queue.acknowledge(claimed[0]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "partial"])
async def test_postgres_any_unsuccessful_link_preserves_original_message(admission_db, status):
    queue = admission_db.queue()
    jobs = [replace(make_job(), source_message_id=123, source_link_count=2) for _ in range(2)]
    for job in jobs:
        assert await queue.enqueue_with_slot(job)
    assert await queue.acknowledge(jobs[0], status=status) is None
    assert await queue.acknowledge(jobs[1]) is None
    await admission_db.assert_consistent(0)


@pytest.mark.asyncio
async def test_postgres_rejected_link_keeps_input_and_metadata_commit_is_atomic(admission_db):
    queue = admission_db.queue(active_limit=1)
    jobs = [replace(make_job(), source_message_id=123, source_link_count=2) for _ in range(2)]
    assert await queue.enqueue_with_slot(jobs[0])
    assert not await queue.enqueue_with_slot(jobs[1])
    assert await queue.acknowledge(jobs[0]) is None
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT remaining FROM mediahub_source_messages") == 1


@pytest.mark.asyncio
async def test_postgres_metadata_failure_rolls_back_admission(admission_db):
    queue = admission_db.queue()
    job = replace(make_job(), source_message_id=123, source_link_count=0)
    with pytest.raises(asyncpg.InvalidParameterValueError):
        await queue.enqueue_with_slot(job)
    await admission_db.assert_consistent(0)


@pytest.mark.asyncio
async def test_postgres_ten_immediate_requests_do_not_enter_the_waiting_queue(admission_db):
    queue = admission_db.queue(queue_limit=0)
    jobs = [replace(make_job(user), source_message_id=123) for user in range(10)]
    assert all(await asyncio.gather(*(queue.enqueue_with_slot(job, start_immediately=True) for job in jobs)))
    async with admission_db.pool.acquire() as conn:
        rows = await conn.fetch("SELECT status, claimed_at, source_message_id FROM mediahub_jobs")
        assert len(rows) == 10
        assert all(row['status'] == 'processing' and row['claimed_at'] is not None and row['source_message_id'] == 123 for row in rows)
    assert await queue.claim() is None
    with pytest.raises(QueueFull):
        await queue.enqueue_with_slot(make_job(11))


@pytest.mark.asyncio
async def test_postgres_specific_claim_is_atomic_and_not_replayed(admission_db):
    queue = admission_db.queue()
    job = make_job()
    assert await queue.enqueue_with_slot(job)
    results = await asyncio.gather(*(queue.claim_job(job.job_id) for _ in range(4)))
    assert sum(result is not None for result in results) == 1
    assert await queue.claim_job(job.job_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_postgres_shutdown_during_claim_preserves_delivery_uncertainty(admission_db, interrupted):
    queue = admission_db.queue()
    job = make_job()
    assert await queue.enqueue_with_slot(job)
    if interrupted:
        async with admission_db.pool.acquire() as conn:
            await conn.execute("UPDATE mediahub_jobs SET status='interrupted' WHERE job_id=$1", job.job_id)
    claimed = await queue.claim()
    assert claimed.interrupted is interrupted
    # Shutdown occurred after claiming, before executing: the next process
    # must retain the warning-only path for an already interrupted upload.
    await queue.requeue_unstarted(claimed)
    resumed = await queue.claim()
    assert resumed.interrupted is interrupted
    assert resumed.job_id == job.job_id and resumed.source_url == job.source_url


@pytest.mark.asyncio
async def test_postgres_startup_interrupts_fresh_inbox_leases_and_unblocks_chat(admission_db):
    from aiogram.types import Update
    from app.webhook_inbox import WebhookInbox

    def update(identifier):
        return Update.model_validate({"update_id": identifier, "message": {
            "message_id": identifier, "date": 0, "text": "fixture",
            "chat": {"id": 22, "type": "private"},
            "from": {"id": 22, "is_bot": False, "first_name": "Fixture"},
        }})

    inbox = WebhookInbox(admission_db.pool, Settings(), 123)
    other = WebhookInbox(admission_db.pool, Settings(), 456)
    for target in (inbox, other):
        await target.enqueue(update(1))
        await target.enqueue(update(2))
        assert (await target.claim())["update_id"] == 1
        assert await target.claim() is None
    assert await inbox.interrupt_running() == 1
    row = await inbox.claim()
    assert row["status"] == "interrupted" and row["payload"] is None
    await inbox.finish(1, "failed")
    assert (await inbox.claim())["update_id"] == 2
    assert await other.claim() is None
    async with admission_db.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status,payload FROM mediahub_webhook_updates WHERE bot_id=456 AND update_id=1")
    assert row["status"] == "processing" and row["payload"] is not None


@pytest.mark.asyncio
async def test_postgres_one_user_can_admit_ten_immediate_plus_five_waiting(admission_db, monkeypatch):
    from app import scheduler as module
    from app.worker_state import WorkerActivityTracker
    queue = admission_db.queue(active_limit=2, queue_limit=5)
    jobs = [replace(make_job(777), source_message_id=123, source_link_count=15) for _ in range(15)]
    manager = module.DownloadScheduler(MagicMock(), admission_db.pool, queue, MagicMock(), MagicMock(),
        Settings(_env_file=None, WORKER_CONCURRENCY=10), WorkerActivityTracker(10))
    releases = {job.job_id: asyncio.Event() for job in jobs}
    started = set()
    maximum = 0

    async def process(*args):
        nonlocal maximum
        job = args[-1]
        started.add(job.job_id)
        maximum = max(maximum, manager.activity.active_count)
        await releases[job.job_id].wait()
        await queue.acknowledge(job)

    async def until(predicate):
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.001)

    monkeypatch.setattr(module, "process_job", process)
    runner = asyncio.create_task(manager.run())
    try:
        await until(lambda: not manager._scan_requested)
        assert all(await asyncio.gather(*(manager.submit(job) for job in jobs)))
        await until(lambda: len(started) == 10)
        async with admission_db.pool.acquire() as conn:
            rows = await conn.fetch("SELECT status, count(*) AS n FROM mediahub_jobs GROUP BY status")
            assert {row['status']: row['n'] for row in rows} == {'processing': 10, 'queued': 5}
        with pytest.raises(QueueFull):
            await manager.submit(make_job(777))
        for release in releases.values():
            release.set()
        await until(lambda: len(started) == 15 and not manager._active)
        assert maximum == 10
        await admission_db.assert_consistent(0)
    finally:
        await manager.close()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_postgres_webhook_recovery_wakes_workers_and_keeps_other_bots_intact(admission_db):
    from aiogram.types import Update
    from app.webhook_inbox import WebhookInbox

    inbox = WebhookInbox(admission_db.pool, Settings(), 123)
    other = WebhookInbox(admission_db.pool, Settings(), 456)
    for target in (inbox, other):
        assert await target.enqueue(Update(update_id=1))
        assert (await target.claim())["status"] == "queued"
    async with admission_db.pool.acquire() as conn:
        await conn.execute(
            "UPDATE mediahub_webhook_updates SET claimed_at=now()-interval '5 minutes'"
        )
    generation = inbox.activity.work_generation
    assert not await inbox.enqueue(Update(update_id=1))  # Processing duplicates stay idle.
    assert inbox.activity.work_generation == generation
    await inbox.recover()
    assert inbox.activity.work_generation == generation + 1
    assert not await inbox.enqueue(Update(update_id=1))  # Interrupted duplicates wake workers.
    assert inbox.activity.work_generation == generation + 2
    interrupted = await inbox.claim()
    assert interrupted["status"] == "interrupted" and interrupted["payload"] is None
    await inbox.finish(1, "failed")
    await inbox.recover()
    assert not await inbox.enqueue(Update(update_id=1))  # Completed duplicates stay idle.
    assert inbox.activity.work_generation == generation + 3  # finish also wakes waiters.
    async with admission_db.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status,payload FROM mediahub_webhook_updates WHERE bot_id=456 AND update_id=1"
        )
    assert row["status"] == "processing" and row["payload"] is not None


@pytest.mark.asyncio
async def test_postgres_audio_result_cache_migration_roundtrip_expiry_and_upsert(admission_db):
    from app.audio_cache import AudioResultCache
    pool = admission_db.pool
    cache = AudioResultCache(pool, "full:fixture:v1")
    scope = (123, "recording", "edition", 180)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA)
        await conn.execute(SCHEMA)
    await cache.store(scope, {"file_id": "confirmed"}, 60)
    payload, ttl = await AudioResultCache(pool, "full:fixture:v1").load(scope, 60)
    assert payload == {"file_id": "confirmed"} and 0 < ttl <= 60
    assert await cache.load((456, "recording", "edition", 180), 60) is None
    async with pool.acquire() as conn:
        await conn.execute("UPDATE mediahub_audio_result_cache SET expires_at=now()-interval '1 second'")
    assert await cache.load(scope, 60) is None
    await cache.store(scope, {"file_id": "replacement"}, 60)
    assert (await cache.load(scope, 60))[0] == {"file_id": "replacement"}
    await cache.invalidate(scope, file_id="stale-id")
    assert (await cache.load(scope, 60))[0] == {"file_id": "replacement"}
    await cache.invalidate(scope, file_id="replacement")
    assert await cache.load(scope, 60) is None


@pytest.mark.asyncio
async def test_postgres_audio_cache_migration_preserves_old_video_and_accepts_audio(admission_db):
    from app.media_cache import CachedTelegramMedia, load_cached_media, store_cached_media
    url = "https://instagram.com/p/fixture/"
    video = CachedTelegramMedia("old-video-id", "video")
    audio = CachedTelegramMedia("new-audio-id", "audio")
    assert await store_cached_media(admission_db.pool, url, video, 86400)
    async with admission_db.pool.acquire() as conn:
        await conn.execute("ALTER TABLE mediahub_telegram_file_cache DROP CONSTRAINT mediahub_telegram_file_cache_media_type_check")
        await conn.execute("ALTER TABLE mediahub_telegram_file_cache ADD CONSTRAINT mediahub_telegram_file_cache_media_type_check CHECK (media_type IN ('video','photo','document'))")
        await conn.execute(SCHEMA)
    assert await store_cached_media(admission_db.pool, url, audio, 86400, variant="audio:avatar")
    assert await load_cached_media(admission_db.pool, url, 86400, variant="audio:avatar") == audio
    assert await load_cached_media(admission_db.pool, url, 86400) == video


@pytest.mark.asyncio
async def test_postgres_story_cache_migration_expiry_and_visibility(admission_db):
    from time import time
    from app.media_cache import CachedTelegramMedia, load_cached_media, store_cached_media, source_cache_key
    pool = admission_db.pool
    post = "https://instagram.com/p/kept/"
    story = "https://instagram.com/stories/person/123/"
    saved = CachedTelegramMedia("post-id", "photo")
    assert await store_cached_media(pool, post, saved, 86400)
    async with pool.acquire() as conn:
        # Simulate the previous schema; migration must preserve stored posts.
        await conn.execute("ALTER TABLE mediahub_telegram_file_cache DROP COLUMN expires_at CASCADE")
        await conn.execute(SCHEMA)
        await conn.execute(SCHEMA)
        await conn.execute("UPDATE mediahub_telegram_file_cache SET updated_at=now()-interval '1 hour'")
    live = CachedTelegramMedia("story-id", "photo", time() + 30)
    assert await store_cached_media(pool, story, live, 86400, story_scope="public:bot1")
    loaded = await load_cached_media(pool, story, 30, story_scope="public:bot1")
    assert loaded.file_id == "story-id" and abs(loaded.expires_at - live.expires_at) < .001
    assert await load_cached_media(pool, story, 30, story_scope="session:bot1") is None
    assert await load_cached_media(pool, post, 86400) == saved
    async with pool.acquire() as conn:
        await conn.execute("UPDATE mediahub_telegram_file_cache SET expires_at=now()-interval '1 second' WHERE source_key=$1",
            source_cache_key(story, story_scope="public:bot1"))
    assert await load_cached_media(pool, story, 30, story_scope="public:bot1") is None
    # Refreshing an expired row must survive its sibling pruning CTE.
    assert await store_cached_media(pool, story, live, 86400, story_scope="public:bot1")
    assert (await load_cached_media(pool, story, 30, story_scope="public:bot1")).file_id == "story-id"


@pytest.mark.asyncio
async def test_postgres_full_help_edit_replaces_hidden_legacy_append_and_reset_restores_default(admission_db):
    from app.texts import get_text, get_customized_keys, set_text, reset_text, PUBLIC_STORY_HELP_DEFAULT
    pool = admission_db.pool
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO mediahub_texts (text_key, text_value) VALUES ('help','Old help'), ('public_story_help','Old story sentence')")
    assert await get_text(pool, 'help', include_public_story_help=True) == 'Old help\n\nOld story sentence'
    replacement = 'New help\n\nMy edited story sentence'
    await set_text(pool, 'help', replacement, 123)
    assert await get_text(pool, 'help', include_public_story_help=True) == replacement
    assert '_help_template_v2' not in await get_customized_keys(pool)
    await set_text(pool, 'help', 'Help with no story sentence', 123)
    assert await get_text(pool, 'help', include_public_story_help=True) == 'Help with no story sentence'
    await reset_text(pool, 'help')
    restored = await get_text(pool, 'help', include_public_story_help=True)
    assert restored.endswith(PUBLIC_STORY_HELP_DEFAULT) and 'Old story sentence' not in restored
    assert 'help' not in await get_customized_keys(pool)


def validated_test_dsn() -> str | None:
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        return None
    try:
        parsed = urlsplit(dsn)
        valid = (
            parsed.scheme in {"postgres", "postgresql"}
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.path == "/mediahub_test"
            and not parsed.query and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        pytest.fail("TEST_DATABASE_URL must explicitly target a loopback mediahub_test database without URL options; value withheld.")
    return dsn


@pytest.mark.parametrize("dsn", [
    "postgresql://user:private-password@db.example.com/mediahub_test",
    "postgresql://user:private-password@127.0.0.1/production",
    "postgresql://user:private-password@127.0.0.1/mediahub_test?host=db.example.com",
    "not-a-database-url",
])
def test_integration_database_guard_rejects_non_test_targets(monkeypatch, dsn):
    monkeypatch.setenv("TEST_DATABASE_URL", dsn)
    with pytest.raises(pytest.fail.Exception) as error:
        validated_test_dsn()
    assert "private-password" not in str(error.value)


@dataclass
class AdmissionDatabase:
    pool: asyncpg.Pool
    control: asyncpg.Connection

    def queue(self, *, active_limit: int = 2, queue_limit: int = 25) -> DownloadQueue:
        return DownloadQueue(self.pool, Settings(
            _env_file=None, DATABASE_URL="", TELEGRAM_BOT_TOKEN="",
            MAX_ACTIVE_JOBS_PER_USER=active_limit, MAX_QUEUE_SIZE=queue_limit,
        ))

    async def rows(self):
        async with self.pool.acquire() as conn:
            jobs = await conn.fetch("SELECT job_id, user_id, status FROM mediahub_jobs ORDER BY job_id")
            slots = await conn.fetch("SELECT job_id, user_id FROM mediahub_active_jobs ORDER BY job_id")
        return [dict(row) for row in jobs], [dict(row) for row in slots]

    async def assert_consistent(self, expected: int):
        jobs, slots = await self.rows()
        assert len(jobs) == expected
        # New admissions use the durable job row as the slot.  During a
        # rolling upgrade, old duplicate slot rows may still exist, but every
        # such row must correspond to the same persisted job.
        job_pairs = {(row["job_id"], row["user_id"]) for row in jobs}
        assert {(row["job_id"], row["user_id"]) for row in slots} <= job_pairs


@pytest_asyncio.fixture
async def admission_db():
    dsn = validated_test_dsn()
    if dsn is None:
        pytest.skip("Set TEST_DATABASE_URL to an isolated local mediahub_test PostgreSQL database")
    control = await asyncpg.connect(dsn, command_timeout=10, statement_cache_size=0)
    pool = None
    schema = "mediahub_admission_test_" + uuid4().hex
    created = False
    try:
        if await control.fetchval("SELECT current_database()") != "mediahub_test":
            pytest.fail("Connected database is not mediahub_test; refusing schema changes.")
        await control.execute(f'CREATE SCHEMA "{schema}"')
        created = True
        pool = await asyncpg.create_pool(
            dsn, min_size=1, max_size=16, command_timeout=10, statement_cache_size=0,
            server_settings={"search_path": f'"{schema}", pg_catalog', "application_name": "mediahub-atomic-tests"},
        )
        async with pool.acquire() as conn:
            await conn.execute(SCHEMA)
        yield AdmissionDatabase(pool, control)
    finally:
        if pool is not None:
            try:
                await asyncio.wait_for(pool.close(), timeout=10)
            except TimeoutError:
                pool.terminate()
        try:
            if created:
                # schema is generated above, not read from any input/setting.
                assert schema.startswith("mediahub_admission_test_") and len(schema) == 56
                await control.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await control.close()


@dataclass
class AdmissionAclDatabase:
    conn: asyncpg.Connection
    schema: str
    api_role: str
    delegated_role: str

    @property
    def function_sql(self) -> str:
        return f"{quoted_identifier(self.schema)}.{ADMISSION_SIGNATURE}"


@pytest_asyncio.fixture
async def admission_acl_db(admission_db):
    # Keep all role/default-ACL changes on this one connection and roll back
    # unconditionally. No DROP OWNED/DROP ROLE can touch pre-existing objects.
    async with admission_db.pool.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            schema = await conn.fetchval("SELECT current_schema()")
            role_prefix = "mediahub_acl_test_" + uuid4().hex
            # A quote in an actual role name verifies identifier escaping.
            api_role = role_prefix + '_api"role'
            delegated_role = role_prefix + "_delegate"
            for role in (api_role, delegated_role):
                await conn.execute(
                    f"CREATE ROLE {quoted_identifier(role)} NOLOGIN NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
                )
            yield AdmissionAclDatabase(conn, schema, api_role, delegated_role)
        finally:
            await transaction.rollback()


async def assert_admission_owner_only(conn):
    function = await conn.fetchrow("""
        SELECT oid, proowner, prosecdef FROM pg_catalog.pg_proc
        WHERE oid = pg_catalog.to_regprocedure($1)
    """, ADMISSION_SIGNATURE)
    assert function is not None
    assert function["prosecdef"] is False
    acl = await conn.fetch("""
        SELECT acl.grantee, acl.privilege_type
        FROM pg_catalog.pg_proc AS p
        CROSS JOIN LATERAL pg_catalog.aclexplode(
            COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
        ) AS acl
        WHERE p.oid = $1
    """, function["oid"])
    assert {(row["grantee"], row["privilege_type"]) for row in acl} == {
        (function["proowner"], "EXECUTE")
    }
    assert await conn.fetchval(
        "SELECT pg_catalog.has_function_privilege($1::oid, $2::oid, 'EXECUTE')",
        function["proowner"], function["oid"],
    ) is True
    assert await conn.fetchval(
        "SELECT pg_catalog.has_function_privilege('public', $1::oid, 'EXECUTE')",
        function["oid"],
    ) is False


@pytest.mark.asyncio
async def test_postgres_combined_rate_limits_are_atomic_under_concurrency(admission_db, rate_clock):
    limiter = RateLimiter(
        admission_db.pool,
        Settings(_env_file=None, REQUESTS_PER_MINUTE=3, DAILY_DOWNLOAD_LIMIT=2),
    )

    decisions = await asyncio.gather(*(limiter.allow_download(123) for _ in range(10)))

    assert decisions.count((True, True)) == 2
    assert decisions.count((True, False)) == 1
    assert decisions.count((False, False)) == 7
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count FROM mediahub_rate_minute WHERE user_id = 123"
        ) == 10
        assert await conn.fetchval(
            "SELECT count FROM mediahub_rate_daily WHERE user_id = 123"
        ) == 2


@pytest.mark.asyncio
async def test_postgres_minute_rejection_never_consumes_daily_credit(admission_db, rate_clock):
    limiter = RateLimiter(
        admission_db.pool,
        Settings(_env_file=None, REQUESTS_PER_MINUTE=0, DAILY_DOWNLOAD_LIMIT=100),
    )

    assert await limiter.allow_download(123) == (False, False)

    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count FROM mediahub_rate_minute WHERE user_id = 123"
        ) == 1
        assert await conn.fetchval(
            "SELECT count(*) FROM mediahub_rate_daily WHERE user_id = 123"
        ) == 0


@pytest.mark.asyncio
async def test_postgres_fifteen_links_count_as_one_message_and_fifteen_daily_downloads(admission_db, rate_clock):
    limiter = RateLimiter(admission_db.pool, Settings(_env_file=None, REQUESTS_PER_MINUTE=1, DAILY_DOWNLOAD_LIMIT=100))
    assert await limiter.allow_download(777, count=15) == (True, True)
    assert await limiter.allow_download(777, count=15) == (False, False)
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count FROM mediahub_rate_minute WHERE user_id=777") == 2
        assert await conn.fetchval("SELECT count FROM mediahub_rate_daily WHERE user_id=777") == 15


@pytest.mark.asyncio
async def test_postgres_parallel_batches_never_overdraw_daily_credit(admission_db, rate_clock):
    limiter = RateLimiter(admission_db.pool, Settings(_env_file=None, REQUESTS_PER_MINUTE=100, DAILY_DOWNLOAD_LIMIT=30))
    decisions = await asyncio.gather(*(limiter.allow_download(777, count=12) for _ in range(10)))
    assert decisions.count((True, True)) == 2
    assert decisions.count((True, False)) == 8
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count FROM mediahub_rate_daily WHERE user_id=777") == 24


@pytest.fixture
def rate_clock(monkeypatch):
    # These concurrency checks require one minute/day. Wall-clock rollover
    # during connection acquisition previously produced intermittent failures.
    from datetime import datetime, timezone
    clock = SimpleNamespace(timestamp=datetime(2026, 10, 27, 12, tzinfo=timezone.utc).timestamp())
    monkeypatch.setattr("app.limits.time", SimpleNamespace(time=lambda: clock.timestamp))
    monkeypatch.setattr("app.limits.datetime", SimpleNamespace(
        now=lambda zone: datetime.fromtimestamp(clock.timestamp, zone)))
    return clock


@pytest.mark.asyncio
async def test_postgres_minute_rollover_resets_only_minute_credit(admission_db, rate_clock):
    limiter = RateLimiter(admission_db.pool, Settings(
        _env_file=None, REQUESTS_PER_MINUTE=1, DAILY_DOWNLOAD_LIMIT=2))
    assert await limiter.allow_download(123) == (True, True)
    assert await limiter.allow_download(123) == (False, False)
    rate_clock.timestamp += 60
    assert await limiter.allow_download(123) == (True, True)
    rate_clock.timestamp += 60
    assert await limiter.allow_download(123) == (True, False)
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM mediahub_rate_minute WHERE user_id=123") == 3
        assert await conn.fetchval("SELECT count FROM mediahub_rate_daily WHERE user_id=123") == 2


@pytest.mark.asyncio
async def test_postgres_legacy_slot_acquisition_is_atomic_when_empty(admission_db):
    limiter = RateLimiter(
        admission_db.pool,
        Settings(_env_file=None, MAX_ACTIVE_JOBS_PER_USER=2),
    )

    results = await asyncio.gather(
        *(limiter.acquire_job_slot(123, uuid4()) for _ in range(12))
    )

    assert results.count(True) == 2
    assert results.count(False) == 10
    async with admission_db.pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM mediahub_active_jobs WHERE user_id = 123"
        ) == 2


@pytest.mark.asyncio
async def test_postgres_admission_is_invoker_and_owner_only_by_default(admission_db):
    async with admission_db.pool.acquire() as conn:
        await assert_admission_owner_only(conn)
    assert await admission_db.queue().enqueue_with_slot(make_job())
    await admission_db.assert_consistent(1)


@pytest.mark.asyncio
async def test_postgres_admission_denies_api_role_even_with_table_access(admission_acl_db):
    db = admission_acl_db
    await db.conn.execute(
        f"GRANT USAGE ON SCHEMA {quoted_identifier(db.schema)} TO {quoted_identifier(db.api_role)}"
    )
    await db.conn.execute(
        "GRANT SELECT, INSERT ON mediahub_jobs, mediahub_active_jobs "
        f"TO {quoted_identifier(db.api_role)}"
    )
    job = make_job()
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="function mediahub_enqueue_download"):
        # The savepoint restores the role after the expected permission error.
        async with db.conn.transaction():
            await db.conn.execute(f"SET LOCAL ROLE {quoted_identifier(db.api_role)}")
            assert await db.conn.fetchval("SELECT current_user") == db.api_role
            assert await db.conn.fetchval("SELECT count(*) FROM mediahub_jobs") == 0
            # Table access really is available; the failing function call below
            # is blocked by EXECUTE, not by an unrelated table permission.
            await db.conn.execute(
                "INSERT INTO mediahub_active_jobs (user_id, job_id) VALUES ($1, $2)",
                job.user_id, job.job_id,
            )
            await db.conn.fetchrow(
                "SELECT * FROM mediahub_enqueue_download($1, $2, $3, $4, $5, $6, $7)",
                job.job_id, job.user_id, job.chat_id, job.status_message_id, job.source_url, 100, 100,
            )
    assert await db.conn.fetchval("SELECT count(*) FROM mediahub_active_jobs") == 0
    assert await db.conn.fetchval("SELECT count(*) FROM mediahub_jobs") == 0


@pytest.mark.asyncio
async def test_postgres_schema_strips_default_api_grants_without_collateral_changes(admission_acl_db):
    db = admission_acl_db
    schema_sql = quoted_identifier(db.schema)
    api_role_sql = quoted_identifier(db.api_role)
    await db.conn.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema_sql} GRANT EXECUTE ON FUNCTIONS TO {api_role_sql}"
    )
    # A fresh function must be secured even when the database grants API roles
    # EXECUTE by default. CREATE OR REPLACE alone preserves an existing ACL.
    await db.conn.execute(f"DROP FUNCTION {db.function_sql}")
    await db.conn.execute("""
        CREATE FUNCTION mediahub_enqueue_download(integer) RETURNS integer
        LANGUAGE sql AS 'SELECT $1'
    """)
    other_schema = "mediahub_acl_scope_" + uuid4().hex
    other_signature = f"{quoted_identifier(other_schema)}.{ADMISSION_SIGNATURE}"
    await db.conn.execute(f"CREATE SCHEMA {quoted_identifier(other_schema)}")
    await db.conn.execute(
        f"CREATE FUNCTION {other_signature} RETURNS integer LANGUAGE sql AS 'SELECT 1'"
    )
    await db.conn.execute(f"GRANT EXECUTE ON FUNCTION {other_signature} TO {api_role_sql}")
    await db.conn.execute(f"GRANT SELECT ON mediahub_jobs TO {api_role_sql}")
    overload_signature = "mediahub_enqueue_download(integer)"
    overload_acl = await db.conn.fetchval(
        "SELECT proacl::text FROM pg_catalog.pg_proc WHERE oid = pg_catalog.to_regprocedure($1)",
        overload_signature,
    )
    other_function_acl = await db.conn.fetchval(
        "SELECT proacl::text FROM pg_catalog.pg_proc WHERE oid = pg_catalog.to_regprocedure($1)",
        other_signature,
    )
    table_acl = await db.conn.fetchval(
        "SELECT relacl::text FROM pg_catalog.pg_class WHERE oid = 'mediahub_jobs'::regclass"
    )
    default_acl = await db.conn.fetch(
        "SELECT defaclrole, defaclobjtype, defaclacl::text FROM pg_catalog.pg_default_acl "
        "WHERE defaclnamespace = $1::regnamespace ORDER BY defaclrole, defaclobjtype", db.schema,
    )

    await db.conn.execute(SCHEMA)

    await assert_admission_owner_only(db.conn)
    assert await db.conn.fetchval(
        "SELECT pg_catalog.has_function_privilege($1::name, $2::text, 'EXECUTE')",
        db.api_role, ADMISSION_SIGNATURE,
    ) is False
    assert await db.conn.fetchval(
        "SELECT pg_catalog.has_function_privilege($1::name, $2::text, 'EXECUTE')",
        db.api_role, overload_signature,
    ) is True
    assert await db.conn.fetchval(
        "SELECT proacl::text FROM pg_catalog.pg_proc WHERE oid = pg_catalog.to_regprocedure($1)",
        overload_signature,
    ) == overload_acl
    assert await db.conn.fetchval(
        "SELECT proacl::text FROM pg_catalog.pg_proc WHERE oid = pg_catalog.to_regprocedure($1)",
        other_signature,
    ) == other_function_acl
    assert await db.conn.fetchval(
        "SELECT relacl::text FROM pg_catalog.pg_class WHERE oid = 'mediahub_jobs'::regclass"
    ) == table_acl
    assert await db.conn.fetch(
        "SELECT defaclrole, defaclobjtype, defaclacl::text FROM pg_catalog.pg_default_acl "
        "WHERE defaclnamespace = $1::regnamespace ORDER BY defaclrole, defaclobjtype", db.schema,
    ) == default_acl


@pytest.mark.asyncio
async def test_postgres_schema_strips_explicit_and_delegated_execute_grants(admission_acl_db):
    db = admission_acl_db
    api_role_sql = quoted_identifier(db.api_role)
    delegated_role_sql = quoted_identifier(db.delegated_role)
    await db.conn.execute(
        f"GRANT USAGE ON SCHEMA {quoted_identifier(db.schema)} TO {api_role_sql}, {delegated_role_sql}"
    )
    await db.conn.execute(f"GRANT EXECUTE ON FUNCTION {db.function_sql} TO {api_role_sql} WITH GRANT OPTION")
    async with db.conn.transaction():
        await db.conn.execute(f"SET LOCAL ROLE {api_role_sql}")
        await db.conn.execute(f"GRANT EXECUTE ON FUNCTION {db.function_sql} TO {delegated_role_sql}")
        await db.conn.execute("RESET ROLE")
    for role in (db.api_role, db.delegated_role):
        assert await db.conn.fetchval(
            "SELECT pg_catalog.has_function_privilege($1::name, $2::text, 'EXECUTE')",
            role, ADMISSION_SIGNATURE,
        ) is True

    await db.conn.execute(SCHEMA)

    await assert_admission_owner_only(db.conn)
    for role in (db.api_role, db.delegated_role):
        assert await db.conn.fetchval(
            "SELECT pg_catalog.has_function_privilege($1::name, $2::text, 'EXECUTE')",
            role, ADMISSION_SIGNATURE,
        ) is False


@pytest.mark.asyncio
async def test_postgres_admits_exact_queue_capacity_across_different_users(admission_db):
    queue = admission_db.queue(queue_limit=3)
    results = await asyncio.gather(
        *(queue.enqueue_with_slot(make_job(user_id)) for user_id in range(1, 13)),
        return_exceptions=True,
    )
    assert sum(result is True for result in results) == 3
    assert sum(isinstance(result, QueueFull) for result in results) == 9
    await admission_db.assert_consistent(3)
    _, legacy_slots = await admission_db.rows()
    assert legacy_slots == []


@pytest.mark.asyncio
async def test_postgres_admits_exact_active_limit_from_empty_tables(admission_db):
    queue = admission_db.queue(active_limit=2, queue_limit=25)
    results = await asyncio.gather(*(queue.enqueue_with_slot(make_job()) for _ in range(12)))
    assert results.count(True) == 2
    assert results.count(False) == 10
    await admission_db.assert_consistent(2)


@pytest.mark.asyncio
async def test_postgres_admission_honors_unmatched_legacy_reservations(admission_db):
    legacy_job_id = uuid4()
    async with admission_db.pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mediahub_active_jobs (user_id, job_id) VALUES ($1, $2)",
            1,
            legacy_job_id,
        )

    assert await admission_db.queue(active_limit=1).enqueue_with_slot(make_job(1)) is False

    jobs, slots = await admission_db.rows()
    assert jobs == []
    assert [(row["user_id"], row["job_id"]) for row in slots] == [(1, legacy_job_id)]


@pytest.mark.asyncio
@pytest.mark.parametrize("active_limit,queue_limit,expected", [(0, 25, False), (2, 0, QueueFull), (0, 0, False)])
async def test_postgres_zero_limits_do_not_write(admission_db, active_limit, queue_limit, expected):
    queue = admission_db.queue(active_limit=active_limit, queue_limit=queue_limit)
    if expected is QueueFull:
        with pytest.raises(QueueFull):
            await queue.enqueue_with_slot(make_job())
    else:
        assert await queue.enqueue_with_slot(make_job()) is expected
    await admission_db.assert_consistent(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("same_user", [True, False])
async def test_postgres_full_limits_leave_existing_rows_unchanged(admission_db, same_user):
    queue = admission_db.queue(active_limit=1, queue_limit=1)
    assert await queue.enqueue_with_slot(make_job(1))
    before = await admission_db.rows()
    if same_user:
        # Preserve the existing active-limit-before-queue-full precedence.
        assert await queue.enqueue_with_slot(make_job(1)) is False
    else:
        with pytest.raises(QueueFull):
            await queue.enqueue_with_slot(make_job(2))
    assert await admission_db.rows() == before


@pytest.mark.asyncio
async def test_postgres_queue_capacity_excludes_already_processing_jobs(admission_db):
    queue = admission_db.queue(active_limit=1, queue_limit=1)
    assert await queue.enqueue_with_slot(make_job(1))
    assert await queue.claim() is not None
    assert await queue.enqueue_with_slot(make_job(2))
    assert await queue.enqueue_with_slot(make_job(1)) is False
    await admission_db.assert_consistent(2)


@pytest.mark.asyncio
async def test_postgres_failed_job_insert_rolls_back_its_slot(admission_db):
    async with admission_db.pool.acquire() as conn:
        await conn.execute("ALTER TABLE mediahub_jobs ADD CONSTRAINT test_reject_job CHECK (status_message_id <> 10)")
    queue = admission_db.queue()
    job = make_job()
    with pytest.raises(asyncpg.CheckViolationError):
        await queue.enqueue_with_slot(job)
    await admission_db.assert_consistent(0)
    async with admission_db.pool.acquire() as conn:
        await conn.execute("ALTER TABLE mediahub_jobs DROP CONSTRAINT test_reject_job")
    assert await queue.enqueue_with_slot(job)
    await admission_db.assert_consistent(1)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_user", [1, 2])
async def test_postgres_duplicate_job_preserves_the_original_pair(admission_db, second_user):
    queue = admission_db.queue()
    original = make_job(1)
    assert await queue.enqueue_with_slot(original)
    before = await admission_db.rows()
    with pytest.raises(asyncpg.UniqueViolationError):
        await queue.enqueue_with_slot(replace(original, user_id=second_user, chat_id=second_user))
    assert await admission_db.rows() == before


@pytest.mark.asyncio
async def test_postgres_waiter_uses_snapshot_after_admission_lock(admission_db):
    queue = admission_db.queue(queue_limit=1)
    job = make_job(1)
    waiter = None
    try:
        async with admission_db.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1, $2)", DOWNLOAD_ADMISSION_LOCK_NAMESPACE, DOWNLOAD_ADMISSION_LOCK_KEY)
                await conn.execute("INSERT INTO mediahub_active_jobs (job_id, user_id) VALUES ($1, $2)", job.job_id, job.user_id)
                await conn.execute(
                    "INSERT INTO mediahub_jobs (job_id, user_id, chat_id, status_message_id, source_url) VALUES ($1, $2, $3, $4, $5)",
                    job.job_id, job.user_id, job.chat_id, job.status_message_id, job.source_url,
                )
                waiter = asyncio.create_task(queue.enqueue_with_slot(make_job(2)))
                # Prove the other statement started before this transaction
                # commits, rather than relying on timing-dependent sleeps.
                async with asyncio.timeout(5):
                    while not await admission_db.control.fetchval("""
                        SELECT EXISTS (
                            SELECT 1 FROM pg_locks
                            WHERE locktype='advisory' AND NOT granted
                              AND classid=$1::oid AND objid=$2::oid AND objsubid=2
                              AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                        )
                    """, DOWNLOAD_ADMISSION_LOCK_NAMESPACE, DOWNLOAD_ADMISSION_LOCK_KEY):
                        await asyncio.sleep(0.01)
        with pytest.raises(QueueFull):
            await waiter
        await admission_db.assert_consistent(1)
    finally:
        if waiter is not None and not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.asyncio
async def test_postgres_admission_rejects_repeatable_read(admission_db):
    job = make_job()
    with pytest.raises(asyncpg.PostgresError) as error:
        async with admission_db.pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read"):
                await conn.fetchrow(
                    "SELECT * FROM mediahub_enqueue_download($1, $2, $3, $4, $5, $6, $7)",
                    job.job_id, job.user_id, job.chat_id, job.status_message_id, job.source_url, 2, 25,
                )
    assert error.value.sqlstate == "25000"
    await admission_db.assert_consistent(0)


@pytest.mark.asyncio
async def test_postgres_schema_is_idempotent_and_preserves_admitted_jobs(admission_db):
    queue = admission_db.queue()
    assert await queue.enqueue_with_slot(make_job(1))
    async with admission_db.pool.acquire() as conn:
        await conn.execute(SCHEMA)
    assert await queue.enqueue_with_slot(make_job(2))
    await admission_db.assert_consistent(2)


@pytest.mark.asyncio
async def test_postgres_legacy_queue_only_admission_still_respects_capacity(admission_db):
    queue = admission_db.queue(queue_limit=1)
    await queue.enqueue(make_job(1))
    before = await admission_db.rows()
    with pytest.raises(QueueFull):
        await queue.enqueue_with_slot(make_job(2))
    assert await admission_db.rows() == before
