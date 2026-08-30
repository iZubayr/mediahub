import asyncio
import os
import shutil
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import FSInputFile
import httpx
import pytest

from app.config import Settings
from app.downloader import InstagramDownloader, MediaItem
from app.errors import MediaTooLarge, UnsupportedMedia
from app.models import DownloadJob
from app.video import PreparedVideo, VideoProcessor
from app.worker import send_item, send_items


@pytest.mark.parametrize("codec,extension,audio_codec", [("libx264", "mp4", "aac"), ("libvpx-vp9", "webm", "libopus")])
@pytest.mark.asyncio
async def test_real_video_is_playable_mp4_with_audio_and_faststart(tmp_path, codec, extension, audio_codec):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe required for real video verification")
    source = tmp_path / f"sample.{extension}"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=10",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1",
        "-c:v", codec, "-threads", "2", "-pix_fmt", "yuv420p", "-c:a", audio_codec, str(source),
    ], check=True, timeout=30, capture_output=True, **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    processor = VideoProcessor(Settings())
    ready = await processor.prepare(source)
    video, audio, duration = await processor._probe(ready.path)
    assert video["codec_name"] == "h264"
    assert video["profile"] == "Constrained Baseline"
    assert video["level"] == 31
    assert video["has_b_frames"] == 0
    assert video["pix_fmt"] == "yuv420p"
    assert audio["codec_name"] == "aac"
    assert audio["profile"] == "LC"
    assert 0.9 <= duration <= 1.2
    assert (ready.width, ready.height) == (160, 96)
    data = ready.path.read_bytes()
    assert 0 < data.index(b"moov") < data.index(b"mdat")


@pytest.mark.parametrize("profile", ["High", "Main", "High 10"])
def test_desktop_h264_profiles_are_not_passed_through_to_phones(profile):
    from app.video import _can_copy_video

    source = {
        "codec_name": "h264", "codec_tag_string": "avc1", "profile": profile,
        "pix_fmt": "yuv420p", "level": 31, "has_b_frames": 2, "width": 720, "height": 1280,
        "field_order": "progressive", "avg_frame_rate": "30/1", "r_frame_rate": "30/1",
        "sample_aspect_ratio": "1:1", "start_time": "0.000000", "bit_rate": "1397484",
    }
    assert not _can_copy_video(source)


@pytest.mark.parametrize("overrides", [
    {"level": 51}, {"width": 2160, "height": 3840}, {"has_b_frames": 2},
    {"avg_frame_rate": "60/1", "r_frame_rate": "60/1"}, {"avg_frame_rate": "29/1"},
    {"pix_fmt": "yuv420p10le"}, {"field_order": "tt"}, {"bit_rate": "20000000"},
    {"sample_aspect_ratio": "4:3"}, {"start_time": "10.0"}, {"start_time": "N/A"},
    {"side_data_list": [{"rotation": -90}]},
])
def test_unsafe_mobile_parameters_require_encoding(overrides):
    from app.video import _can_copy_video

    source = {
        "codec_name": "h264", "codec_tag_string": "avc1", "profile": "Constrained Baseline",
        "pix_fmt": "yuv420p", "level": 31, "has_b_frames": 0, "width": 720, "height": 1280,
        "field_order": "progressive", "avg_frame_rate": "30/1", "r_frame_rate": "30/1",
        "sample_aspect_ratio": "1:1", "start_time": "0.000000", "bit_rate": "1397484",
    }
    assert _can_copy_video(source)
    assert not _can_copy_video({**source, **overrides})


@pytest.mark.parametrize("width,height,sar,rotation,expected", [
    (1080, 1920, "1:1", 0, (1080, 1920)),
    (1920, 1080, "1:1", -90, (1080, 1920)),
    (3840, 2160, "1:1", 0, (1920, 1080)),
    (720, 1280, "1:1", 0, (720, 1280)),
    (720, 576, "16:15", 0, (768, 576)),
    (160, 96, "1:1", 0, (160, 96)),
])
def test_mobile_geometry_preserves_portrait_rotation_and_display_aspect(width, height, sar, rotation, expected):
    from app.video import _mobile_geometry

    assert _mobile_geometry({"width": width, "height": height, "sample_aspect_ratio": sar, "side_data_list": [{"rotation": rotation}]}) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution,dimensions,level", [(1080, (1920, 1080), 40), (720, (1280, 720), 31)])
async def test_real_full_hd_source_keeps_detail_with_mobile_profile(tmp_path, resolution, dimensions, level):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    source = tmp_path / "large.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60",
        "-t", "0.5", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(source),
    ], check=True, timeout=30, capture_output=True, **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    processor = VideoProcessor(Settings(VIDEO_MAX_RESOLUTION=resolution))
    ready = await processor.prepare(source)
    video, audio, duration = await processor._probe(ready.path)
    assert (video["width"], video["height"]) == dimensions
    assert video["profile"] == "Constrained Baseline" and video["level"] == level
    assert video["has_b_frames"] == 0 and video["avg_frame_rate"] == "30/1"
    assert audio is None and 0.45 <= duration <= 0.55


@pytest.mark.asyncio
async def test_broken_video_rejected_and_output_cleaned(tmp_path):
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe required")
    source = tmp_path / "broken.mp4"
    source.write_bytes(b"not a video")
    with pytest.raises(UnsupportedMedia):
        await VideoProcessor(Settings()).prepare(source)
    assert not list(tmp_path.glob("*.telegram.mp4"))


