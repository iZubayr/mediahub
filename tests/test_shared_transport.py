import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.config import Settings
from app.downloader import InstagramDownloader, MediaItem
from app.media_transport import MediaTransport, media_client
from app.models import DownloadJob
from app import worker


@pytest.mark.asyncio
async def test_ten_transfers_share_one_bounded_client_without_buffering_whole_files(monkeypatch):
    settings = Settings(WORKER_CONCURRENCY=10)
    transport = MediaTransport(settings)
    await transport.client.aclose()
    active = maximum = 0
    gate = asyncio.Event()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            if active == 10:
                gate.set()
            try:
                await gate.wait()
                chunk = b"x" * (64 * 1024)
                for _ in range(16):
                    yield chunk
                    await asyncio.sleep(0)
            finally:
                active -= 1

    transport.client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "video/mp4"}, stream=Body()),
    ))
    downloader = InstagramDownloader(settings, transport=transport)
    received = []

    async def send(bot, chat_id, item, input_file, caption, timeout, *, reply_markup=None):
        size = 0
        async for chunk in input_file.read(bot):
            assert len(chunk) <= 64 * 1024
            size += len(chunk)
        received.append(size)

    monkeypatch.setattr(worker, "_send_file", send)
    try:
        await asyncio.wait_for(asyncio.gather(*(
            worker.send_item(MagicMock(), downloader, settings,
                DownloadJob.create(user_id=user, chat_id=user, status_message_id=1, source_url="url"),
                MediaItem("https://cdn.test/file.mp4", "file.mp4", "video"), 1, 1, "caption")
            for user in range(10)
        )), timeout=3)
        assert maximum == 10 and received == [1024 * 1024] * 10
        assert not transport.client.is_closed
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_audio_cache_hit_checks_access_without_download_or_encoding(monkeypatch):
    from app.downloader import ResolveResult
    from app.media_cache import CachedTelegramMedia
    bot = MagicMock(send_audio=AsyncMock(), delete_message=AsyncMock())
    queue = MagicMock(acknowledge=AsyncMock(), touch=AsyncMock())
    downloader = MagicMock(resolve=AsyncMock(return_value=ResolveResult(items=[
        MediaItem("https://cdn.test/video.mp4", "video.mp4", "video"),
    ])), cleanup=AsyncMock())
    request = DownloadJob.create(user_id=1, chat_id=2, status_message_id=3, source_url="https://instagram.com/p/x/", audio_only=True)
    monkeypatch.setattr(worker, "bot_audio_cover", AsyncMock(return_value=b"avatar"))
    read = AsyncMock(return_value=CachedTelegramMedia("saved-mp3", "audio"))
    monkeypatch.setattr(worker, "load_cached_media", read)
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="caption"))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    prepare = AsyncMock()
    monkeypatch.setattr(worker, "prepare_audio", prepare)
    await worker.process_job(bot, MagicMock(), queue, MagicMock(), downloader, Settings(), request)
    bot.send_audio.assert_awaited_once()
    assert bot.send_audio.await_args.kwargs["audio"] == "saved-mp3"
    assert read.await_args.kwargs["variant"].startswith("audio:m4a-copy-mp3-v2:")
    prepare.assert_not_awaited()
    downloader.resolve.assert_awaited_once_with(request.source_url)


def test_audio_and_avatar_changes_cannot_reuse_the_video_cache():
    from app.media_cache import source_cache_key
    url = "https://instagram.com/p/x/"
    keys = [source_cache_key(url), source_cache_key(url, variant="audio:first-avatar"),
            source_cache_key(url, variant="audio:changed-avatar")]
    assert len(set(keys)) == 3
