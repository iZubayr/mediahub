import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import asyncpg
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import Chat, Message, Update, User

from app.bot import create_dispatcher
from app.config import Settings
from app.errors import QueueFull
from app.texts import TEXT_DEFS_BY_KEY
from app.worker_state import WorkerActivityTracker


def _settings(monkeypatch, **overrides) -> Settings:
    base = {
        "TELEGRAM_BOT_TOKEN": "123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "PUBLIC_BASE_URL": "https://example.com",
        "TELEGRAM_WEBHOOK_SECRET": "0123456789abcdef",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    return Settings()


def _make_message(text: str, user_id: int = 777) -> Message:
    user = User(id=user_id, is_bot=False, first_name="User")
    chat = Chat(id=user_id, type="private")
    return Message(message_id=1, date=datetime.now(), chat=chat, from_user=user, text=text)


def _make_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.id = 999
    return bot


async def _fake_get_text(pool, key, **format_args):
    template = TEXT_DEFS_BY_KEY[key].default
    return template.format(**format_args) if format_args else template


@pytest.fixture(autouse=True)
def _patch_common(monkeypatch):
    monkeypatch.setattr("app.bot.get_text", _fake_get_text)
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.bot.upsert_user", AsyncMock(return_value=None))


@pytest.mark.asyncio
async def test_idle_tracker_persists_job_before_waking_bounded_workers(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    downloader = MagicMock()

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(return_value=True)) as enqueue_mock,
        patch("app.worker.process_job", AsyncMock()) as process_job_mock,
    ):
        dispatcher = create_dispatcher(settings, FakePool(), tracker, downloader)
        bot = _make_bot()
        message = _make_message("https://www.instagram.com/reel/ABC123/")
        update = Update(update_id=1, message=message)

        await dispatcher.feed_update(bot, update)
        await asyncio.sleep(0)
        enqueue_mock.assert_awaited_once()
        tracker.notify_queued.assert_called_once()
        process_job_mock.assert_not_called()


@pytest.mark.asyncio
async def test_busy_tracker_falls_back_to_queue(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    tracker = WorkerActivityTracker()
    await tracker.enter()  # simulate a worker already processing something
    downloader = MagicMock()

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(return_value=True)) as enqueue_mock,
        patch("app.worker.process_job", AsyncMock()) as process_job_mock,
    ):
        dispatcher = create_dispatcher(settings, FakePool(), tracker, downloader)
        bot = _make_bot()
        message = _make_message("https://www.instagram.com/reel/ABC123/")
        update = Update(update_id=2, message=message)

        await dispatcher.feed_update(bot, update)

        enqueue_mock.assert_awaited_once()
        process_job_mock.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_mode_without_tracker_always_uses_queue(monkeypatch) -> None:
    """No activity_tracker/downloader passed (webhook mode) — must always
    go through the queue, never the fast path."""
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(return_value=True)) as enqueue_mock,
    ):
        dispatcher = create_dispatcher(settings, FakePool())  # no tracker/downloader
        bot = _make_bot()
        message = _make_message("https://www.instagram.com/reel/ABC123/")
        update = Update(update_id=3, message=message)

        await dispatcher.feed_update(bot, update)

        enqueue_mock.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [False, QueueFull("full"), asyncpg.PostgresError("failed"), ConnectionResetError("outcome unknown")])
async def test_rejected_or_uncertain_admission_never_releases_or_retries_a_slot(monkeypatch, outcome):
    settings = _settings(monkeypatch)
    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    admission = AsyncMock(side_effect=outcome) if isinstance(outcome, Exception) else AsyncMock(return_value=outcome)
    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", admission),
        patch("app.limits.RateLimiter.release_job_slot", AsyncMock()) as release,
    ):
        dispatcher = create_dispatcher(settings, object(), tracker)
        bot = _make_bot()
        await dispatcher.feed_update(bot, Update(update_id=4, message=_make_message("https://instagram.com/reel/ABC123/")))
    admission.assert_awaited_once()
    release.assert_not_awaited()
    tracker.notify_queued.assert_not_called()
    bot.return_value.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_is_not_woken_before_atomic_admission_commits(monkeypatch):
    settings = _settings(monkeypatch)
    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    started, committed = asyncio.Event(), asyncio.Event()

    async def admission(job):
        started.set()
        await committed.wait()
        return True

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(side_effect=admission)),
    ):
        dispatcher = create_dispatcher(settings, object(), tracker)
        task = asyncio.create_task(dispatcher.feed_update(_make_bot(), Update(update_id=5, message=_make_message("https://instagram.com/reel/ABC123/"))))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            tracker.notify_queued.assert_not_called()
        finally:
            committed.set()
            await task
    tracker.notify_queued.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    asyncpg.ConnectionDoesNotExistError("connection lost"),
    asyncpg.ConnectionFailureError("connection failed"),
    asyncpg.InterfaceError("connection closed"),
    ConnectionResetError("response lost"),
    OSError("connection unavailable"),
    TimeoutError("response timed out"),
])
async def test_uncertain_admission_asks_user_to_wait_without_retry_or_slot_release(monkeypatch, error):
    settings = _settings(monkeypatch)
    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    admission = AsyncMock(side_effect=error)
    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", admission),
        patch("app.limits.RateLimiter.release_job_slot", AsyncMock()) as release,
    ):
        dispatcher = create_dispatcher(settings, object(), tracker)
        bot = _make_bot()
        await dispatcher.feed_update(bot, Update(update_id=6, message=_make_message("https://instagram.com/reel/ABC123/")))
    admission.assert_awaited_once()
    release.assert_not_awaited()
    tracker.notify_queued.assert_not_called()
    bot.return_value.edit_text.assert_awaited_once_with(TEXT_DEFS_BY_KEY["enqueue_uncertain"].default)


