import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import sys
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendAudio
from aiogram.types import FSInputFile

from app import audio, worker
from app.config import Settings
from app.downloader import InstagramDownloader, MediaItem, ResolveResult
from app.errors import MediaTooLarge, UnsupportedMedia
from app.models import DownloadJob


def test_bundled_audio_binary_wins_over_system_ffmpeg(monkeypatch, tmp_path):
    package = tmp_path / "imageio_ffmpeg"
    (package / "binaries").mkdir(parents=True)
    bundled = package / "binaries" / "bundled-ffmpeg"
    bundled.write_bytes(b"binary")
    bundled.chmod(0o755)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(
        __file__=str(package / "__init__.py"), get_ffmpeg_exe=lambda: str(bundled),
    ))
    monkeypatch.setattr(audio.shutil, "which", lambda _: "/usr/bin/ffmpeg")

    assert audio.audio_ffmpeg_binary(Settings()) == str(bundled)


@pytest.mark.parametrize("fallback", ["ffmpeg", "external-ffmpeg"])
def test_bundled_audio_binary_never_silently_falls_back_to_system(monkeypatch, tmp_path, fallback):
    external = tmp_path / fallback
    external.write_bytes(b"binary")
    external.chmod(0o755)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(
        __file__=str(tmp_path / "imageio_ffmpeg" / "__init__.py"),
        get_ffmpeg_exe=lambda: "ffmpeg" if fallback == "ffmpeg" else str(external),
    ))

    with pytest.raises(UnsupportedMedia, match="Bundled audio vositasi topilmadi"):
        audio.audio_ffmpeg_binary(Settings())


def test_explicit_audio_binary_path_still_works(monkeypatch):
    monkeypatch.setattr(audio.shutil, "which", lambda value: "/custom/ffmpeg" if value == "/custom/ffmpeg" else None)

    assert audio.audio_ffmpeg_binary(Settings(FFMPEG_BINARY="/custom/ffmpeg")) == "/custom/ffmpeg"


def job():
    return DownloadJob.create(
        user_id=1, chat_id=2, status_message_id=3,
        source_url="https://instagram.com/reel/Audio/", audio_only=True,
    )


def video():
    return MediaItem("https://cdn.test/video.mp4", "video.mp4", "video", has_audio=True)


@pytest.fixture
def delivery(monkeypatch, tmp_path):
    bot = MagicMock(send_audio=AsyncMock(), send_video=AsyncMock(), send_photo=AsyncMock(),
                    delete_message=AsyncMock(), edit_message_text=AsyncMock())
    settings = Settings(TEMP_DIR=str(tmp_path))
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value='<a href="source">Manba</a>\nCustom caption'))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())

    async def prepare(bot, client, item, settings, directory, index):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"audio-{index}.mp3"
        path.write_bytes(b"audio-only")
        return path

    monkeypatch.setattr(worker, "prepare_audio", AsyncMock(side_effect=prepare))
    return bot, settings, job()


