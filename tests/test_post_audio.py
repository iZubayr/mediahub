import asyncio
from datetime import datetime, timezone
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import wave

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User, Video

from app import bot as bot_module, post_audio
from app.config import Settings
from app.audio import audio_ffmpeg_binary
from app.full_music import FullMusicBusy, FullMusicService
from app.music import MusicBusy, MusicMatch, MusicService
from app.music_ui import music_markup
from app.post_audio import PostAudioService


def video():
    return Video(file_id="source", file_unique_id="source-unique", width=640, height=360, duration=90, file_size=100)


@pytest.mark.asyncio
async def test_post_audio_upload_cache_cleanup_and_independent_slot(tmp_path, monkeypatch):
    slots = asyncio.Semaphore(1)
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(_work_slots=slots, downloader=None))

    async def download(bot, url, index, metadata, target):
        target.write_bytes(b"source")

    async def extract(source, directory, settings):
        assert service._slots.locked() and not slots.locked()
        target = directory / "audio.mp3"
        target.write_bytes(b"prepared MP3")
        return target

    service._reader._download_source = AsyncMock(side_effect=download)
    prepare = AsyncMock(side_effect=extract)
    monkeypatch.setattr(post_audio, "prepare_audio_file", prepare)
    cover = AsyncMock(return_value=b"\xff\xd8small-bot-avatar")
    monkeypatch.setattr(post_audio, "bot_audio_cover", cover)
    sender = SimpleNamespace(id=999, me=AsyncMock(return_value=SimpleNamespace(username="current_media_bot")),
        send_audio=AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="confirmed"))))
    caption = '<a href="https://instagram.com/reel/AAA/">Manba</a>\nAdmin caption'
    await service.send(sender, "https://instagram.com/reel/AAA/", 0, video(), 777, 20, caption=caption)
    first = sender.send_audio.await_args.kwargs
    assert "reply_parameters" not in first and "reply_to_message_id" not in first
    assert first["title"] == "@current_media_bot"
    assert first["performer"] is None
    assert first["audio"].filename == "@current_media_bot.mp3"
    assert first["caption"] == caption
    assert first["thumbnail"].data == b"\xff\xd8small-bot-avatar"
    assert first["thumbnail"].filename == "bot-avatar.jpg"
    assert not Path(first["audio"].path).exists()
    assert not slots.locked()
    assert not list(tmp_path.rglob("*.mp3"))
    await service.send(sender, "https://instagram.com/reel/AAA/", 0, video(), 888, 21, caption=caption)
    assert sender.send_audio.await_args.kwargs["audio"] == "confirmed"
    assert "reply_parameters" not in sender.send_audio.await_args.kwargs
    assert "thumbnail" not in sender.send_audio.await_args.kwargs
    assert sender.send_audio.await_args.kwargs["title"] == "@current_media_bot"
    assert sender.send_audio.await_args.kwargs["performer"] is None
    assert sender.send_audio.await_args.kwargs["caption"] == caption
    cover.assert_awaited_once_with(sender)
    prepare.assert_awaited_once()
    await service.close()


