import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendAudio

from app import audio, full_music, post_audio
from app.audio_cache import AudioResultCache
from app.config import Settings
from app.full_music import FullMusicService
from app.music import MusicMatch, MusicService
from app.post_audio import PostAudioService


def pool_with_rows():
    rows = {}
    conn = MagicMock()

    async def fetchrow(query, key, max_age):
        return rows.get(key)

    async def execute(query, key, *args):
        if query.startswith("DELETE"):
            if not args or (key in rows and json.loads(rows[key]["payload"]).get("file_id") == args[0]):
                rows.pop(key, None)
        else:
            payload, ttl = args
            rows[key] = {"payload": payload, "remaining": ttl, "age": 0}

    conn.fetchrow = AsyncMock(side_effect=fetchrow)
    conn.execute = AsyncMock(side_effect=execute)
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool, conn, rows


def sender(bot_id=123):
    return SimpleNamespace(id=bot_id, me=AsyncMock(return_value=SimpleNamespace(username="media_bot")),
        send_audio=AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id=f"ready-{bot_id}"))))


def video():
    return SimpleNamespace(file_id="video", file_unique_id="unique", duration=90, file_size=100)


def match():
    return MusicMatch("Song", "Artist", url="https://www.shazam.com/track/123", shazam_key="123", duration_seconds=180)


@pytest.mark.asyncio
async def test_recognition_reads_only_a_prefix_when_first_sample_is_decodable(tmp_path):
    settings = Settings(TEMP_DIR=str(tmp_path))
    binary = audio.audio_ffmpeg_binary(settings)
    source = tmp_path / "fixture.mp4"
    options = {"capture_output": True, "check": True, "timeout": 20}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run([binary, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "30",
        "-c:v", "libx264", "-threads", "1", "-c:a", "aac", "-movflags", "+faststart", str(source)], **options)
    # Valid fast-start MP4 followed by a large free box; only the first
    # sample is needed for recognition, regardless of the trailing bytes.
    data = source.read_bytes() + (8 * 1024 * 1024).to_bytes(4, "big") + b"free" + b"\0" * (8 * 1024 * 1024 - 8)
    received = [0]
    closed = asyncio.Event()

    async def stream(*args, chunk_size=65536, **kwargs):
        try:
            for offset in range(0, len(data), chunk_size):
                chunk = data[offset:offset + chunk_size]
                received[0] += len(chunk)
                yield chunk
        finally:
            closed.set()

    bot = sender()
    bot.token = "PRIVATE_TOKEN"
    bot.get_file = AsyncMock(return_value=SimpleNamespace(file_path="videos/fixture.mp4"))
    bot.session = SimpleNamespace(api=SimpleNamespace(is_local=False,
        file_url=lambda token, path: "https://api.telegram.org/file/bot" + token + "/" + path), stream_content=stream)
    metadata = video()
    metadata.file_size, metadata.duration = len(data), 90
    service = MusicService(settings)
    service._download_source = AsyncMock(side_effect=AssertionError("must not download full source"))
    service._recognize_file = AsyncMock(return_value=match())
    assert await service.recognize(bot, None, 0, metadata) == match()
    assert 0 < received[0] < len(data) // 2
    assert closed.is_set()
    service._download_source.assert_not_awaited()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["fixture.mp4"]
    await service.close()


@pytest.mark.asyncio
async def test_unreadable_prefix_closes_stream_and_uses_complete_download(tmp_path, caplog):
    settings = Settings(TEMP_DIR=str(tmp_path))
    service = MusicService(settings)
    closed = asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            yield b"not a decodable MP4 prefix"
        finally:
            closed.set()

    bot = sender()
    bot.token = "SECRET_PREFIX_TOKEN"
    bot.get_file = AsyncMock(return_value=SimpleNamespace(file_path="video.mp4"))
    bot.session = SimpleNamespace(api=SimpleNamespace(is_local=False, file_url=lambda *args: "PRIVATE_URL"),
                                  stream_content=stream)
    metadata = video()
    metadata.file_size = 10 * 1024 * 1024

    async def download(bot, source_url, index, video, target):
        target.write_bytes(b"complete fixture")

    extract = service._extract_segment

    async def segment(source, target, offset):
        if target.name == "prefix.wav":
            return await extract(source, target, offset)
        target.write_bytes(b"sample fixture")
        return True

    service._extract_segment = AsyncMock(side_effect=segment)
    service._download_source = AsyncMock(side_effect=download)
    service._recognize_file = AsyncMock(return_value=match())
    assert await service.recognize(bot, None, 0, metadata) == match()
    service._download_source.assert_awaited_once()
    assert closed.is_set() and not list(tmp_path.iterdir())
    assert "SECRET_PREFIX_TOKEN" not in caplog.text and "PRIVATE_URL" not in caplog.text
    await service.close()


