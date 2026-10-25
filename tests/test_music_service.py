import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import pytest

from app import music
from app.downloader import MediaItem, ResolveResult
from app.music import MusicBusy, MusicMatch, MusicRecognitionError, MusicService, _parse_match


def settings(tmp_path, **kwargs):
    values = dict(
        music_enabled=True, music_concurrency=2, music_timeout_seconds=60,
        music_cache_ttl_seconds=86400, music_max_cache_entries=4,
        temp_dir=str(tmp_path), max_media_size_bytes=50 * 1024 * 1024,
        max_media_size_mb=50, download_timeout_seconds=60,
        video_processing_timeout_seconds=60, ffmpeg_binary="bundled",
    )
    values.update(kwargs)
    return SimpleNamespace(**values)


def video(key="unique", **kwargs):
    values = dict(file_unique_id=key, file_id=f"file-{key}", duration=30, file_size=100)
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_parse_provider_result_filters_links_and_limits_metadata():
    data = {"matches": [{}], "track": {
        "title": "  Song  ", "subtitle": " Artist ", "key": "123",
        "url": "https://www.shazam.com.evil.test/track/123",
    }}
    assert _parse_match(data) == MusicMatch("Song", "Artist", "https://www.shazam.com/track/123", "123")
    data["track"]["url"] = "https://www.shazam.com/track/123/song?token=secret#fragment"
    assert _parse_match(data).url == "https://www.shazam.com/track/123/song"
    data["track"].pop("key")
    data["track"]["url"] = "javascript:alert(1)"
    assert _parse_match(data).url == ""
    assert _parse_match({"matches": []}) is None


@pytest.mark.parametrize("result", [None, {}, {"matches": "bad"}, {"matches": [{}]},
    {"matches": [{}], "track": {"title": "", "subtitle": "Artist"}}])
def test_malformed_provider_result_is_not_a_cached_no_match(result):
    with pytest.raises(ValueError):
        _parse_match(result)


@pytest.mark.parametrize("apple_id,expected", [("1475006475", "1475006475"), ("https://example.com", ""), ("1" * 31, "")])
def test_recognition_preserves_only_a_valid_catalog_id_for_full_duration_check(apple_id, expected):
    match = _parse_match({"matches": [{}], "track": {
        "title": "Song", "subtitle": "Artist", "key": "123", "trackadamid": apple_id,
    }})
    assert match.shazam_key == "123"
    assert match.apple_music_id == expected


@pytest.mark.asyncio
async def test_singleflight_and_cache_reuse_only_one_recognition(tmp_path):
    service = MusicService(settings(tmp_path))
    entered, release = asyncio.Event(), asyncio.Event()
    match = MusicMatch("Song", "Artist")

    async def recognize(*args):
        entered.set()
        await release.wait()
        return match

    service._recognize_video = AsyncMock(side_effect=recognize)
    first = asyncio.create_task(service.recognize(None, None, 0, video()))
    await entered.wait()
    second = asyncio.create_task(service.recognize(None, None, 0, video()))
    await asyncio.sleep(0)
    release.set()
    assert await first == await second == match
    assert await service.recognize(None, None, 0, video()) == match
    service._recognize_video.assert_awaited_once()
    await service.close()


@pytest.mark.asyncio
async def test_capacity_rejects_new_files_but_allows_same_file_waiter(tmp_path):
    service = MusicService(settings(tmp_path, music_concurrency=1))
    entered, release = asyncio.Event(), asyncio.Event()

    async def recognize(*args):
        entered.set()
        await release.wait()
        return None

    service._recognize_video = AsyncMock(side_effect=recognize)
    first = asyncio.create_task(service.recognize(None, None, 0, video()))
    await entered.wait()
    with pytest.raises(MusicBusy):
        await service.recognize(None, None, 0, video("other"))
    waiter = asyncio.create_task(service.recognize(None, None, 0, video()))
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    release.set()
    assert await first is None
    assert service._inflight == {}
    await service.close()


