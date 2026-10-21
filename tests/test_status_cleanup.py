import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import DeleteMessage
import pytest

from app import worker
from app.config import Settings
from app.downloader import MediaItem, ResolveResult
from app.errors import UnsupportedMedia
from app.models import DownloadJob
from app.texts import TEXT_DEFS_BY_KEY


@pytest.fixture
def delivery(monkeypatch):
    job = DownloadJob.create(user_id=1, chat_id=2, status_message_id=42, source_url="https://instagram.com/p/x/")
    bot = MagicMock(delete_message=AsyncMock(), edit_message_text=AsyncMock())
    result = ResolveResult(items=[MediaItem("x", "x.mp4", "video")] * 2)
    downloader = MagicMock(resolve=AsyncMock(return_value=result), cleanup=AsyncMock())
    queue = MagicMock(acknowledge=AsyncMock(), touch=AsyncMock())
    limiter = MagicMock(release_job_slot=AsyncMock())
    history = AsyncMock()
    monkeypatch.setattr(worker, "record_download_if_watched", history)
    monkeypatch.setattr(worker, "get_text", AsyncMock(side_effect=lambda pool, key, **kwargs: key))
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="caption"))
    return bot, MagicMock(), queue, limiter, downloader, Settings(), job, history


@pytest.mark.asyncio
async def test_status_deleted_only_after_every_upload_and_pending_progress_stops(delivery, monkeypatch):
    bot, _, queue, limiter, downloader, _, job, history = delivery
    uploaded = []
    pending_progress = asyncio.Event()
    active_edits = 0

    async def blocked_edit(**kwargs):
        nonlocal active_edits
        active_edits += 1
        pending_progress.set()
        try:
            await asyncio.Event().wait()
        finally:
            active_edits -= 1

    async def send(*args):
        await pending_progress.wait()
        bot.delete_message.assert_not_awaited()
        uploaded.append(args[5])

    async def delete(**kwargs):
        assert sorted(uploaded) == [1, 2]
        assert str(job.job_id) not in worker._status_tasks
        assert active_edits == 0

    bot.edit_message_text.side_effect = blocked_edit
    bot.delete_message.side_effect = delete
    monkeypatch.setattr(worker, "send_item", send)
    await asyncio.wait_for(worker.process_job(*delivery[:-1]), timeout=2)

    bot.delete_message.assert_awaited_once_with(chat_id=2, message_id=42)
    queue.acknowledge.assert_awaited_once_with(job)
    limiter.release_job_slot.assert_not_awaited()
    downloader.cleanup.assert_awaited_once_with(str(job.job_id))
    assert history.await_args.args[-1] == "completed"


@pytest.mark.parametrize("outcome", ["partial", "failed"])
@pytest.mark.asyncio
async def test_warning_or_error_is_preserved(delivery, monkeypatch, outcome):
    bot, _, _, _, downloader, _, job, history = delivery
    downloader.resolve.return_value.partial = outcome == "partial"
    monkeypatch.setattr(worker, "send_item", AsyncMock(side_effect=UnsupportedMedia("bad video") if outcome == "failed" else None))
    await worker.process_job(*delivery[:-1])
    bot.delete_message.assert_not_awaited()
    last = bot.edit_message_text.await_args.kwargs
    assert last["message_id"] == job.status_message_id
    assert last["text"] == ("partial_carousel" if outcome == "partial" else "❌ bad video")
    assert history.await_args.args[-1] == outcome