@pytest.mark.asyncio
async def test_extracted_mp3_does_not_retain_source_title_or_artist_tags(tmp_path):
    settings = Settings(TEMP_DIR=str(tmp_path))
    binary = audio_ffmpeg_binary(settings)
    source, tagged, target = tmp_path / "source.wav", tmp_path / "tagged.wav", tmp_path / "audio.mp3"
    with wave.open(str(source), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x01\x00" * 8000)
    subprocess.run([binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-metadata", "title=@source_bot", "-metadata", "artist=@source_bot", str(tagged)],
        check=True, capture_output=True, timeout=15)
    await post_audio.extract_audio(tagged, target, settings)
    result = subprocess.run([binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(target),
        "-f", "ffmetadata", "-"], check=True, capture_output=True, timeout=15)
    metadata = result.stdout.decode("utf-8").casefold()
    assert "@source_bot" not in metadata
    assert "artist=" not in metadata
    assert "title=" not in metadata


@pytest.mark.asyncio
async def test_optional_bot_identity_or_avatar_failure_does_not_block_audio(tmp_path, monkeypatch):
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(downloader=None))

    async def download(bot, url, index, metadata, target):
        target.write_bytes(b"source")

    async def extract(source, directory, settings):
        target = directory / "audio.mp3"
        target.write_bytes(b"prepared MP3")
        return target

    service._reader._download_source = AsyncMock(side_effect=download)
    monkeypatch.setattr(post_audio, "prepare_audio_file", extract)
    monkeypatch.setattr(post_audio, "bot_audio_cover", AsyncMock(side_effect=RuntimeError("avatar unavailable")))
    sender = SimpleNamespace(id=999, me=AsyncMock(side_effect=RuntimeError("Telegram unavailable")),
        send_audio=AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="confirmed"))))
    await service.send(sender, "https://instagram.com/reel/AAA/", 0, video(), 777, 20)
    sent = sender.send_audio.await_args.kwargs
    assert sent["thumbnail"] is None
    assert sent["performer"] is None
    assert sent["title"] == "Video audiosi"
    assert sent["audio"].filename == "video-audio.mp3"
    assert not list(tmp_path.iterdir())
    await service.close()


@pytest.mark.asyncio
async def test_cancelled_post_extraction_cleans_files_and_releases_slot(tmp_path):
    slots, entered = asyncio.Semaphore(1), asyncio.Event()
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(_work_slots=slots, downloader=None))

    async def download(bot, url, index, metadata, target):
        target.write_bytes(b"partial")
        entered.set()
        await asyncio.Event().wait()

    service._reader._download_source = download
    task = asyncio.create_task(service.send(SimpleNamespace(id=999), "https://instagram.com/reel/AAA/", 0, video(), 777, 20))
    await entered.wait()
    task.cancel()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert not slots.locked()
    assert not list(tmp_path.iterdir())
    await service.close()