@pytest.mark.asyncio
async def test_failures_are_sanitized_and_can_retry(tmp_path):
    service = MusicService(settings(tmp_path))
    service._recognize_video = AsyncMock(side_effect=[
        RuntimeError("https://api.telegram.org/file/botSECRET/private"),
        MusicMatch("Song", "Artist"),
    ])
    with pytest.raises(MusicRecognitionError) as error:
        await service.recognize(None, None, 0, video())
    assert "SECRET" not in str(error.value)
    assert error.value.__suppress_context__
    assert await service.recognize(None, None, 0, video()) == MusicMatch("Song", "Artist")
    await service.close()


@pytest.mark.asyncio
async def test_no_match_cache_expires_quickly_and_cache_is_bounded(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(music, "monotonic", lambda: now[0])
    service = MusicService(settings(tmp_path, music_max_cache_entries=2))
    service._recognize_video = AsyncMock(return_value=None)
    await service.recognize(None, None, 0, video("a"))
    await service.recognize(None, None, 0, video("a"))
    service._recognize_video.assert_awaited_once()
    now[0] += 61
    await service.recognize(None, None, 0, video("a"))
    assert service._recognize_video.await_count == 2
    await service.recognize(None, None, 0, video("b"))
    await service.recognize(None, None, 0, video("c"))
    assert list(service._cache) == ["b", "c"]
    await service.close()


@pytest.mark.asyncio
async def test_telegram_download_checks_actual_bytes_and_never_contacts_instagram(tmp_path):
    downloader = SimpleNamespace(resolve=AsyncMock())
    service = MusicService(settings(tmp_path, max_media_size_bytes=4), downloader)

    async def download(*args, destination, **kwargs):
        destination.write(b"too many bytes")

    bot = SimpleNamespace(download=AsyncMock(side_effect=download))
    with pytest.raises(MusicRecognitionError, match="hajmi"):
        await service.recognize(bot, "https://instagram.com/reel/ABC/", 0, video(file_size=1))
    downloader.resolve.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []
    await service.close()


@pytest.mark.asyncio
async def test_smaller_carousel_uses_the_clicked_telegram_video_bytes(tmp_path):
    downloader = SimpleNamespace(resolve=AsyncMock())
    service = MusicService(settings(tmp_path), downloader)

    async def download(file_id, destination, **kwargs):
        assert file_id == "file-clicked-slide"
        destination.write(b"clicked-video")

    bot = SimpleNamespace(download=AsyncMock(side_effect=download))
    target = tmp_path / "source"
    await service._download_source(bot, "https://instagram.com/p/ABC/", 4, video("clicked-slide"), target)
    assert target.read_bytes() == b"clicked-video"
    downloader.resolve.assert_not_awaited()
    await service.close()


@pytest.mark.asyncio
async def test_large_video_fallback_uses_only_complete_single_reel(tmp_path, monkeypatch):
    items = [MediaItem("https://cdn.test/right.mp4", "right.mp4", "video")]
    downloader = SimpleNamespace(resolve=AsyncMock(return_value=ResolveResult(items)))
    service = MusicService(settings(tmp_path), downloader)
    seen = []

    class Reader:
        def __init__(self, item, *args):
            seen.append(item)

        async def read(self, bot):
            yield b"video"

    monkeypatch.setattr(music, "StreamingInputFile", Reader)
    target = tmp_path / "source"
    bot = SimpleNamespace(download=AsyncMock())
    await service._download_source(bot, "https://instagram.com/reel/ABC/", 0,
                                   video(file_size=21 * 1024 * 1024), target)
    assert seen == [items[0]]
    assert target.read_bytes() == b"video"
    bot.download.assert_not_awaited()
    downloader.resolve.assert_awaited_once_with("https://instagram.com/reel/ABC/", allow_story_session=False)
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,index,partial,multiple", [
    ("p", 0, False, False), ("p", 1, False, True),
    ("reel", 1, False, False), ("reel", 0, True, False),
    ("reel", 0, False, True),
])
async def test_fallback_rejects_carousels_ordinals_and_incomplete_reels(tmp_path, kind, index, partial, multiple):
    items = [MediaItem("https://cdn.test/video.mp4", "video.mp4", "video")]
    if multiple:
        items.append(MediaItem("https://cdn.test/another.mp4", "another.mp4", "video"))
    downloader = SimpleNamespace(resolve=AsyncMock(return_value=ResolveResult([
        *items,
    ], partial=partial)))
    service = MusicService(settings(tmp_path), downloader)
    with pytest.raises(MusicRecognitionError, match="20 MB"):
        await service._download_source(SimpleNamespace(), f"https://instagram.com/{kind}/ABC/", index,
                                       video(file_size=21 * 1024 * 1024), tmp_path / "source")
    if kind == "p" or index != 0:
        downloader.resolve.assert_not_awaited()
    await service.close()