@pytest.mark.parametrize("error_type,message,expect_fallback", [
    (TelegramBadRequest, "Bad Request: message to delete not found", False),
    (TelegramBadRequest, "Bad Request: message can't be deleted", True),
    (TelegramForbiddenError, "Forbidden", True),
    (TelegramNetworkError, "Request timeout", True),
])
@pytest.mark.asyncio
async def test_deletion_failure_never_marks_delivered_media_failed(delivery, monkeypatch, error_type, message, expect_fallback):
    bot, _, queue, _, _, _, job, history = delivery
    bot.delete_message.side_effect = error_type(method=DeleteMessage(chat_id=2, message_id=42), message=message)
    monkeypatch.setattr(worker, "send_item", AsyncMock())
    await worker.process_job(*delivery[:-1])
    assert history.await_args.args[-1] == "completed"
    queue.acknowledge.assert_awaited_once_with(job)
    texts = [call.kwargs["text"] for call in bot.edit_message_text.await_args_list]
    assert ("done" in texts) == expect_fallback
    assert not any(text.startswith("❌") for text in texts)


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.asyncio
async def test_status_text_database_failure_preserves_delivery_outcome(delivery, monkeypatch, partial):
    bot, _, queue, _, downloader, _, job, history = delivery
    downloader.resolve.return_value.partial = partial
    bot.delete_message.side_effect = TelegramBadRequest(
        method=DeleteMessage(chat_id=2, message_id=42), message="message can't be deleted"
    )
    monkeypatch.setattr(worker, "get_text", AsyncMock(side_effect=RuntimeError("database unavailable")))
    monkeypatch.setattr(worker, "send_item", AsyncMock())

    await worker.process_job(*delivery[:-1])

    expected_key = "partial_carousel" if partial else "done"
    assert bot.edit_message_text.await_args.kwargs["text"] == TEXT_DEFS_BY_KEY[expected_key].default
    assert history.await_args.args[-1] == ("partial" if partial else "completed")
    queue.acknowledge.assert_awaited_once_with(job)


@pytest.mark.asyncio
async def test_error_reporting_survives_status_text_database_failure(delivery, monkeypatch):
    bot, _, queue, _, downloader, _, job, history = delivery
    downloader.resolve.side_effect = RuntimeError("extractor failed")
    monkeypatch.setattr(worker, "get_text", AsyncMock(side_effect=RuntimeError("database unavailable")))

    await worker.process_job(*delivery[:-1])

    assert bot.edit_message_text.await_args.kwargs["text"] == (
        "❌ " + TEXT_DEFS_BY_KEY["unexpected_download_error"].default
    )
    assert history.await_args.args[-1] == "failed"
    queue.acknowledge.assert_awaited_once_with(job)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "partial", "failed"])
async def test_source_deleted_only_after_confirmed_complete_delivery(delivery, monkeypatch, outcome):
    bot, pool, queue, limiter, downloader, settings, original, history = delivery
    job = replace(original, source_message_id=17)
    downloader.resolve.return_value.partial = outcome == "partial"
    sent = AsyncMock(side_effect=UnsupportedMedia("failed") if outcome == "failed" else None)
    monkeypatch.setattr(worker, "send_item", sent)

    async def acknowledge(request, *, status):
        assert status == outcome
        assert sent.await_count == (1 if outcome == "failed" else 2)
        return 17 if status == "completed" else None

    queue.acknowledge.side_effect = acknowledge
    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)
    deleted = [call.kwargs["message_id"] for call in bot.delete_message.await_args_list]
    assert (17 in deleted) is (outcome == "completed")
    assert history.await_args.args[-1] == outcome


@pytest.mark.asyncio
async def test_slow_source_deletion_does_not_hold_the_worker(monkeypatch):
    job = DownloadJob.create(user_id=1, chat_id=2, status_message_id=42,
                             source_url="url", source_message_id=17)
    queue = MagicMock(acknowledge=AsyncMock(return_value=17))
    bot = MagicMock(delete_message=AsyncMock(side_effect=lambda **kwargs: None))

    async def blocked(**kwargs):
        await asyncio.Event().wait()

    bot.delete_message.side_effect = blocked
    monkeypatch.setattr(worker, "CHAT_ACTION_TIMEOUT_SECONDS", 0.01)
    await asyncio.wait_for(worker._acknowledge_delivery(bot, queue, job, "completed"), timeout=1)
    queue.acknowledge.assert_awaited_once_with(job, status="completed")