@pytest.mark.asyncio
async def test_post_audio_restart_reuses_confirmed_file_and_does_not_cache_ambiguous_upload(tmp_path, monkeypatch):
    pool, _, rows = pool_with_rows()
    settings = Settings(TEMP_DIR=str(tmp_path))
    recognizer = SimpleNamespace(downloader=None)

    async def download(bot, url, index, metadata, target):
        target.write_bytes(b"source")

    async def prepare(source, directory, settings):
        target = directory / "ready.m4a"
        target.write_bytes(b"ready")
        return target

    monkeypatch.setattr(post_audio, "prepare_audio_file", prepare)
    first = PostAudioService(settings, recognizer, pool=pool)
    first._reader._download_source = AsyncMock(side_effect=download)
    bot = sender()
    await first.send(bot, "https://instagram.com/reel/A/", 0, video(), 1, 10)
    await first.close()
    second = PostAudioService(settings, recognizer, pool=pool)
    second._reader._download_source = AsyncMock(side_effect=download)
    await second.send(bot, "https://instagram.com/reel/A/", 0, video(), 2, 20, caption="new caption")
    assert bot.send_audio.await_args.kwargs["audio"] == "ready-123"
    assert bot.send_audio.await_args.kwargs["caption"] == "new caption"
    second._reader._download_source.assert_not_awaited()
    # A definitive rejected ID permits rebuilding exactly once.
    bot.send_audio.side_effect = [TelegramBadRequest(method=SendAudio(chat_id=3, audio="old"), message="wrong file id"),
        SimpleNamespace(audio=SimpleNamespace(file_id="replacement"))]
    await second.send(bot, "https://instagram.com/reel/A/", 0, video(), 3, 30)
    second._reader._download_source.assert_awaited_once()
    assert json.loads(next(iter(rows.values()))["payload"])["file_id"] == "replacement"
    second._reader._download_source.reset_mock()
    bot.send_audio.side_effect = TelegramNetworkError(method=SendAudio(chat_id=4, audio="replacement"),
                                                      message="ambiguous outcome")
    with pytest.raises(post_audio.PostAudioError, match="tasdiqlanmadi"):
        await second.send(bot, "https://instagram.com/reel/A/", 0, video(), 4, 40)
    second._reader._download_source.assert_not_awaited()
    assert json.loads(next(iter(rows.values()))["payload"])["file_id"] == "replacement"
    await second.close()


