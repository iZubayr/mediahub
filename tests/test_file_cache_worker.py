from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendVideo
import pytest

from app import worker
from app.config import Settings
from app.downloader import MediaItem, ResolveResult
from app.errors import PrivateMedia
from app.media_cache import CachedTelegramMedia
from app.models import DownloadJob


@pytest.fixture
def delivery(monkeypatch):
    job = DownloadJob.create(
        user_id=1,
        chat_id=2,
        status_message_id=3,
        source_url="https://instagram.com/reel/CacheMe/",
    )
    bot = MagicMock(edit_message_text=AsyncMock(), delete_message=AsyncMock())
    pool = MagicMock()
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock(), interrupt=AsyncMock())
    limiter = MagicMock()
    downloader = MagicMock(cleanup=AsyncMock())
    settings = Settings(TELEGRAM_FILE_CACHE_TTL_SECONDS=60)
    history = AsyncMock()
    monkeypatch.setattr(worker, "get_text", AsyncMock(return_value="text"))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    return bot, pool, queue, limiter, downloader, settings, job, history


@pytest.mark.asyncio
async def test_public_file_id_reuses_delivery_after_access_check(delivery, monkeypatch) -> None:
    bot, pool, queue, limiter, downloader, settings, job, history = delivery
    cached = CachedTelegramMedia("telegram-file-id", "video")
    load = AsyncMock(return_value=cached)
    send = AsyncMock()
    downloader.resolve = AsyncMock(return_value=ResolveResult(items=[
        MediaItem("https://cdn.test/video.mp4", "video.mp4", "video"),
    ]))
    monkeypatch.setattr(worker, "load_cached_media", load)
    monkeypatch.setattr(worker, "send_cached_item", send)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    load.assert_awaited_once_with(pool, job.source_url, 60)
    send.assert_awaited_once_with(bot, pool, settings, job, cached)
    downloader.resolve.assert_awaited_once_with(job.source_url)


@pytest.mark.asyncio
async def test_cached_post_is_not_sent_after_access_is_revoked(delivery, monkeypatch):
    bot, pool, queue, limiter, downloader, settings, job, _ = delivery
    downloader.resolve = AsyncMock(side_effect=PrivateMedia("Instagram access was revoked."))
    send, stream = AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=CachedTelegramMedia("previously-public", "video")))
    monkeypatch.setattr(worker, "send_cached_item", send)
    monkeypatch.setattr(worker, "_send_items_with_heartbeat", stream)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    downloader.resolve.assert_awaited_once_with(job.source_url)
    send.assert_not_awaited()
    stream.assert_not_awaited()
    assert "access was revoked" in bot.edit_message_text.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_incomplete_post_does_not_authorize_cached_video(delivery, monkeypatch):
    bot, pool, queue, limiter, downloader, settings, job, _ = delivery
    preview = ResolveResult(items=[MediaItem("https://cdn.test/preview.jpg", "preview.jpg", "photo")], partial=True)
    downloader.resolve = AsyncMock(return_value=preview)
    send, stream = AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=CachedTelegramMedia("previously-public", "video")))
    monkeypatch.setattr(worker, "send_cached_item", send)
    monkeypatch.setattr(worker, "_send_items_with_heartbeat", stream)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    downloader.resolve.assert_awaited_once_with(job.source_url)
    send.assert_not_awaited()
    stream.assert_awaited_once()
    assert stream.await_args.args[5] == preview.items


@pytest.mark.asyncio
async def test_rejected_cached_file_id_invalidates_and_streams_from_instagram(
    delivery, monkeypatch
) -> None:
    bot, pool, queue, limiter, downloader, settings, job, _ = delivery
    cached = CachedTelegramMedia("stale-file-id", "video")
    rejected = TelegramBadRequest(
        method=SendVideo(chat_id=job.chat_id, video=cached.file_id),
        message="Bad Request: wrong file identifier",
    )
    downloader.resolve = AsyncMock(
        return_value=ResolveResult(
            items=[MediaItem("https://cdn.test/video.mp4", "video.mp4", "video")]
        )
    )
    invalidate = AsyncMock()
    streamed = AsyncMock(return_value=None)
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=cached))
    monkeypatch.setattr(worker, "send_cached_item", AsyncMock(side_effect=rejected))
    monkeypatch.setattr(worker, "invalidate_cached_media", invalidate)
    monkeypatch.setattr(worker, "_send_items_with_heartbeat", streamed)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    invalidate.assert_awaited_once_with(pool, job.source_url, file_id=cached.file_id)
    downloader.resolve.assert_awaited_once_with(job.source_url)
    streamed.assert_awaited_once()
    queue.acknowledge.assert_awaited_once_with(job)


@pytest.mark.asyncio
async def test_successful_single_stream_persists_returned_file_id(delivery, monkeypatch) -> None:
    bot, pool, queue, limiter, downloader, settings, job, _ = delivery
    result = ResolveResult(
        items=[MediaItem("https://cdn.test/video.mp4", "video.mp4", "video", has_audio=True)]
    )
    downloader.resolve = AsyncMock(return_value=result)
    reusable = CachedTelegramMedia("new-file-id", "video")
    store = AsyncMock(return_value=True)
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=None))
    monkeypatch.setattr(
        worker, "_send_items_with_heartbeat", AsyncMock(return_value=reusable)
    )
    monkeypatch.setattr(worker, "store_cached_media", store)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    store.assert_awaited_once_with(pool, job.source_url, reusable, 60)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_audio", [None, False])
async def test_unverified_or_silent_video_is_not_persisted_in_file_cache(
    delivery, monkeypatch, has_audio,
) -> None:
    bot, pool, queue, limiter, downloader, settings, job, _ = delivery
    downloader.resolve = AsyncMock(return_value=ResolveResult(items=[
        MediaItem("https://cdn.test/video.mp4", "video.mp4", "video", has_audio=has_audio),
    ]))
    store = AsyncMock()
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "_send_items_with_heartbeat", AsyncMock(
        return_value=CachedTelegramMedia("unverified-file-id", "video"),
    ))
    monkeypatch.setattr(worker, "store_cached_media", store)

    await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)

    store.assert_not_awaited()
    queue.acknowledge.assert_awaited_once_with(job)
