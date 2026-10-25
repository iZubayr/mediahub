import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.full_music import FullMusicError, FullMusicService
from app.music import MusicMatch


@pytest.mark.asyncio
async def test_same_song_keeps_each_requests_instagram_source_in_first_cached_and_joined_audio(tmp_path):
    service = FullMusicService(Settings(_env_file=None, TEMP_DIR=str(tmp_path)), None)
    entered, release = asyncio.Event(), asyncio.Event()
    async def prepare(match, directory, **kwargs):
        target = directory/"song.m4a"
        target.write_bytes(b"audio")
        entered.set()
        await release.wait()
        return target, 205, "sMcWOaJFuw0"
    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = SimpleNamespace(id=999, me=AsyncMock(return_value=SimpleNamespace(username="hubm_bot")),
        send_audio=AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="confirmed"))))
    song = MusicMatch("Song", "Artist", shazam_key="123")
    sources = [f"https://www.instagram.com/reel/{code}/" for code in ("ONE", "TWO", "THREE")]
    tasks = []
    try:
        tasks.append(asyncio.create_task(service.send(sender, song, 1, 2, source_url=sources[0])))
        await asyncio.wait_for(entered.wait(), 1)
        tasks.append(asyncio.create_task(service.send(sender, song, 2, 3, source_url=sources[1])))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(*tasks)
        await service.send(sender, song, 3, 4, source_url=sources[2])
        sent = {call.kwargs["chat_id"]:call.kwargs for call in sender.send_audio.await_args_list}
        for chat_id, source in enumerate(sources, 1):
            assert sent[chat_id]["title"] == "Song - Artist"
            assert sent[chat_id]["performer"] == "@hubm_bot"
            assert sent[chat_id]["caption"] == (
                f'Song - Artist\n<a href="{source}">Manba havolasi</a>\nㅤ\n@hubm_bot')
            assert "youtube" not in sent[chat_id]["caption"]
        service._prepare_audio.assert_awaited_once()
        assert sent[2]["audio"] == sent[3]["audio"] == "confirmed"
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["https://evil.test/reel/ONE/", "javascript:alert(1)", "https://www.youtube.com/watch?v=sMcWOaJFuw0"])
async def test_non_instagram_attribution_is_rejected_before_preparation(tmp_path, source):
    service = FullMusicService(Settings(_env_file=None, TEMP_DIR=str(tmp_path)), None)
    service._prepare_audio = AsyncMock()
    try:
        with pytest.raises(FullMusicError):
            await service.send(SimpleNamespace(id=999), MusicMatch("Song", "Artist", shazam_key="123"),
                1, 2, source_url=source)
        service._prepare_audio.assert_not_awaited()
    finally:
        await service.close()