@pytest.mark.asyncio
async def test_recognition_and_full_download_wait_for_a_held_shared_work_slot(tmp_path):
    settings = Settings(TEMP_DIR=str(tmp_path))
    recognition = MusicService(settings)
    full = FullMusicService(settings, recognition)
    recognition._recognize_video = AsyncMock()
    full._prepare_audio = AsyncMock()
    async with recognition._work_slots:
        tasks = [asyncio.create_task(recognition.recognize(None, None, 0, video())),
                 asyncio.create_task(full.send(SimpleNamespace(id=999),
                     MusicMatch("Song", "Artist", shazam_key="123"), 777, 20))]
        await asyncio.sleep(0.02)
        assert all(not task.done() for task in tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await full.close()
        await recognition.close()
    recognition._recognize_video.assert_not_awaited()
    full._prepare_audio.assert_not_awaited()


@pytest.mark.asyncio
async def test_high_memory_metrics_do_not_reject_any_audio_preparation(tmp_path, monkeypatch):
    from app import audio_resources
    monkeypatch.setattr(audio_resources, "_cgroup_budget", lambda: (256 * 1024**2, 300 * 1024**2))
    recognition = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    result = MusicMatch("Song", "Artist", shazam_key="123")
    recognition._recognize_video = AsyncMock(return_value=result)
    full = FullMusicService(recognition.settings, recognition)
    post = PostAudioService(recognition.settings, recognition)

    async def prepare(source, directory, *args, **kwargs):
        target = directory / "audio.m4a"
        target.write_bytes(b"prepared audio")
        return target

    async def prepare_full(match, directory, **kwargs):
        return await prepare(match, directory), 205, "sMcWOaJFuw0"

    full._prepare_audio = AsyncMock(side_effect=prepare_full)
    post._reader._download_source = AsyncMock()
    monkeypatch.setattr(post_audio, "prepare_audio_file", prepare)
    sender = SimpleNamespace(id=999, send_audio=AsyncMock(
        return_value=SimpleNamespace(audio=SimpleNamespace(file_id="confirmed"))))
    try:
        assert await recognition.recognize(sender, None, 0, video()) == result
        await full.send(sender, result, 777, 20)
        await post.send(sender, "https://instagram.com/reel/AAA/", 0, video(), 777, 20)
        recognition._recognize_video.assert_awaited_once()
        full._prepare_audio.assert_awaited_once()
        post._reader._download_source.assert_awaited_once()
        assert sender.send_audio.await_count == 2
    finally:
        await post.close()
        await full.close()
        await recognition.close()


def message(user_id=777, *, has_video=True, keyboard=True):
    return Message(message_id=10, date=datetime.now(timezone.utc), chat=Chat(id=user_id, type="private"),
        from_user=User(id=999, is_bot=True, first_name="Bot"), video=video() if has_video else None,
        reply_markup=music_markup("https://instagram.com/reel/AAA/", music_enabled=False) if keyboard else None)


@pytest.fixture
def dispatcher(monkeypatch):
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    service = SimpleNamespace(send=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(bot_module, "PostAudioService", lambda *args: service)
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value.fetch = AsyncMock(return_value=[])
    dispatch = bot_module.create_dispatcher(Settings(MUSIC_ENABLED=False), pool)
    sender = AsyncMock()
    sender.id = 999
    sender.send_message.return_value = message()
    return dispatch, sender, service


async def feed(dispatch, sender, *, user_id=777, card=None, data="audio:post:reel:AAA:0", update_id=1):
    callback = CallbackQuery(id=f"cb-{update_id}", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="chat", message=card or message(), data=data)
    await dispatch.feed_update(sender, Update(update_id=update_id, callback_query=callback))


async def finish(dispatch):
    await asyncio.gather(*tuple(dispatch["music_tasks"]))
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_post_button_extracts_clicked_video_even_when_recognition_disabled(dispatcher):
    dispatch, sender, service = dispatcher
    await feed(dispatch, sender)
    await finish(dispatch)
    args = service.send.await_args.args
    assert args[0] is sender and args[1].endswith("/reel/AAA/")
    assert args[2] == 0 and args[3].file_id == "source" and args[4:] == (777, 10)
    sender.delete_message.assert_awaited_once()
    assert sender.delete_message.await_args.kwargs["chat_id"] == 777
    assert sender.delete_message.await_args.kwargs["message_id"] == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [{"user_id":888}, {"card":message(has_video=False)},
    {"card":message(keyboard=False)}, {"data":"audio:post:reel:OTHER:0"}, {"data":"audio:post:reel:AAA:1"}])
async def test_invalid_post_callback_never_prepares_audio(dispatcher, invalid):
    dispatch, sender, service = dispatcher
    await feed(dispatch, sender, **invalid)
    await finish(dispatch)
    service.send.assert_not_awaited()
    sender.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_post_audio_queues_another_users_heavy_audio_job(dispatcher):
    dispatch, sender, service = dispatcher
    started, release = asyncio.Event(), asyncio.Event()

    async def send(*args, **kwargs):
        started.set()
        await release.wait()

    service.send.side_effect = send
    await feed(dispatch, sender)
    await started.wait()
    try:
        await feed(dispatch, sender, user_id=888, card=message(888), update_id=2)
        assert service.send.await_count == 1
        assert len(dispatch["music_tasks"]) == 2
    finally:
        release.set()
        await finish(dispatch)


@pytest.mark.asyncio
async def test_cached_audio_bypasses_another_users_heavy_audio_job(dispatcher):
    dispatch, sender, service = dispatcher
    started, release = asyncio.Event(), asyncio.Event()
    service.is_cached = AsyncMock(side_effect=lambda bot, video: release.is_set())

    async def send(bot, source, index, video, chat_id, *args, **kwargs):
        if chat_id == 777:
            started.set()
            await release.wait()

    service.send.side_effect = send
    await feed(dispatch, sender)
    await started.wait()
    service.is_cached = AsyncMock(return_value=True)
    try:
        await feed(dispatch, sender, user_id=888, card=message(888), update_id=2)
        for _ in range(20):
            await asyncio.sleep(0)
            if service.send.await_count == 2:
                break
        assert service.send.await_count == 2
        assert not release.is_set()
    finally:
        release.set()
        await finish(dispatch)
