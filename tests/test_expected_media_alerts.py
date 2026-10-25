import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from yt_dlp.utils import DownloadError

from app import worker
from app.alerts import Fault, OwnerAlerts
from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import (
    AudioUnavailable,
    AuthenticationRequired,
    InvalidInstagramUrl,
    MediaNotFound,
    MediaTooLarge,
    PrivateMedia,
    QueueFull,
    UnsupportedMedia,
    UserLimitReached,
)
from app.models import DownloadJob


EXPECTED_ERRORS = [
    AudioUnavailable,
    AuthenticationRequired,
    InvalidInstagramUrl,
    MediaNotFound,
    MediaTooLarge,
    PrivateMedia,
    QueueFull,
    UnsupportedMedia,
    UserLimitReached,
]
RAW_DIAGNOSTIC = "PROVIDER_DIAGNOSTIC_DO_NOT_SHOW"
GENERIC_MESSAGE = "Yuklashda kutilmagan xato yuz berdi. Keyinroq urinib ko‘ring."


@pytest.mark.parametrize("error_type", EXPECTED_ERRORS)
@pytest.mark.parametrize("source", ["exception", "fault_type"])
@pytest.mark.asyncio
async def test_expected_media_failures_never_enqueue_owner_alert(error_type, source):
    alerts = OwnerAlerts(MagicMock(), 123)
    alerts.install()
    try:
        logger = logging.getLogger("app.worker")
        if source == "exception":
            try:
                raise error_type(RAW_DIAGNOSTIC)
            except error_type:
                logger.exception("expected_media_unavailable")
        else:
            logger.error("expected_media_unavailable", extra={"fault_type": error_type})
        await asyncio.sleep(0)
        assert alerts.queue.empty()
    finally:
        alerts.uninstall()


@pytest.mark.parametrize("error_type", [RuntimeError, OSError])
@pytest.mark.parametrize("source", ["exception", "fault_type"])
@pytest.mark.asyncio
async def test_unexpected_failures_still_enqueue_sanitized_owner_alert(error_type, source):
    bot = MagicMock(send_message=AsyncMock())
    alerts = OwnerAlerts(bot, 123)
    alerts.install()
    try:
        logger = logging.getLogger("app.worker")
        if source == "exception":
            try:
                raise error_type(RAW_DIAGNOSTIC)
            except error_type:
                # Real unexpected exception info takes precedence over a
                # conflicting expected error attached by a logging caller.
                logger.exception("job_failed", extra={"fault_type": UnsupportedMedia})
        else:
            logger.error("job_failed", extra={"fault_type": error_type})
        await asyncio.sleep(0)
        assert alerts.queue.qsize() == 1
        fault = alerts.queue.get_nowait()
        assert fault == Fault("worker", error_type.__name__)
        await alerts.send(fault)
        payload = bot.send_message.await_args.args[1]
        assert error_type.__name__ in payload
        assert RAW_DIAGNOSTIC not in payload
    finally:
        alerts.uninstall()


@pytest.fixture
def media_job(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, TEMP_DIR=str(tmp_path))
    job = DownloadJob.create(
        user_id=7, chat_id=7, status_message_id=1,
        source_url="https://www.instagram.com/reel/DZUKz2etwa1/",
    )
    temporary_media = Path(settings.temp_dir) / str(job.job_id)
    temporary_media.mkdir()
    (temporary_media / "partial.mp4").write_bytes(b"incomplete fixture")
    bot = MagicMock(send_message=AsyncMock(), edit_message_text=AsyncMock(), delete_message=AsyncMock())
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock(), interrupt=AsyncMock())
    downloader = InstagramDownloader(settings)
    downloader.cleanup = AsyncMock(wraps=downloader.cleanup)
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "record_download_if_watched", AsyncMock())
    monkeypatch.setattr(worker, "_status_text", AsyncMock(return_value=GENERIC_MESSAGE))
    return bot, MagicMock(), queue, MagicMock(), downloader, settings, job, temporary_media


@pytest.mark.asyncio
async def test_unavailable_reel_finishes_job_with_information_and_no_owner_alert(media_job):
    bot, pool, queue, limiter, downloader, settings, job, temporary_media = media_job
    alerts = OwnerAlerts(bot, 123)
    alerts.install()
    try:
        with (
            patch("app.downloader.YoutubeDL.extract_info", side_effect=DownloadError(
                "Instagram sent an empty media response. " + RAW_DIAGNOSTIC,
            )),
            patch("app.downloader.time.sleep"),
            patch.object(downloader, "_extract_via_instaloader", side_effect=UnsupportedMedia("No public media")),
            patch.object(downloader, "_extract_open_graph", side_effect=UnsupportedMedia("No public metadata")),
        ):
            await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)
        await asyncio.sleep(0)
        message = bot.edit_message_text.await_args.kwargs["text"]
        assert message.startswith("ℹ️")
        assert "❌" not in message
        assert any(word in message.lower() for word in ("topilmadi", "o‘chirilgan", "mavjud emas"))
        assert "cookie" not in message.lower()
        assert RAW_DIAGNOSTIC not in message
        assert alerts.queue.empty()
        downloader.cleanup.assert_awaited_once_with(str(job.job_id))
        queue.acknowledge.assert_awaited_once_with(job)
        assert not temporary_media.exists()
    finally:
        alerts.uninstall()
        await downloader.close()


@pytest.mark.asyncio
async def test_unexpected_downloader_failure_still_alerts_and_finishes_safely(media_job):
    bot, pool, queue, limiter, downloader, settings, job, temporary_media = media_job
    alerts = OwnerAlerts(bot, 123)
    alerts.install()
    try:
        with patch("app.downloader.YoutubeDL.extract_info", side_effect=RuntimeError(RAW_DIAGNOSTIC)):
            await worker.process_job(bot, pool, queue, limiter, downloader, settings, job)
        await asyncio.sleep(0)
        assert bot.edit_message_text.await_args.kwargs["text"] == f"❌ {GENERIC_MESSAGE}"
        assert alerts.queue.qsize() == 1
        fault = alerts.queue.get_nowait()
        assert fault == Fault("worker", "RuntimeError")
        await alerts.send(fault)
        assert RAW_DIAGNOSTIC not in bot.send_message.await_args.args[1]
        downloader.cleanup.assert_awaited_once_with(str(job.job_id))
        queue.acknowledge.assert_awaited_once_with(job)
        assert not temporary_media.exists()
    finally:
        alerts.uninstall()
        await downloader.close()