@pytest.mark.asyncio
async def test_second_clip_and_temporary_cleanup_on_match_and_failure(tmp_path):
    service = MusicService(settings(tmp_path))
    seen = []

    async def download(bot, url, index, media, target):
        target.write_bytes(b"source")

    async def extract(source, target, offset):
        seen.append(offset)
        target.write_bytes(b"audio")
        return True

    service._download_source = AsyncMock(side_effect=download)
    service._extract_segment = AsyncMock(side_effect=extract)
    service._recognize_file = AsyncMock(side_effect=[None, MusicMatch("Song", "Artist")])
    assert await service.recognize(None, None, 0, video()) == MusicMatch("Song", "Artist")
    assert seen == [0, 12]
    assert list(tmp_path.iterdir()) == []
    service._recognize_file = AsyncMock(side_effect=RuntimeError("provider failed"))
    with pytest.raises(MusicRecognitionError):
        await service.recognize(None, None, 0, video("other"))
    assert list(tmp_path.iterdir()) == []
    await service.close()


@pytest.mark.asyncio
async def test_close_cancels_work_and_removes_temporary_files(tmp_path):
    service = MusicService(settings(tmp_path))
    entered = asyncio.Event()

    async def download(bot, url, index, media, target):
        target.write_bytes(b"source")
        entered.set()
        await asyncio.Event().wait()

    service._download_source = AsyncMock(side_effect=download)
    task = asyncio.create_task(service.recognize(None, None, 0, video()))
    await entered.wait()
    await service.close()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(MusicRecognitionError):
        await service.recognize(None, None, 0, video())


@pytest.mark.asyncio
async def test_real_bundled_ffmpeg_extracts_bounded_mono_pcm_segment(tmp_path):
    source, target = tmp_path / "source.wav", tmp_path / "segment.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x01\x00\x02\x00" * (8000 * 28))
    service = MusicService(settings(tmp_path))
    assert await service._extract_segment(source, target, 12)
    with wave.open(str(target), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getframerate() == 16000
        assert audio.getnframes() == 12 * 16000
    assert target.stat().st_size <= music.MAX_SEGMENT_BYTES
    await service.close()


@pytest.mark.asyncio
async def test_cancelling_extraction_kills_and_reaps_ffmpeg(tmp_path, monkeypatch):
    entered, killed = asyncio.Event(), asyncio.Event()

    class Process:
        returncode = None
        waits = 0

        async def wait(self):
            self.waits += 1
            entered.set()
            await killed.wait()
            return self.returncode

        def kill(self):
            self.returncode = -9
            killed.set()

    process = Process()
    monkeypatch.setattr(music.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(music, "audio_ffmpeg_binary", lambda settings: "ffmpeg")
    service = MusicService(settings(tmp_path))
    task = asyncio.create_task(service._extract_segment(tmp_path / "source", tmp_path / "target.wav", 0))
    await entered.wait()
    task.cancel()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert killed.is_set()
    assert process.waits == 2
    await service.close()