@pytest.mark.asyncio
async def test_audio_job_bypasses_video_cache_and_never_sends_video(delivery, monkeypatch):
    bot, settings, request = delivery
    pool = MagicMock()
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock())
    downloader = MagicMock(resolve=AsyncMock(return_value=ResolveResult(items=[video()])), cleanup=AsyncMock())
    cached = AsyncMock(return_value=None)
    store = AsyncMock()
    history = AsyncMock()
    monkeypatch.setattr(worker, "load_cached_media", cached)
    monkeypatch.setattr(worker, "store_cached_media", store)
    monkeypatch.setattr(worker, "record_download_if_watched", history)

    await worker.process_job(bot, pool, queue, MagicMock(), downloader, settings, request)

    cached.assert_awaited_once()
    assert cached.await_args.kwargs["variant"].startswith("audio:m4a-copy-mp3-v2:")
    store.assert_not_awaited()
    bot.send_audio.assert_awaited_once()
    assert isinstance(bot.send_audio.await_args.kwargs["audio"], FSInputFile)
    assert bot.send_audio.await_args.kwargs["caption"] == '<a href="source">Manba</a>\nCustom caption'
    bot.send_video.assert_not_awaited()
    bot.send_photo.assert_not_awaited()
    assert history.await_args.args[3:6] == ("audio", 1, "completed")
    queue.acknowledge.assert_awaited_once_with(request)
    bot.delete_message.assert_awaited_once_with(chat_id=2, message_id=3)
    assert not list(Path(settings.temp_dir).rglob("*.mp3"))


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected_cache", [False, True])
async def test_confirmed_single_audio_is_cached_and_rejected_id_is_replaced(delivery, monkeypatch, rejected_cache):
    from app.media_cache import CachedTelegramMedia
    bot, settings, request = delivery
    sent = SimpleNamespace(audio=SimpleNamespace(file_id="confirmed-new-mp3"))
    if rejected_cache:
        bot.send_audio.side_effect = [TelegramBadRequest(method=SendAudio(chat_id=2, audio="old"), message="wrong file id"), sent]
    else:
        bot.send_audio.return_value = sent
    monkeypatch.setattr(worker, "bot_audio_cover", AsyncMock(return_value=b"bot-avatar"))
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=CachedTelegramMedia("old", "audio") if rejected_cache else None))
    store, invalidate = AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "store_cached_media", store)
    monkeypatch.setattr(worker, "invalidate_cached_media", invalidate)
    monkeypatch.setattr(worker, "record_download_if_watched", AsyncMock())
    downloader = MagicMock(resolve=AsyncMock(return_value=ResolveResult(items=[video()])), cleanup=AsyncMock())
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock())
    await worker.process_job(bot, MagicMock(), queue, MagicMock(), downloader, settings, request)
    assert store.await_args.args[2] == CachedTelegramMedia("confirmed-new-mp3", "audio")
    variant = store.await_args.kwargs["variant"]
    assert variant.startswith("audio:m4a-copy-mp3-v2:")
    assert invalidate.await_count == int(rejected_cache)
    if rejected_cache:
        assert invalidate.await_args.kwargs["variant"] == variant


@pytest.mark.asyncio
async def test_audio_carousel_skips_photos_and_preserves_caption(delivery):
    bot, settings, request = delivery
    items = [MediaItem("https://cdn.test/image.jpg", "image.jpg", "photo"), video(), video()]
    count = await worker.send_audio_items(bot, MagicMock(), settings, request, items)
    assert count == bot.send_audio.await_count == 2
    assert [call.kwargs["caption"] for call in bot.send_audio.await_args_list] == [
        '<a href="source">Manba</a>\nCustom caption • 1/2',
        '<a href="source">Manba</a>\nCustom caption • 2/2',
    ]
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("items", [[], [MediaItem("url", "image.jpg", "photo")], [
    MediaItem("url", "silent.mp4", "video", has_audio=False),
]])
async def test_no_audio_never_falls_back_to_media(delivery, items):
    bot, settings, request = delivery
    with pytest.raises(UnsupportedMedia, match="ovozli video topilmadi"):
        await worker.send_audio_items(bot, MagicMock(), settings, request, items)
    bot.send_audio.assert_not_awaited()
    bot.send_video.assert_not_awaited()
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
async def test_uncertain_audio_upload_is_not_retried_and_removes_temp(delivery):
    bot, settings, request = delivery
    bot.send_audio.side_effect = TelegramNetworkError(method=SendAudio(chat_id=2, audio="file"), message="lost response")
    with pytest.raises(UnsupportedMedia, match="tasdiqlanmadi"):
        await worker.send_audio_items(bot, MagicMock(), settings, request, [video()])
    assert bot.send_audio.await_count == 1
    assert not list(Path(settings.temp_dir).rglob("*.mp3"))


