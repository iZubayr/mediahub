from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.full_music import FullMusicError, FullMusicService, _Candidate
from app.music import MusicService
from app.music_candidates import rank_candidates
from test_full_music_service import settings, match, bot


def test_fast_full_music_is_the_default():
    assert Settings(_env_file=None).music_full_verify_identity is False


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [60, 600])
async def test_fast_mode_still_decodes_the_complete_file_without_fingerprint_samples(tmp_path, duration):
    from app.audio import audio_ffmpeg_binary
    from test_full_music_pipeline import run
    config = Settings(_env_file=None, TEMP_DIR=str(tmp_path))
    service = FullMusicService(config, None)
    source, target = tmp_path / "source.m4a", tmp_path / "target.m4a"
    run(audio_ffmpeg_binary(config), "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", duration, "-c:a", "aac", "-threads", 1, source, timeout=90)
    try:
        actual = await service._convert_audio(source, target, duration)
        assert actual == pytest.approx(duration, abs=.1)
        assert target.is_file() and not list(tmp_path.glob("*.wav"))
    finally:
        await service.close()


def test_fast_worker_discards_unrelated_sources_before_downloading(tmp_path, monkeypatch):
    import json
    from app.full_music_source import prepare
    from test_full_music_pipeline import fake_downloader
    _, calls = fake_downloader(monkeypatch)
    result = prepare(json.dumps({"title": "Song", "artist": "Artist", "duration": 180,
        "require_identity": True}), tmp_path / "source.media", 2048, 600)
    assert [row["id"] for row in result["candidates"]] == ["BBBBBBBBBBB"]
    assert result["candidates"][0]["channel"] == "Artist Official"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_fast_delivery_ignores_fingerprint_cooldown_and_never_creates_samples(tmp_path):
    recognizer = MusicService(Settings(_env_file=None))
    recognizer._provider_retry_at = monotonic() + 120
    recognizer._recognize_files = AsyncMock(side_effect=AssertionError("Unexpected provider request"))
    service = FullMusicService(settings(tmp_path, music_full_verify_identity=False), recognizer)
    service._verify_identity = AsyncMock(side_effect=AssertionError("Unexpected identity request"))

    async def prepare(recording, directory, expected):
        (directory / "source-0.media").write_bytes(b"fixture")
        return [_Candidate("abcdefghijk", "Gloria Gaynor - I Will Survive", 205.0)], {
            "candidate_index": 0, "id": "abcdefghijk", "duration": 205.0, "size": 7}

    async def convert(source, target, duration, **kwargs):
        assert kwargs.get("samples") is None
        target.write_bytes(b"complete audio fixture")
        return 205.0

    service._prepare_source = prepare
    service._convert_audio = AsyncMock(side_effect=convert)
    receiver = bot()
    try:
        await service.send(receiver, match(), 1, 2)
        receiver.send_audio.assert_awaited_once()
        recognizer._recognize_files.assert_not_awaited()
        service._verify_identity.assert_not_awaited()
    finally:
        await service.close()
        await recognizer.close()


@pytest.mark.parametrize("label,channel,accepted", [
    ("Gloria Gaynor - I Will Survive (Official Audio)", "Gloria Gaynor", True),
    ("I Will Survive", "Gloria Gaynor - Topic", True),
    ("Unrelated Song", "Gloria Gaynor - Topic", False),
    ("I Will Survive", "Different Artist", False),
    ("Gloria Gaynor - I Will Survive (cover)", "Gloria Gaynor", False),
])
def test_fast_candidate_requires_both_title_and_artist(label, channel, accepted):
    entries = [{"id": "abcdefghijk", "title": label, "channel": channel, "duration": 205}]
    assert bool(rank_candidates(entries, "I Will Survive", "Gloria Gaynor", 205, 600,
        require_identity=True)) is accepted


def test_featured_artist_spelling_does_not_hide_the_main_song_title():
    entries = [{"id": "abcdefghijk", "title": "Rihanna - Work ft. Drake", "channel": "Rihanna", "duration": 220}]
    assert rank_candidates(entries, "Work (feat. Drake)", "Rihanna", None, 600, require_identity=True)


@pytest.mark.parametrize("label,channel,accepted", [
    ("Ahmed Bukhatir - Fartaqi", "Ahmed Bukhatir", True),
    ("Fartaqi", "Ahmed Bukhatir - Topic", True),
    ("Fartaqi", "Unrelated Performer", False),
    ("Fartaqi", "Ahmed Someone Else", False),
    ("Ahmed Bukhatir - Another Song", "Ahmed Bukhatir", False),
    ("Ahmed Bukhatir - Fartaqi (cover)", "Ahmed Bukhatir", False),
])
def test_featured_performer_is_a_valid_recording_credit(label, channel, accepted):
    rows = [{"id": "UPamQnhEegc", "title": label, "channel": channel, "duration": 194}]
    assert bool(rank_candidates(rows, "Fartaqi (feat. Ahmed Bukhatir)", "Is This Abdul", None, 600,
                                require_identity=True)) is accepted


@pytest.mark.asyncio
async def test_missing_catalog_track_is_not_reported_as_a_busy_provider(tmp_path, monkeypatch):
    monkeypatch.setattr("app.full_music._run_process", AsyncMock(return_value=(2,
        b'{"error":"source_unavailable","reason":"no_match","status":null}')))
    service = FullMusicService(settings(tmp_path, music_full_verify_identity=False), None)
    try:
        with pytest.raises(FullMusicError, match="YouTube"):
            await service._source_command("search", "example")
    finally:
        await service.close()


@pytest.mark.parametrize("message,reason", [("No matching full-song metadata", "no_match"),
    ("No usable full-song source", "unavailable")])
def test_worker_distinguishes_missing_metadata_from_download_failure(monkeypatch, capsys, message, reason):
    import json
    from app import full_music_source
    monkeypatch.setattr(full_music_source.sys, "argv", ["worker", "prepare", "{}", "output", "1024", "600"])
    def fail(*args):
        raise ValueError(message)
    monkeypatch.setattr(full_music_source, "prepare", fail)
    assert full_music_source.main() == 2
    assert json.loads(capsys.readouterr().out)["reason"] == reason


@pytest.mark.asyncio
async def test_fast_parent_rejects_mismatched_worker_metadata(tmp_path):
    service = FullMusicService(settings(tmp_path, music_full_verify_identity=False), None)
    service._source_command = AsyncMock(return_value={"candidates": [
        {"id": "abcdefghijk", "title": "Unrelated Song", "duration": 205}], "candidate_index": 0})
    try:
        with pytest.raises(FullMusicError):
            await service._prepare_source(match(), tmp_path, 205)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_fast_cache_is_separate_and_can_reuse_previously_verified_audio(tmp_path):
    fast = FullMusicService(settings(tmp_path, music_full_verify_identity=False), None)
    strict = FullMusicService(settings(tmp_path, music_full_verify_identity=True), None)
    assert fast._persistent.namespace != strict._persistent.namespace
    fast._persistent.load = AsyncMock(return_value=None)
    fast._verified_cache.load = AsyncMock(return_value=({
        "file_id": "previously-verified", "duration": 205, "video_id": "abcdefghijk", "size": 100}, 60))
    fast._persistent.invalidate = AsyncMock()
    fast._verified_cache.invalidate = AsyncMock()
    scope = fast._scope(bot(), match())
    try:
        record = await fast._cached(scope)
        assert record.file_id == "previously-verified"
        await fast._discard_cached(scope, record)
        fast._verified_cache.invalidate.assert_awaited_once_with(scope, file_id=record.file_id)
    finally:
        await fast.close()
        await strict.close()