@pytest.mark.asyncio
async def test_video_upload_uses_verified_local_file_and_configured_timeout(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "ready.mp4"
    source.write_bytes(b"source")
    output.write_bytes(b"prepared")
    downloader = MagicMock(download_to_temp=AsyncMock(return_value=source))
    downloader.video_processor.prepare = AsyncMock(return_value=PreparedVideo(output, 1080, 1920, 12))
    bot = MagicMock(send_video=AsyncMock())
    item = MediaItem("https://cdn.test/video.mp4", "video.mp4", "video")
    job = DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")
    await send_item(bot, downloader, Settings(UPLOAD_TIMEOUT_SECONDS=240), job, item, 1, 1, "caption")
    kwargs = bot.send_video.call_args.kwargs
    assert isinstance(kwargs["video"], FSInputFile)
    assert kwargs["video"].path == output
    assert kwargs["request_timeout"] == 240
    assert (kwargs["width"], kwargs["height"], kwargs["duration"]) == (1080, 1920, 12)
    assert not source.exists() and not output.exists()


@pytest.mark.asyncio
async def test_failed_preparation_never_uploads_and_removes_source(tmp_path):
    source = tmp_path / "bad.mp4"
    source.write_bytes(b"broken")
    downloader = MagicMock(download_to_temp=AsyncMock(return_value=source))
    downloader.video_processor.prepare = AsyncMock(side_effect=UnsupportedMedia("broken"))
    bot = MagicMock(send_video=AsyncMock())
    job = DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")
    with pytest.raises(UnsupportedMedia):
        await send_item(bot, downloader, Settings(), job, MediaItem("https://cdn.test/x", "x.mp4", "video"), 1, 1, "caption")
    bot.send_video.assert_not_awaited()
    assert not source.exists()


@pytest.mark.parametrize("body,headers,limit,error", [
    (b"", {}, 1, UnsupportedMedia),
    (b"<html>login</html>", {"content-type": "text/html"}, 1, UnsupportedMedia),
    (b"partial", {"content-range": "bytes 0-6/100"}, 1, UnsupportedMedia),
    (b"truncated", {"content-length": "500"}, 1, httpx.RemoteProtocolError),
    (b"x" * (1024 * 1024 + 1), {}, 1, MediaTooLarge),
], ids=["empty", "html", "partial-response", "truncated", "oversized"])
@pytest.mark.asyncio
async def test_invalid_download_is_rejected_without_partial_files(tmp_path, body, headers, limit, error):
    client_cls = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body, headers=headers))
    downloader = InstagramDownloader(Settings(TEMP_DIR=str(tmp_path), MAX_MEDIA_SIZE_MB=limit, RETRY_ATTEMPTS=0))
    with patch("app.downloader.httpx.AsyncClient", side_effect=lambda **kwargs: client_cls(transport=transport, **kwargs)):
        with pytest.raises(error):
            await downloader.download_to_temp(MediaItem("https://cdn.test/video.mp4", "video.mp4", "video"), "job", 1)
    assert not list(tmp_path.rglob("*.mp4"))


def test_format_fallback_prefers_complete_video_and_preserves_metadata():
    item = InstagramDownloader(Settings())._to_media_item({"title": "test", "formats": [
        {"url": "https://cdn.test/video-only", "height": 2160, "acodec": "none", "ext": "mp4"},
        {"url": "https://cdn.test/complete", "height": 720, "acodec": "aac", "ext": "mp4", "filesize": 1234, "http_headers": {"Referer": "https://instagram.com/"}},
    ]}, index=1)
    assert item.url == "https://cdn.test/complete"
    assert item.size == 1234 and item.media_type == "video"
    assert item.headers["Referer"] == "https://instagram.com/"


@pytest.mark.asyncio
async def test_album_failure_waits_for_other_uploads_to_cancel():
    running, cancelled = asyncio.Event(), asyncio.Event()

    async def fake_send(*args):
        if args[5] == 1:
            await running.wait()
            raise UnsupportedMedia("broken")
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    job = DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")
    with patch("app.worker.send_item", fake_send), patch("app.worker.build_caption", AsyncMock(return_value="caption")), patch("app.worker.notify_status_text"):
        with pytest.raises(UnsupportedMedia):
            await send_items(MagicMock(), MagicMock(), MagicMock(), Settings(), job, [MediaItem("x", "x.mp4", "video")] * 2, 2)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_final_status_is_not_overwritten_by_delayed_progress():
    from app.worker import notify_status_text, _stop_status_updates, _status_tasks

    started = asyncio.Event()

    async def delayed_text(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    job = DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")
    with patch("app.worker.get_text", delayed_text), patch("app.worker.update_status", AsyncMock()) as update:
        notify_status_text(MagicMock(), job, MagicMock(), "checking")
        await started.wait()
        await _stop_status_updates(job)
        update.assert_not_awaited()
    assert str(job.job_id) not in _status_tasks


@pytest.mark.asyncio
async def test_long_job_lease_is_refreshed_and_task_can_stop():
    from app.worker import _keep_job_alive

    refreshed = asyncio.Event()
    queue = MagicMock(touch=AsyncMock(side_effect=lambda job: refreshed.set()))
    job = DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")
    task = asyncio.create_task(_keep_job_alive(queue, job, interval=0.01))
    await asyncio.wait_for(refreshed.wait(), timeout=1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    queue.touch.assert_awaited_with(job)