@pytest.mark.asyncio
async def test_non_m4a_codec_falls_back_to_playable_mp3(tmp_path):
    settings = Settings(TEMP_DIR=str(tmp_path))
    binary = audio.audio_ffmpeg_binary(settings)
    source = tmp_path / "opus.webm"
    options = {"capture_output": True, "check": True, "timeout": 20}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run([binary, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-c:a", "libopus", str(source)], **options)
    target = await audio.prepare_audio_file(source, tmp_path, settings)
    assert target.suffix == ".mp3" and not (tmp_path / "audio.m4a").exists()
    subprocess.run([binary, "-v", "error", "-xerror", "-i", str(target), "-map", "0:a:0", "-f", "null", "-"], **options)


@pytest.mark.asyncio
async def test_copy_path_does_not_deliver_an_intact_container_with_corrupt_aac_packets(tmp_path):
    from app.errors import UnsupportedMedia
    settings = Settings(TEMP_DIR=str(tmp_path))
    binary = audio.audio_ffmpeg_binary(settings)
    source = tmp_path / "corrupt.mp4"
    options = {"capture_output": True, "check": True, "timeout": 20}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run([binary, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "3", "-c:a", "aac", "-movflags", "+faststart", str(source)], **options)
    data = source.read_bytes()
    # Leave early packets intact so demuxer probing can still succeed.
    start = (data.index(b"mdat") + 4 + len(data)) // 2
    source.write_bytes(data[:start] + b"\xff" * (len(data) - start))
    with pytest.raises(UnsupportedMedia):
        await audio.prepare_audio_file(source, tmp_path, settings)
    assert not (tmp_path / "audio.m4a").exists() and not (tmp_path / "audio.mp3").exists()


@pytest.mark.asyncio
async def test_oversized_copy_never_encodes_another_file(tmp_path, monkeypatch):
    from app.errors import MediaTooLarge
    settings = Settings(MAX_MEDIA_SIZE_MB=1)
    monkeypatch.setattr(audio, "_extract", AsyncMock(side_effect=MediaTooLarge("too large")))
    encode = AsyncMock()
    monkeypatch.setattr(audio, "extract_audio", encode)
    with pytest.raises(MediaTooLarge):
        await audio.prepare_audio_file(tmp_path / "source", tmp_path, settings)
    encode.assert_not_awaited()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_full_song_survives_service_restart_without_youtube_or_fingerprints(tmp_path):
    pool, _, _ = pool_with_rows()
    settings = Settings(TEMP_DIR=str(tmp_path))
    first = FullMusicService(settings, None, pool=pool)

    async def prepare(expected, directory, **metadata):
        target = directory / "verified.m4a"
        target.write_bytes(b"verified")
        return target, 180, "AAAAAAAAAAA"

    first._prepare_audio = AsyncMock(side_effect=prepare)
    bot = sender()
    await first.send(bot, match(), 1, 10)
    await first.close()
    second = FullMusicService(settings, None, pool=pool)
    second._prepare_audio = AsyncMock(side_effect=AssertionError("must use Telegram cache"))
    await second.send(bot, match(), 2, 20)
    assert bot.send_audio.await_args.kwargs["audio"] == "ready-123"
    assert bot.send_audio.await_args.kwargs["chat_id"] == 2
    assert "thumbnail" not in bot.send_audio.await_args.kwargs
    second._prepare_audio.assert_not_awaited()
    assert not list(tmp_path.iterdir())
    await second.close()


@pytest.mark.asyncio
async def test_recognition_survives_restart_without_downloading_source(tmp_path):
    pool, _, _ = pool_with_rows()
    settings = Settings(TEMP_DIR=str(tmp_path))
    first = MusicService(settings, pool=pool)
    first._recognize_video = AsyncMock(return_value=match())
    bot = sender()
    assert await first.recognize(bot, None, 0, video()) == match()
    await first.close()
    second = MusicService(settings, pool=pool)
    second._recognize_video = AsyncMock(side_effect=AssertionError("must use recognition cache"))
    assert await second.recognize(bot, None, 0, video()) == match()
    second._recognize_video.assert_not_awaited()
    await second.close()


@pytest.mark.asyncio
async def test_post_audio_identical_requests_prepare_once_and_send_each_caption(tmp_path, monkeypatch):
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(downloader=None))
    entered, release = asyncio.Event(), asyncio.Event()

    async def download(bot, url, index, metadata, target):
        target.write_bytes(b"source")
        entered.set()
        await release.wait()

    async def prepare(source, directory, settings, **kwargs):
        target = directory / "ready.m4a"
        target.write_bytes(b"ready")
        return target

    service._reader._download_source = AsyncMock(side_effect=download)
    monkeypatch.setattr(post_audio, "prepare_audio_file", AsyncMock(side_effect=prepare))
    bot = sender()
    first = asyncio.create_task(service.send(bot, "https://instagram.com/reel/A/", 0, video(), 1, 10, caption="first"))
    await entered.wait()
    second = asyncio.create_task(service.send(bot, "https://instagram.com/reel/B/", 0, video(), 2, 20, caption="second"))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, second)
    service._reader._download_source.assert_awaited_once()
    calls = [call.kwargs for call in bot.send_audio.await_args_list]
    assert [(call["chat_id"], call["caption"]) for call in calls] == [(1, "first"), (2, "second")]
    assert calls[0]["audio"].filename.endswith(".m4a")
    assert calls[1]["audio"] == "ready-123"
    await service.close()


@pytest.mark.asyncio
async def test_cancelling_one_post_waiter_preserves_another_users_shared_preparation(tmp_path, monkeypatch):
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(downloader=None))
    entered, release = asyncio.Event(), asyncio.Event()

    async def download(bot, url, index, metadata, target):
        entered.set()
        await release.wait()
        target.write_bytes(b"source")

    async def prepare(source, directory, settings):
        target = directory / "audio.m4a"
        target.write_bytes(b"ready")
        return target

    service._reader._download_source = AsyncMock(side_effect=download)
    monkeypatch.setattr(post_audio, "prepare_audio_file", prepare)
    bot = sender()
    first = asyncio.create_task(service.send(bot, "https://instagram.com/reel/A/", 0, video(), 1, 10))
    await entered.wait()
    second = asyncio.create_task(service.send(bot, "https://instagram.com/reel/A/", 0, video(), 2, 20))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    release.set()
    await second
    service._reader._download_source.assert_awaited_once()
    assert bot.send_audio.await_args.kwargs["chat_id"] == 2
    assert not service._inflight and not service._waiters and not list(tmp_path.iterdir())
    await service.close()


