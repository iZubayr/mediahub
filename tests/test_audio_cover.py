import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import audio_cover, worker
from app.config import Settings
from app.downloader import MediaItem
from app.models import DownloadJob


JPEG = b"\xff\xd8bot-avatar\xff\xd9"


def photo(width, height, size=1000):
    return SimpleNamespace(width=width, height=height, file_size=size)


def avatar_bot():
    async def download(file, *, destination, timeout):
        destination.write(JPEG)

    return MagicMock(id=123, get_user_profile_photos=AsyncMock(return_value=SimpleNamespace(
        photos=[[photo(160, 160), photo(320, 320), photo(640, 640)]],
    )), download=AsyncMock(side_effect=download))


@pytest.mark.asyncio
async def test_avatar_is_bots_own_jpeg_and_concurrent_jobs_share_one_download():
    bot = avatar_bot()
    covers = await asyncio.gather(*(audio_cover.bot_audio_cover(bot) for _ in range(8)))
    assert covers == [JPEG] * 8
    bot.get_user_profile_photos.assert_awaited_once_with(user_id=123, limit=1, request_timeout=2)
    bot.download.assert_awaited_once()
    assert bot.download.await_args.args[0].width == 320
    assert await audio_cover.bot_audio_cover(bot) == JPEG
    assert bot.download.await_count == 1


@pytest.mark.asyncio
async def test_avatar_outage_reuses_cached_image_and_backs_off():
    bot = avatar_bot()
    await audio_cover.bot_audio_cover(bot)
    audio_cover._states[bot].expires_at = 0
    bot.get_user_profile_photos.side_effect = OSError("Telegram unavailable")
    assert await audio_cover.bot_audio_cover(bot) == JPEG
    assert await audio_cover.bot_audio_cover(bot) == JPEG
    assert bot.get_user_profile_photos.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [b"not-jpeg", b"\xff\xd8" + b"x" * 200_000], ids=["not-jpeg", "oversized"])
async def test_invalid_thumbnail_is_not_sent(data):
    bot = avatar_bot()

    async def download(file, *, destination, timeout):
        destination.write(data)

    bot.download.side_effect = download
    assert await audio_cover.bot_audio_cover(bot) is None


@pytest.mark.asyncio
async def test_every_carousel_audio_upload_has_fresh_bot_thumbnail(tmp_path, monkeypatch):
    bot = MagicMock(send_audio=AsyncMock())
    monkeypatch.setattr(worker, "bot_audio_cover", AsyncMock(return_value=JPEG))
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="Manba"))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())

    async def prepare(*args):
        target = tmp_path / f"{args[-1]}.mp3"
        target.write_bytes(b"audio")
        return target

    monkeypatch.setattr(worker, "prepare_audio", prepare)
    job = DownloadJob.create(user_id=1, chat_id=2, status_message_id=3, source_url="url", audio_only=True)
    await worker.send_audio_items(bot, MagicMock(), Settings(), job, [MediaItem("url", "x.mp4", "video")] * 2)
    thumbnails = [call.kwargs["thumbnail"] for call in bot.send_audio.await_args_list]
    assert thumbnails[0] is not thumbnails[1]
    assert [thumb.data for thumb in thumbnails] == [JPEG, JPEG]
    assert not list(tmp_path.glob("*.mp3"))
