import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave
from time import monotonic

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendAudio

from app import full_music, full_music_source
from app.config import Settings
from app.full_music import FullMusicError, FullMusicService
from app.music import MusicMatch, MusicService


def run(binary, *args, timeout=30):
    options = {"capture_output": True, "check": True, "timeout": timeout}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run([binary, "-nostdin", "-v", "error", *map(str, args)], **options).stdout


@pytest.mark.asyncio
@pytest.mark.parametrize("duration,rate", [(60, 44100), (75, 48000), (600, 44100)])
async def test_one_validation_decode_produces_both_complete_samples_without_extra_readers(tmp_path, monkeypatch, duration, rate):
    settings = Settings(TEMP_DIR=str(tmp_path))
    recognizer = MusicService(settings)
    service = FullMusicService(settings, recognizer)
    binary = full_music.audio_ffmpeg_binary(settings)
    source, target = tmp_path / "source.m4a", tmp_path / "prepared.m4a"
    # The 600s case checks the duration boundary. A silent fixture avoids
    # spending a shared host's CPU budget encoding ten minutes of sine wave.
    generator = f"anullsrc=r={rate}:cl=mono" if duration == 600 else f"sine=frequency=440:sample_rate={rate}"
    run(binary, "-f", "lavfi", "-i", generator, "-t", duration,
        "-c:a", "aac", "-threads", 1, source, timeout=90 if duration == 600 else 30)
    samples = [tmp_path / "first.wav", tmp_path / "second.wav"]
    actual = await service._convert_audio(source, target, duration, samples=samples)
    assert actual == pytest.approx(duration, abs=.1)
    for path in samples:
        with wave.open(str(path), "rb") as clip:
            assert clip.getnchannels() == 1 and clip.getsampwidth() == 2 and clip.getframerate() == 16000
            assert clip.getnframes() / 16000 == pytest.approx(12, abs=.1)
    expected = MusicMatch("Song", "Artist", shazam_key="123")
    recognizer._extract_segment = AsyncMock(side_effect=AssertionError("must reuse validation samples"))
    recognizer._recognize_files = AsyncMock(return_value=[expected, expected])
    assert await service._verify_identity(target, expected, actual, tmp_path, 0, samples=samples)
    recognizer._extract_segment.assert_not_awaited()
    assert not any(path.exists() for path in samples)
    source_hash = run(binary, "-i", source, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-")
    assert source_hash == run(binary, "-i", target, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-")
    await service.close()
    await recognizer.close()


def source_target():
    return json.dumps({"title": "Song", "artist": "Artist", "duration": 180})


def fake_downloader(monkeypatch, *, failing=None, actual_duration=180):
    import yt_dlp
    instances, calls = [], []

    class Downloader:
        def __init__(self, options, *, auto_init):
            self.params = options
            instances.append(self)
        def add_info_extractor(self, extractor): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def extract_info(self, query, download):
            calls.append((query, download))
            if query.startswith("ytsearch"):
                assert download is False
                return {"entries": [
                    {"id": "AAAAAAAAAAA", "title": "Another Song", "channel": "Other", "duration": 180},
                    {"id": "BBBBBBBBBBB", "title": "Song", "channel": "Artist Official", "duration": 180},
                    {"id": "CCCCCCCCCCC", "title": "Song remix", "channel": "Artist", "duration": 180},
                ]}
            assert download is True
            if failing is not None:
                error = failing(query, len(calls))
                if error:
                    Path(self.params["outtmpl"] + '.part').write_bytes(b'partial')
                    raise error
            Path(self.params["outtmpl"]).write_bytes(b"audio")
            return {"id": query.rsplit('=', 1)[1], "duration": actual_duration, "ext": "m4a",
                    "acodec": "mp4a.40.2", "vcodec": "none"}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Downloader)
    return instances, calls


def test_search_and_first_ranked_download_share_one_isolated_client(tmp_path, monkeypatch):
    instances, calls = fake_downloader(monkeypatch)
    output = tmp_path / "source.media"
    result = full_music_source.prepare(source_target(), output, 2048, 600)
    assert result["id"] == "BBBBBBBBBBB" and result["candidate_index"] == 0
    assert [entry["id"] for entry in result["candidates"]] == ["BBBBBBBBBBB", "AAAAAAAAAAA"]
    assert output.read_bytes() == b"audio"
    assert len(instances) == 1 and len(calls) == 2
    assert instances[0].params["cookiefile"] is None and not instances[0].params["js_runtimes"]
    assert "url" not in json.dumps(result).casefold()


def test_combined_worker_cleans_failed_download_before_trying_next_candidate(tmp_path, monkeypatch):
    def failure(query, number):
        return ValueError('format unavailable') if number == 2 else None

    instances, calls = fake_downloader(monkeypatch, failing=failure)
    output = tmp_path / 'source.media'
    result = full_music_source.prepare(source_target(), output, 2048, 600)
    assert result['id'] == 'AAAAAAAAAAA' and result['candidate_index'] == 1
    assert not Path(str(output)+'.part').exists()
    assert len(instances) == 1 and len(calls) == 3


def test_combined_worker_stops_on_global_refusal_and_removes_partial_file(tmp_path, monkeypatch):
    instances, calls = fake_downloader(monkeypatch, failing=lambda *args: ValueError('HTTP Error 429 PRIVATE_URL'))
    output = tmp_path / 'source.media'
    with pytest.raises(ValueError):
        full_music_source.prepare(source_target(), output, 2048, 600)
    assert len(calls) == 2 and not list(tmp_path.iterdir())


def test_combined_worker_rejects_wrong_actual_recording_duration(tmp_path, monkeypatch):
    fake_downloader(monkeypatch, actual_duration=90)
    with pytest.raises(ValueError):
        full_music_source.prepare(source_target(), tmp_path / 'source.media', 2048, 600)
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_late_corruption_after_both_samples_still_fails_full_decode(tmp_path):
    settings = Settings(TEMP_DIR=str(tmp_path))
    service = FullMusicService(settings, None)
    binary = full_music.audio_ffmpeg_binary(settings)
    source = tmp_path / 'corrupt.m4a'
    run(binary, '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-t', 90,
        '-c:a', 'aac', '-threads', 1, '-movflags', '+faststart', source)
    data = source.read_bytes()
    payload = data.index(b'mdat') + 4
    damaged_at = payload + int((len(data)-payload)*.95)
    source.write_bytes(data[:damaged_at]+b'\xff'*(len(data)-damaged_at))
    samples = [tmp_path/'first.wav', tmp_path/'second.wav']
    with pytest.raises(FullMusicError):
        await service._convert_audio(source, tmp_path/'target.m4a', 90, samples=samples)
    assert not any(path.exists() for path in samples)
    await service.close()


@pytest.mark.asyncio
async def test_cancelled_validation_removes_both_partial_samples(tmp_path, monkeypatch):
    service = FullMusicService(Settings(TEMP_DIR=str(tmp_path)), None)
    entered = asyncio.Event()
    samples = [tmp_path/'first.wav', tmp_path/'second.wav']
    target = tmp_path/'target.m4a'
    calls = 0

    async def process(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            target.write_bytes(b'copied audio')
            return 0, b'out_time_us=180000000\nprogress=end\n'
        for path in samples:
            path.write_bytes(b'partial')
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(full_music, '_run_process', process)
    task = asyncio.create_task(service._convert_audio(tmp_path/'source', target, 180, samples=samples))
    await entered.wait()
    task.cancel()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert not any(path.exists() for path in samples)
    await service.close()


def test_combined_worker_does_not_overwrite_an_existing_destination(tmp_path, monkeypatch):
    _, calls = fake_downloader(monkeypatch)
    output = tmp_path/'kept.media'
    output.write_bytes(b'existing file')
    with pytest.raises(ValueError):
        full_music_source.prepare(source_target(), output, 2048, 600)
    assert not calls and output.read_bytes() == b'existing file'


def test_candidate_policy_is_available_without_site_packages_or_bot_imports():
    import sys
    worker = Path(full_music_source.__file__)
    code = '''
import importlib.util,json,sys
spec=importlib.util.spec_from_file_location('worker',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
policy=module._candidate_policy()
assert policy.search_query('Song','Artist',None)=='Artist - Song full audio'
assert not any(name in sys.modules for name in ('httpx','aiogram','asyncpg','requests','numpy','shazamio'))
print('isolated-policy-ok')
'''
    result = subprocess.run([sys.executable, '-I', '-S', '-c', code, str(worker)], capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0 and result.stdout.strip() == 'isolated-policy-ok'


@pytest.mark.asyncio
async def test_delayed_old_file_rejection_cannot_evict_a_new_full_song_copy(tmp_path):
    service = FullMusicService(Settings(TEMP_DIR=str(tmp_path)), None)
    expected = MusicMatch('Song', 'Artist', shazam_key='123', duration_seconds=180)
    bot = SimpleNamespace(id=123, me=AsyncMock(return_value=SimpleNamespace(username='media_bot')))
    scope = service._scope(bot, expected)
    old = full_music._CachedAudio('old', 180, 'AAAAAAAAAAA', monotonic()+60, 5)
    new = full_music._CachedAudio('new', 180, 'AAAAAAAAAAA', monotonic()+60, 5)
    service._files[scope] = old

    async def send(**kwargs):
        if kwargs['audio'] == 'old':
            service._files[scope] = new
            raise TelegramBadRequest(method=SendAudio(chat_id=1, audio='old'), message='wrong file id')
        assert kwargs['audio'] == 'new'
        return SimpleNamespace(audio=SimpleNamespace(file_id='new'))

    bot.send_audio = AsyncMock(side_effect=send)
    service._prepare_audio = AsyncMock(side_effect=AssertionError('fresh verified copy must be reused'))
    await service.send(bot, expected, 1, 10)
    service._prepare_audio.assert_not_awaited()
    assert bot.send_audio.await_count == 2 and service._files[scope] is new
    await service.close()


@pytest.mark.asyncio
async def test_delayed_old_file_rejection_cannot_evict_a_new_post_audio_copy(tmp_path):
    from app.post_audio import PostAudioService
    service = PostAudioService(Settings(TEMP_DIR=str(tmp_path)), SimpleNamespace(downloader=None))
    video = SimpleNamespace(file_unique_id='unique', duration=90)
    bot = SimpleNamespace(id=123, me=AsyncMock(return_value=SimpleNamespace(username='media_bot')))
    old, new = (monotonic()+60, 'old', 5), (monotonic()+60, 'new', 5)
    service._cache[(123,'unique')] = old

    async def send(**kwargs):
        if kwargs['audio'] == 'old':
            service._cache[(123,'unique')] = new
            raise TelegramBadRequest(method=SendAudio(chat_id=1, audio='old'), message='wrong file id')
        assert kwargs['audio'] == 'new'
        return SimpleNamespace(audio=SimpleNamespace(file_id='new'))

    bot.send_audio = AsyncMock(side_effect=send)
    service._reader._download_source = AsyncMock(side_effect=AssertionError('fresh audio must be reused'))
    await service.send(bot, 'https://instagram.com/reel/A/', 0, video, 1, 10)
    service._reader._download_source.assert_not_awaited()
    assert bot.send_audio.await_count == 2 and service._cache[(123,'unique')] is new
    await service.close()
