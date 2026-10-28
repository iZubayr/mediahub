import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app import audio, audio_resources, music, music_recognize_worker
from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import MediaHubError
from app.music import MusicBusy, MusicService
from test_music_recognize_worker import mock_native_protocol, pcm_segment


def test_ordinary_instagram_lookup_does_not_register_unrelated_websites():
    downloader = InstagramDownloader(Settings(_env_file=None))
    with downloader._metadata_client(downloader._metadata_options(),
            "https://www.instagram.com/reel/diagnosticfixture/") as client:
        assert len(client._ies) == 1
        assert client.get_info_extractor("Instagram").ie_key() == "Instagram"


def test_story_lookup_registers_only_its_explicit_extractor(monkeypatch):
    from app import downloader as module
    counts = []
    def extract(client, url, **kwargs):
        counts.append(len(client._ies))
        return {"entries": [{"id": "fixture"}]}
    monkeypatch.setattr(module.YoutubeDL, "extract_info", extract)
    monkeypatch.setattr(module, "require_story_session", lambda path: [])
    service = InstagramDownloader(Settings(_env_file=None))
    assert service._extract_story_ytdlp("https://www.instagram.com/stories/fixture/123/")["entries"]
    assert counts == [1]


@pytest.mark.asyncio
async def test_two_fingerprints_reuse_one_http_client(monkeypatch, tmp_path):
    seen = mock_native_protocol(monkeypatch, lambda request: httpx.Response(200, json={"matches": [], "track": {}}))
    original = httpx.AsyncClient
    created = []
    def client(*args, **kwargs):
        value = original(*args, **kwargs)
        created.append(value)
        return value
    monkeypatch.setattr(httpx, "AsyncClient", client)
    await music_recognize_worker.recognize_batch([pcm_segment(tmp_path/"one.wav"), pcm_segment(tmp_path/"two.wav")])
    assert seen["requests"] == 2
    assert len(created) == 1
    assert created[0].is_closed


@pytest.mark.asyncio
async def test_shared_fingerprint_client_closes_after_provider_failure(monkeypatch, tmp_path):
    seen = mock_native_protocol(monkeypatch, lambda request: httpx.Response(429, request=request))
    original, created = httpx.AsyncClient, []
    def client(*args, **kwargs):
        value = original(*args, **kwargs)
        created.append(value)
        return value
    monkeypatch.setattr(httpx, "AsyncClient", client)
    with pytest.raises(httpx.HTTPStatusError):
        await music_recognize_worker.recognize_batch([pcm_segment(tmp_path/"one.wav"), pcm_segment(tmp_path/"two.wav")])
    assert len(created) == 1 and created[0].is_closed
    assert seen["requests"] == 2  # One sample, at most one bounded retry.


@pytest.mark.asyncio
async def test_invalid_batch_sample_is_rejected_before_building_a_tls_client(monkeypatch, tmp_path):
    oversized = tmp_path/"large.wav"
    oversized.write_bytes(b"x"*(music_recognize_worker.MAX_SEGMENT_BYTES+1))
    monkeypatch.setattr(music_recognize_worker, "_client", lambda count: pytest.fail("Unexpected TLS client"))
    with pytest.raises(ValueError, match="limit"):
        await music_recognize_worker.recognize_batch([oversized, pcm_segment(tmp_path/"valid.wav")])


class BlockedProcess:
    returncode = None

    def __init__(self):
        self.stopped = asyncio.Event()

    async def wait(self):
        await self.stopped.wait()
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.stopped.set()


@pytest.mark.asyncio
async def test_high_memory_metrics_allow_sample_extraction_to_finish(monkeypatch, tmp_path):
    child = BlockedProcess()
    monkeypatch.setattr(music.asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    monkeypatch.setattr(music, "audio_ffmpeg_binary", lambda settings: "ffmpeg")
    monkeypatch.setattr(audio_resources, "_cgroup_budget", lambda: (256 * 1024**2, 300 * 1024**2))
    service = MusicService(Settings(_env_file=None))
    target = pcm_segment(tmp_path/"sample.wav")
    def complete():
        child.returncode = 0
        child.stopped.set()
    asyncio.get_running_loop().call_later(.02, complete)
    try:
        async with asyncio.timeout(1):
            assert await service._extract_segment(tmp_path/"source", target, 0)
        assert child.returncode == 0
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_high_memory_metrics_allow_m4a_copy_without_an_mp3_fallback(monkeypatch, tmp_path):
    child = BlockedProcess()
    spawn = AsyncMock(return_value=child)
    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(audio, "audio_ffmpeg_binary", lambda settings: "ffmpeg")
    monkeypatch.setattr(audio_resources, "_cgroup_budget", lambda: (256 * 1024**2, 300 * 1024**2))
    target = tmp_path/"audio.m4a"
    target.write_bytes(b"copied audio")
    def complete():
        child.returncode = 0
        child.stopped.set()
    asyncio.get_running_loop().call_later(.02, complete)
    async with asyncio.timeout(1):
        assert await audio.prepare_audio_file(tmp_path/"source", tmp_path, Settings(_env_file=None)) == target
    assert spawn.await_count == 1
    assert child.returncode == 0
    assert not list(tmp_path.glob("*.mp3"))