@pytest.mark.asyncio
async def test_prefix_cancellation_closes_response_and_cleans_partial_file(tmp_path):
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    entered, closed = asyncio.Event(), asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            yield b"partial"
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    bot = sender()
    bot.token = "SECRET_TOKEN"
    bot.get_file = AsyncMock(return_value=SimpleNamespace(file_path="video.mp4"))
    bot.session = SimpleNamespace(api=SimpleNamespace(is_local=False, file_url=lambda *args: "PRIVATE_URL"),
                                  stream_content=stream)
    metadata = video()
    metadata.file_size = 10 * 1024 * 1024
    task = asyncio.create_task(service._prepare_prefix_sample(bot, metadata, tmp_path / "source", tmp_path / "sample.wav"))
    await entered.wait()
    task.cancel()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert closed.is_set() and not (tmp_path / "source").exists()
    await service.close()


@pytest.mark.asyncio
async def test_m4a_fast_path_preserves_packets_and_strips_source_tags(tmp_path, monkeypatch):
    settings = Settings(TEMP_DIR=str(tmp_path))
    binary = audio.audio_ffmpeg_binary(settings)
    source = tmp_path / "source.mp4"
    options = {"capture_output": True, "check": True, "timeout": 20}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run([binary, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "2", "-c:a", "aac", "-metadata", "artist=private-source", str(source)], **options)
    encode = AsyncMock(side_effect=AssertionError("AAC must not be encoded again"))
    monkeypatch.setattr(audio, "extract_audio", encode)
    target = await audio.prepare_audio_file(source, tmp_path, settings)
    assert target.suffix == ".m4a"

    def packets(path):
        return subprocess.run([binary, "-v", "error", "-i", str(path), "-map", "0:a:0", "-c:a", "copy",
            "-f", "hash", "-hash", "sha256", "-"], **options).stdout

    assert packets(source) == packets(target)
    tags = subprocess.run([binary, "-v", "error", "-i", str(target), "-f", "ffmetadata", "-"], **options).stdout
    assert b"private-source" not in tags
    encode.assert_not_awaited()


@pytest.mark.asyncio
async def test_cache_scopes_and_ttl_are_not_extended_or_shared_between_bots():
    pool, conn, rows = pool_with_rows()
    cache = AudioResultCache(pool, "full:v1")
    await cache.store((123, "track"), {"file_id": "private-id"}, 100)
    assert await cache.load((456, "track"), 100) is None
    assert "private-id" not in conn.execute.await_args.args[1]
    row = next(iter(rows.values()))
    row.update(remaining=10, age=90)
    payload, remaining = await cache.load((123, "track"), 100)
    assert payload == {"file_id": "private-id"} and 0 < remaining <= 10
    assert await cache.load((123, "track"), 60) is None
    row["remaining"] = -1
    assert await cache.load((123, "track"), 100) is None


@pytest.mark.asyncio
async def test_stale_database_invalidation_preserves_a_replacement_file_id():
    pool, _, _ = pool_with_rows()
    cache = AudioResultCache(pool, "full:v1")
    await cache.store((123, "track"), {"file_id": "new"}, 60)
    await cache.invalidate((123, "track"), file_id="old")
    assert (await cache.load((123, "track"), 60))[0] == {"file_id": "new"}
    await cache.invalidate((123, "track"), file_id="new")
    assert await cache.load((123, "track"), 60) is None


@pytest.mark.asyncio
async def test_cache_database_failure_is_bounded_and_logs_no_secrets(monkeypatch, caplog):
    from app import audio_cache
    pool, conn, _ = pool_with_rows()
    monkeypatch.setattr(audio_cache, "CACHE_TIMEOUT_SECONDS", .01)

    async def blocked(*args):
        await asyncio.Event().wait()

    conn.fetchrow.side_effect = blocked
    assert await AudioResultCache(pool, "full:v1").load((123, "secret"), 60) is None
    conn.execute.side_effect = RuntimeError("TOKEN_AND_PRIVATE_SOURCE_URL")
    await AudioResultCache(pool, "full:v1").store((123, "secret"), {"file_id": "private-id"}, 60)
    assert "TOKEN_AND_PRIVATE_SOURCE_URL" not in caplog.text
    assert "private-id" not in caplog.text