@pytest.mark.asyncio
@pytest.mark.parametrize("progress_deleted", [False, True])
async def test_committed_job_survives_response_loss_even_if_worker_deleted_progress(monkeypatch, progress_deleted):
    settings = _settings(monkeypatch)
    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    committed_jobs = []

    async def admission(job):
        committed_jobs.append(job)
        raise ConnectionResetError("commit response lost")

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(side_effect=admission)) as enqueue,
        patch("app.limits.RateLimiter.release_job_slot", AsyncMock()) as release,
    ):
        dispatcher = create_dispatcher(settings, object(), tracker)
        bot = _make_bot()
        if progress_deleted:
            bot.return_value.edit_text.side_effect = TelegramBadRequest(
                method=EditMessageText(chat_id=777, message_id=1, text="uncertain"),
                message="Bad Request: message to edit not found",
            )
        await dispatcher.feed_update(bot, Update(update_id=7, message=_make_message("https://instagram.com/reel/ABC123/")))
    assert len(committed_jobs) == 1
    assert committed_jobs[0].source_url == "https://instagram.com/reel/ABC123/"
    enqueue.assert_awaited_once()
    release.assert_not_awaited()
    tracker.notify_queued.assert_not_called()
    bot.return_value.edit_text.assert_awaited_once_with(TEXT_DEFS_BY_KEY["enqueue_uncertain"].default)
    assert bot.await_count == 1  # No replacement status or retry message after an edit failure.


@pytest.mark.asyncio
async def test_uncertain_notice_survives_a_text_cache_refresh_failure(monkeypatch):
    settings = _settings(monkeypatch)

    async def get_text(pool, key, **format_args):
        if key == "enqueue_uncertain":
            raise asyncpg.ConnectionDoesNotExistError("database still unavailable")
        return await _fake_get_text(pool, key, **format_args)

    monkeypatch.setattr("app.bot.get_text", get_text)
    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(side_effect=TimeoutError())),
    ):
        dispatcher = create_dispatcher(settings, object())
        bot = _make_bot()
        await dispatcher.feed_update(bot, Update(update_id=8, message=_make_message("https://instagram.com/reel/ABC123/")))
    bot.return_value.edit_text.assert_awaited_once_with(TEXT_DEFS_BY_KEY["enqueue_uncertain"].default)


@pytest.mark.asyncio
async def test_cancelled_admission_does_not_release_retry_notify_or_edit_status(monkeypatch):
    settings = _settings(monkeypatch)
    tracker = WorkerActivityTracker()
    tracker.notify_queued = MagicMock()
    started = asyncio.Event()
    keep_waiting = asyncio.Event()

    async def admission(job):
        started.set()
        await keep_waiting.wait()
        return True

    with (
        patch("app.limits.RateLimiter.allow_request", AsyncMock(return_value=True)),
        patch("app.limits.RateLimiter.allow_daily_download", AsyncMock(return_value=True)),
        patch("app.queue.DownloadQueue.enqueue_with_slot", AsyncMock(side_effect=admission)) as enqueue,
        patch("app.limits.RateLimiter.release_job_slot", AsyncMock()) as release,
    ):
        dispatcher = create_dispatcher(settings, object(), tracker)
        bot = _make_bot()
        task = asyncio.create_task(dispatcher.feed_update(bot, Update(update_id=9, message=_make_message("https://instagram.com/reel/ABC123/"))))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    enqueue.assert_awaited_once()
    release.assert_not_awaited()
    tracker.notify_queued.assert_not_called()
    bot.return_value.edit_text.assert_not_awaited()