def run_tool(*args):
    return subprocess.run(args, capture_output=True, check=True, timeout=20,
                          **({"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {})).stdout


@pytest.mark.asyncio
async def test_bundled_binary_extracts_playable_mp3_without_system_tools(tmp_path, monkeypatch):
    monkeypatch.delenv("IMAGEIO_FFMPEG_EXE", raising=False)
    settings = Settings(FFMPEG_BINARY="bundled")
    binary = audio.audio_ffmpeg_binary(settings)
    monkeypatch.setenv("PATH", "")
    source = tmp_path / "fixture.mp4"
    target = tmp_path / "bundled.mp3"
    decoded = tmp_path / "decoded.wav"
    run_tool(binary, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "0.6",
             "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(source))
    await audio.extract_audio(source, target, settings)
    run_tool(binary, "-v", "error", "-i", str(target), "-map", "0:a:0", "-c:a", "pcm_s16le", str(decoded))
    with wave.open(str(decoded), "rb") as stream:
        assert stream.getnframes() / stream.getframerate() >= 0.5
        assert stream.getnchannels() == 1
        assert any(stream.readframes(stream.getnframes()))
    # Mapping a nonexistent video stream must fail, even without ffprobe.
    with pytest.raises(subprocess.CalledProcessError):
        run_tool(binary, "-v", "error", "-i", str(target), "-map", "0:v:0", "-f", "null", "-")


@pytest.fixture
def source_video(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("Local FFmpeg/ffprobe required for generated-fixture audio validation")
    source = tmp_path / "fixture.mp4"
    run_tool(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "0.6",
             "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(source))
    return source, ffprobe


@pytest.mark.asyncio
async def test_real_mp3_has_audio_and_zero_video_tracks(tmp_path, source_video):
    source, ffprobe = source_video
    target = tmp_path / "actual.mp3"
    await audio.extract_audio(source, target, Settings(FFMPEG_BINARY="ffmpeg"))
    metadata = json.loads(run_tool(ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(target)))
    assert [stream["codec_type"] for stream in metadata["streams"]] == ["audio"]
    assert metadata["streams"][0]["codec_name"] == "mp3"
    assert float(metadata["format"]["duration"]) >= 0.5


@pytest.mark.asyncio
async def test_real_download_extract_upload_caption_and_cleanup(tmp_path, source_video, monkeypatch):
    source, ffprobe = source_video
    data = source.read_bytes()
    real_client = httpx.AsyncClient

    def client(**kwargs):
        return real_client(**kwargs, transport=httpx.MockTransport(lambda request: httpx.Response(
            200, stream=httpx.ByteStream(data), headers={"content-type": "video/mp4"},
        )))

    monkeypatch.setattr(worker.httpx, "AsyncClient", client)
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="Manba\nCustom caption"))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    request = job()
    # This fixture deliberately exercises the locally installed system tool;
    # production defaults to the bundled imageio-ffmpeg executable.
    settings = Settings(TEMP_DIR=str(tmp_path / "temp"), FFMPEG_BINARY="ffmpeg")
    bot = MagicMock(send_video=AsyncMock())
    payloads = []

    async def send_audio(**kwargs):
        payload = b"".join([chunk async for chunk in kwargs["audio"].read(bot)])
        delivered = tmp_path / "telegram-payload.mp3"
        delivered.write_bytes(payload)
        metadata = json.loads(run_tool(ffprobe, "-v", "error", "-show_streams", "-of", "json", str(delivered)))
        assert [stream["codec_type"] for stream in metadata["streams"]] == ["audio"]
        assert kwargs["caption"] == "Manba\nCustom caption"
        payloads.append(payload)

    bot.send_audio = AsyncMock(side_effect=send_audio)
    assert await worker.send_audio_items(bot, MagicMock(), settings, request, [video()]) == 1
    assert len(payloads) == 1 and payloads[0]
    bot.send_video.assert_not_awaited()
    await InstagramDownloader(settings).cleanup(str(request.job_id))
    assert not (Path(settings.temp_dir) / str(request.job_id)).exists()


@pytest.mark.asyncio
async def test_source_size_guard_runs_before_extraction(tmp_path, monkeypatch):
    extract = AsyncMock()
    monkeypatch.setattr(audio, "extract_audio", extract)
    settings = Settings(MAX_MEDIA_SIZE_MB=1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-length": str(2 * 1024 * 1024)},
    ))) as client:
        with pytest.raises(MediaTooLarge):
            await audio.prepare_audio(MagicMock(), client, video(), settings, tmp_path, 1)
    extract.assert_not_awaited()
    assert not (tmp_path / "source-1.media").exists()


@pytest.mark.asyncio
async def test_extraction_cancellation_kills_and_waits_for_process(tmp_path, monkeypatch):
    waiting = asyncio.Event()
    killed = False

    async def wait():
        nonlocal killed
        if not killed:
            waiting.set()
            await asyncio.Event().wait()
        return 1

    process = MagicMock(returncode=None, wait=AsyncMock(side_effect=wait))

    def kill():
        nonlocal killed
        killed = True
        process.returncode = 1

    process.kill.side_effect = kill
    monkeypatch.setattr(audio, "audio_ffmpeg_binary", lambda settings: "ffmpeg")
    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    task = asyncio.create_task(audio.extract_audio(tmp_path / "source", tmp_path / "target", Settings()))
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    process.kill.assert_called_once()
    assert process.wait.await_count == 2
