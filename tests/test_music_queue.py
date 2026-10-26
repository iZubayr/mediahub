import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.full_music import FullMusicService
from app.music import MusicMatch, MusicService
from app.audio_resources import AudioSlots


@pytest.mark.asyncio
async def test_post_audio_prepares_while_full_song_holds_the_music_slot(tmp_path, monkeypatch):
    from app.post_audio import PostAudioService
    recognition = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    song = FullMusicService(recognition.settings, recognition)
    post = PostAudioService(recognition.settings, recognition)
    entered, release = asyncio.Event(), asyncio.Event()

    async def prepare(match, directory, **kwargs):
        path = directory / "song.m4a"
        path.write_bytes(b"audio")
        entered.set()
        await release.wait()
        return path, 194, "UPamQnhEegc"

    async def source(bot, url, index, video, target):
        target.write_bytes(b"video")

    async def extract(source, directory, settings):
        assert recognition._work_slots.locked() and post._slots.locked()
        assert post._memory is song._memory and post._memory.reserved_mb == 88
        target = directory / "post.m4a"
        target.write_bytes(b"audio")
        return target

    song._prepare_audio = prepare
    post._reader._download_source = source
    monkeypatch.setattr("app.post_audio.prepare_audio_file", extract)
    sender = SimpleNamespace(id=999, send_audio=AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="done"))))
    task = asyncio.create_task(song.send(sender, MusicMatch("Fartaqi", "Ahmed Bukhatir", shazam_key="123"), 1, 2))
    try:
        await entered.wait()
        await asyncio.wait_for(post.send(sender, "https://instagram.com/reel/ONE/", 0,
            SimpleNamespace(duration=30, file_unique_id="one"), 1, 2), 1)
        assert not task.done()
    finally:
        release.set()
        await task
        await song.close()
        await post.close()
        await recognition.close()


@pytest.mark.asyncio
async def test_recognition_waits_for_shared_slot_instead_of_reporting_busy(tmp_path):
    service = MusicService(Settings(_env_file=None, TEMP_DIR=str(tmp_path)))
    service._recognize_video = AsyncMock(return_value=None)
    await service._work_slots.acquire()
    task = asyncio.create_task(service.recognize(None, None, 0, SimpleNamespace(file_unique_id="one")))
    try:
        await asyncio.sleep(0.02)
        assert not task.done(), "A held slot must queue the accepted request"
        service._recognize_video.assert_not_awaited()
    finally:
        service._work_slots.release()
        result = await asyncio.gather(task, return_exceptions=True)
        await service.close()
    assert result == [None]


@pytest.mark.asyncio
async def test_full_audio_releases_heavy_slot_before_telegram_upload(tmp_path):
    recognition = MusicService(Settings(_env_file=None, TEMP_DIR=str(tmp_path)))
    service = FullMusicService(recognition.settings, recognition)
    async def prepare(match, directory, **kwargs):
        target = directory / "song.m4a"
        target.write_bytes(b"audio")
        return target, 205, "sMcWOaJFuw0"
    async def upload(**kwargs):
        assert not recognition._work_slots.locked(), "Network upload must release the CPU slot"
        assert not service._preparation_slots.locked()
        return SimpleNamespace(audio=SimpleNamespace(file_id="confirmed"))
    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = SimpleNamespace(id=999, send_audio=AsyncMock(side_effect=upload))
    try:
        await service.send(sender, MusicMatch("Song", "Artist", shazam_key="123"), 1, 2)
    finally:
        await service.close()
        await recognition.close()


def test_song_caption_has_requested_hidden_source_and_bot_signature(tmp_path):
    service = FullMusicService(Settings(_env_file=None, TEMP_DIR=str(tmp_path)), None)
    options = service._send_options(MusicMatch("<Song>", "A & B", shazam_key="123"),
                                   1, 2, 205, "sMcWOaJFuw0", "@hubm_bot",
                                   source_url="https://www.instagram.com/reel/ONE/")
    assert options["title"] == "<Song> - A & B"
    assert options["caption"] == ('&lt;Song&gt; - A &amp; B\n'
        '<a href="https://www.instagram.com/reel/ONE/">Manba havolasi</a>\nㅤ\n@hubm_bot')


@pytest.mark.asyncio
async def test_live_slot_increase_and_decrease_preserve_running_work_and_fifo():
    slots = AudioSlots(1)
    await slots.acquire()
    second = asyncio.create_task(slots.acquire())
    third = asyncio.create_task(slots.acquire())
    await asyncio.sleep(0)
    slots.set_limit(2)
    await asyncio.sleep(0)
    assert second.done() and not third.done()
    slots.set_limit(1)
    slots.release()
    await asyncio.sleep(0)
    assert not third.done()
    slots.release()
    await third
    slots.release()
    assert not slots.locked() and slots._active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_after_grant", [False, True])
async def test_cancelled_waiter_never_leaks_slot(cancel_after_grant):
    slots = AudioSlots(1)
    await slots.acquire()
    task = asyncio.create_task(slots.acquire())
    await asyncio.sleep(0)
    if cancel_after_grant:
        slots.release()
    task.cancel()
    if not cancel_after_grant:
        # Exercise releasing while a cancelled waiter is still in the FIFO.
        slots.release()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert slots._active == 0 and not slots.locked()
    await slots.acquire()
    slots.release()
