import asyncio
import json
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendAudio
from aiogram.types import FSInputFile

from app import full_music
from app.full_music import FullMusicBusy, FullMusicError, FullMusicUnavailable, FullMusicService, _Candidate
from app.full_music_source import download as source_download, search as source_search


@pytest.mark.asyncio
async def test_provider_cooldown_rejects_before_youtube_work_but_cached_audio_still_sends(tmp_path):
    from time import monotonic
    from app.config import Settings
    from app.music import MusicService
    recognizer = MusicService(Settings(_env_file=None))
    recognizer._provider_retry_at = monotonic() + 30
    service = FullMusicService(settings(tmp_path), recognizer)
    service._prepare_audio = AsyncMock()
    receiver, recording = bot(), match()
    try:
        with pytest.raises(FullMusicError, match="xizmati hozir band"):
            await service.send(receiver, recording, 1, 2)
        service._prepare_audio.assert_not_awaited()
        receiver.send_audio.assert_not_awaited()
        service._files[service._scope(receiver, recording)] = full_music._CachedAudio(
            "confirmed-cached", 205.0, "abcdefghijk", monotonic() + 60, 1024)
        await service.send(receiver, recording, 1, 2)
        assert receiver.send_audio.await_args.kwargs["audio"] == "confirmed-cached"
        service._prepare_audio.assert_not_awaited()
    finally:
        await service.close()
        await recognizer.close()


def settings(tmp_path, **updates):
    values = dict(music_full_enabled=True, music_full_verify_identity=True, music_full_concurrency=1, music_full_timeout_seconds=180,
        music_full_max_duration_seconds=600, music_full_max_size_mb=24, music_full_cache_ttl_seconds=86400,
        music_max_cache_entries=4, upload_timeout_seconds=180, temp_dir=str(tmp_path),
        ffmpeg_binary="bundled")
    values.update(updates)
    return SimpleNamespace(**values)


def match(key="53982678", **updates):
    values = dict(title="I Will Survive", artist="Gloria Gaynor", shazam_key=key,
                  apple_music_id="1475006475", duration_seconds=205.0)
    values.update(updates)
    return SimpleNamespace(**values)


def bot(bot_id=123):
    return SimpleNamespace(id=bot_id, send_audio=AsyncMock(return_value=SimpleNamespace(
        audio=SimpleNamespace(file_id=f"confirmed-{bot_id}"))))


@pytest.mark.asyncio
async def test_remember_validates_ids_and_bounds_metadata(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(full_music, "monotonic", lambda: now[0])
    service = FullMusicService(settings(tmp_path, music_max_cache_entries=2), None)
    assert not service.remember(SimpleNamespace(title="old", artist="old"))
    assert not service.remember(match("1:../file"))
    assert not service.remember(match("0"))
    tokens = [service.remember(match(key)) for key in ("1", "2", "3")]
    assert all(isinstance(token, str) and re.fullmatch(r"[0-9a-f]{24}", token) for token in tokens)
    assert service.get_match(tokens[0]) is None
    assert service.get_match(tokens[2]).shazam_key == "3"
    assert service.get_match("3") is None
    now[0] += 86401
    assert service.get_match(tokens[2]) is None
    await service.close()
    assert not service.remember(match())


@pytest.mark.asyncio
async def test_metadata_token_preserves_the_original_edition_with_same_shazam_key(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    original = match(apple_music_id="111", duration_seconds=240, title="Song (Album)")
    later = match(apple_music_id="222", duration_seconds=180, title="Song (Radio Edit)")
    original_token = service.remember(original)
    later_token = service.remember(later)

    assert original_token != later_token
    assert service.get_match(original_token) == original
    assert service.get_match(later_token) == later
    assert service.remember(match(apple_music_id="111", duration_seconds=240, title="Song (Album)")) == original_token
    assert service.get_match(original_token).duration_seconds == 240
    assert service.get_match(original_token).apple_music_id == "111"
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"shazam_key": "222"}, {"apple_music_id": "222"},
    {"duration_seconds": 240.0}, {"title": "Another edition"}, {"artist": "Another artist"},
])
async def test_metadata_tokens_bind_every_recording_identity_field(tmp_path, changed):
    service = FullMusicService(settings(tmp_path), None)
    original = match()
    modified = SimpleNamespace(**{**vars(original), **changed})
    assert service.remember(original) != service.remember(modified)
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    "53982678", "a" * 23, "a" * 25, "A" * 24, "g" * 24,
    "a" * 23 + "\n", "", None,
])
async def test_metadata_lookup_rejects_legacy_ids_and_malformed_tokens(tmp_path, invalid):
    service = FullMusicService(settings(tmp_path), None)
    service.remember(match())
    assert service.get_match(invalid) is None
    await service.close()


@pytest.mark.asyncio
async def test_confirmed_upload_is_reused_and_cache_is_bot_scoped(tmp_path):
    service = FullMusicService(settings(tmp_path), None)

    async def prepare(expected, directory, **metadata):
        path = directory / "verified.m4a"
        path.write_bytes(b"verified full audio")
        return path, 205.0, "sMcWOaJFuw0"

    service._prepare_audio = AsyncMock(side_effect=prepare)
    first, second = bot(123), bot(456)
    await service.send(first, match(title="<Song> & Test"), 1, 10)
    sent = first.send_audio.await_args.kwargs
    assert isinstance(sent["audio"], FSInputFile)
    assert sent["audio"].filename == "_Song_ & Test - Gloria Gaynor.m4a"
    assert sent["title"] == "<Song> & Test - Gloria Gaynor"
    assert "&lt;Song&gt; &amp; Test" in sent["caption"]
    assert "reply_parameters" not in sent and "reply_to_message_id" not in sent
    assert not Path(sent["audio"].path).exists()
    await service.send(first, match(), 2, 11)
    assert first.send_audio.await_args.kwargs["audio"] == "confirmed-123"
    assert first.send_audio.await_args.kwargs["chat_id"] == 2
    assert "reply_parameters" not in first.send_audio.await_args.kwargs
    await service.send(second, match(), 3, 12)
    assert isinstance(second.send_audio.await_args.kwargs["audio"], FSInputFile)
    assert service._prepare_audio.await_count == 2
    assert list(tmp_path.iterdir()) == []
    await service.close()


@pytest.mark.asyncio
async def test_identical_inflight_requests_prepare_once_and_send_each_chat_once(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    entered, release = asyncio.Event(), asyncio.Event()

    async def prepare(expected, directory, **metadata):
        path = directory / "verified.m4a"
        path.write_bytes(b"audio")
        entered.set()
        await release.wait()
        return path, 205, "sMcWOaJFuw0"

    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    owner = asyncio.create_task(service.send(sender, match(), 1, 10))
    await entered.wait()
    waiter = asyncio.create_task(service.send(sender, match(), 2, 20))
    await asyncio.sleep(0)
    with pytest.raises(FullMusicBusy):
        await service.send(sender, match("222"), 3, 30)
    release.set()
    await asyncio.gather(owner, waiter)
    service._prepare_audio.assert_awaited_once()
    assert [c.kwargs["chat_id"] for c in sender.send_audio.await_args_list] == [1, 2]
    assert isinstance(sender.send_audio.await_args_list[0].kwargs["audio"], FSInputFile)
    assert sender.send_audio.await_args_list[1].kwargs["audio"] == "confirmed-123"
    await service.close()


@pytest.mark.asyncio
async def test_rejected_cached_file_is_evicted_then_prepared_once(tmp_path):
    service = FullMusicService(settings(tmp_path), None)

    async def prepare(expected, directory, **metadata):
        path = directory / "verified.m4a"; path.write_bytes(b"audio")
        return path, 205, "sMcWOaJFuw0"

    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    await service.send(sender, match(), 1, 10)
    sender.send_audio.side_effect = [
        TelegramBadRequest(method=SendAudio(chat_id=2, audio="old"), message="wrong file identifier"),
        SimpleNamespace(audio=SimpleNamespace(file_id="fresh")),
    ]
    await service.send(sender, match(), 2, 20)
    assert service._prepare_audio.await_count == 2
    assert next(iter(service._files.values())).file_id == "fresh"
    await service.close()


@pytest.mark.asyncio
async def test_uncertain_first_upload_never_replays_or_caches(tmp_path):
    service = FullMusicService(settings(tmp_path), None)

    async def prepare(expected, directory, **metadata):
        path = directory / "verified.m4a"; path.write_bytes(b"audio")
        return path, 205, "sMcWOaJFuw0"

    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    sender.send_audio.side_effect = TelegramNetworkError(method=SendAudio(chat_id=1, audio="file"), message="timeout")
    with pytest.raises(FullMusicError, match="tasdiqlanmadi"):
        await service.send(sender, match(), 1, 10)
    sender.send_audio.assert_awaited_once()
    assert service._files == {}
    assert service._inflight == {}
    assert list(tmp_path.iterdir()) == []
    await service.close()


@pytest.mark.asyncio
async def test_uncertain_cached_upload_does_not_evict_or_redownload(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    service._files[(123, "53982678", "1475006475", 205.0)] = full_music._CachedAudio("old", 205, "sMcWOaJFuw0", 1e20)
    service._prepare_audio = AsyncMock()
    sender = bot()
    sender.send_audio.side_effect = TimeoutError()
    with pytest.raises(FullMusicError, match="tasdiqlanmadi"):
        await service.send(sender, match(), 1, 10)
    service._prepare_audio.assert_not_awaited()
    assert next(iter(service._files.values())).file_id == "old"
    await service.close()


@pytest.mark.asyncio
async def test_shutdown_cancels_preparation_and_cleans_files(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    entered = asyncio.Event()

    async def prepare(expected, directory, **metadata):
        (directory / "source").write_bytes(b"temporary")
        entered.set()
        await asyncio.Event().wait()

    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    task = asyncio.create_task(service.send(sender, match(), 1, 10))
    await entered.wait()
    await service.close()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    assert list(tmp_path.iterdir()) == []
    sender.send_audio.assert_not_awaited()


@pytest.mark.asyncio
async def test_known_duration_is_used_without_requiring_a_catalog_id(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    assert await service._expected_duration(match(duration_seconds=296.107, apple_music_id="")) == pytest.approx(296.107)
    await service.close()


@pytest.mark.asyncio
async def test_recognition_service_error_stays_actionable_without_uploading(tmp_path):
    from app.music import MusicRecognitionError
    service = FullMusicService(settings(tmp_path), None)
    service._prepare_audio = AsyncMock(side_effect=MusicRecognitionError("Qo‘shiq aniqlash xizmati vaqtincha ishlamayapti."))
    sender = bot()
    with pytest.raises(FullMusicError, match="aniqlash xizmati"):
        await service.send(sender, match(), 1, 10)
    sender.send_audio.assert_not_awaited()
    assert not service._inflight and not list(tmp_path.iterdir())
    await service.close()


@pytest.mark.asyncio
async def test_song_title_and_filename_preserve_artist_but_metadata_uses_bot_username(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    async def prepare(expected, directory, *, username):
        assert username == "@dynamic_music_bot"
        path = directory / "song.m4a"
        path.write_bytes(b"verified audio")
        return path, 205, "sMcWOaJFuw0"
    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    sender.me = AsyncMock(return_value=SimpleNamespace(username="dynamic_music_bot"))
    await service.send(sender, match(), 1, 10)
    first = sender.send_audio.await_args.kwargs
    assert first["title"] == "I Will Survive - Gloria Gaynor"
    assert first["performer"] == "@dynamic_music_bot"
    assert first["audio"].filename == "I Will Survive - Gloria Gaynor.m4a"
    await service.send(sender, match(), 2, 20)
    assert sender.send_audio.await_args.kwargs["performer"] == "@dynamic_music_bot"
    assert sender.send_audio.await_args.kwargs["audio"] == "confirmed-123"
    service._prepare_audio.assert_awaited_once()
    await service.close()


@pytest.mark.asyncio
async def test_full_song_uses_audio_avatar_and_requested_caption_on_first_and_cached_send(tmp_path, monkeypatch):
    cover = b"\xff\xd8small-jpeg"
    cover_lookup = AsyncMock(return_value=cover)
    monkeypatch.setattr(full_music, "bot_audio_cover", cover_lookup)
    service = FullMusicService(settings(tmp_path), None)
    async def prepare(expected, directory, **kwargs):
        path = directory/"song.m4a"
        path.write_bytes(b"audio")
        return path, 205, "sMcWOaJFuw0"
    service._prepare_audio = AsyncMock(side_effect=prepare)
    sender = bot()
    sender.me = AsyncMock(return_value=SimpleNamespace(username="hubm_bot"))
    try:
        await service.send(sender, match(), 1, 10, source_url="https://www.instagram.com/reel/ONE/")
        await service.send(sender, match(), 2, 20, source_url="https://www.instagram.com/reel/ONE/")
        first, cached = [call.kwargs for call in sender.send_audio.await_args_list]
        assert first["thumbnail"].data == cover
        assert "thumbnail" not in cached
        assert first["caption"] == cached["caption"] == (
            'I Will Survive - Gloria Gaynor\n'
            '<a href="https://www.instagram.com/reel/ONE/">Manba havolasi</a>\nㅤ\n@hubm_bot')
        cover_lookup.assert_awaited_once_with(sender)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_global_youtube_refusal_stops_before_trying_other_candidates(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    service._search_candidates = AsyncMock(return_value=[
        _Candidate("AAAAAAAAAAA", "Song", 205), _Candidate("BBBBBBBBBBB", "Song", 205)])
    service._source_command = AsyncMock(side_effect=FullMusicUnavailable("YouTube hozir so‘rovni chekladi."))
    try:
        with pytest.raises(FullMusicUnavailable):
            await service._prepare_audio(match(), tmp_path)
        service._source_command.assert_awaited_once()
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [30, 601, True, "205", float("inf"), float("nan")])
async def test_known_unsupported_duration_fails_before_search(tmp_path, duration):
    service = FullMusicService(settings(tmp_path), None)
    service._source_command = AsyncMock()
    with pytest.raises(FullMusicError, match="davomiyligi"):
        await service._prepare_audio(match(duration_seconds=duration), tmp_path)
    service._source_command.assert_not_awaited()
    await service.close()


@pytest.mark.asyncio
async def test_missing_catalog_id_and_duration_still_downloads_and_verifies_full_source(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    expected = match(duration_seconds=None, apple_music_id="")

    async def source(command, metadata, path, *args):
        assert command == "prepare" and json.loads(metadata)["duration"] is None
        path.write_bytes(b"complete-source")
        return {"id": "sMcWOaJFuw0", "size": 15, "duration": 205, "candidate_index": 0,
            "candidates": [{"id": "sMcWOaJFuw0", "title": "Song full audio", "duration": 205}]}

    async def convert(source, target, duration, **metadata):
        target.write_bytes(b"complete-m4a")
        return 205

    service._source_command = AsyncMock(side_effect=source)
    service._convert_audio = AsyncMock(side_effect=convert)
    service._verify_identity = AsyncMock(return_value=True)
    target, duration, video_id = await service._prepare_audio(expected, tmp_path)
    service._source_command.assert_awaited_once()
    service._verify_identity.assert_awaited_once_with(target, expected, 205, tmp_path, 0,
        samples=[tmp_path / "check-0-0.wav", tmp_path / "check-0-1.wav"])
    assert duration == 205 and video_id == "sMcWOaJFuw0" and target.read_bytes() == b"complete-m4a"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["music-0.m4a"]
    await service.close()


@pytest.mark.asyncio
async def test_search_scans_twelve_metadata_rows_but_downloads_at_most_three_full_candidates(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    rows = [
        {"id": "6dYWe1c3OyU", "title": "I Will Survive", "duration": 194},
        {"id": "AAAAAAAAAAA", "title": "I Will Survive Album Mix", "duration": 2299},
        {"id": "BBBBBBBBBBB", "title": "I Will Survive Live", "duration": 296},
        {"id": "not-an-id", "title": "I Will Survive", "duration": 296},
    ] + [{"id": c * 11, "title": "I Will Survive Full Version", "duration": 296} for c in "CDEFG"]
    service._source_command = AsyncMock(return_value={"entries": rows})
    candidates = await service._search_candidates(match(), 296.107)
    assert [c.video_id for c in candidates] == [c * 11 for c in "CDE"]
    assert "full album version" in service._source_command.await_args.args[1]
    await service.close()


@pytest.mark.asyncio
async def test_two_distinct_fingerprints_require_exact_key_and_safe_short_song_offsets(tmp_path):
    recognizer = SimpleNamespace(_extract_segment=AsyncMock(return_value=True),
        _recognize_files=AsyncMock(return_value=[match(), match()]))
    service = FullMusicService(settings(tmp_path), recognizer)
    assert await service._verify_identity(tmp_path / "audio", match(), 60, tmp_path, 0)
    assert [call.args[2] for call in recognizer._extract_segment.await_args_list] == [20, 48]
    recognizer._recognize_files.return_value = [match(), match("999")]
    assert not await service._verify_identity(tmp_path / "audio", match(), 205, tmp_path, 1)
    recognizer._recognize_files.return_value = [None, None]
    assert not await service._verify_identity(tmp_path / "audio", match(), 205, tmp_path, 2)
    await service.close()


@pytest.mark.asyncio
async def test_search_ranks_matching_artist_and_unicode_title_before_downloading(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    service._source_command = AsyncMock(return_value={"entries": [
        {"id": "AAAAAAAAAAA", "title": "Some unrelated song", "channel": "Random", "duration": 205},
        {"id": "BBBBBBBBBBB", "title": "Любовь", "channel": "Other Artist", "duration": 205},
        {"id": "CCCCCCCCCCC", "title": "Любовь", "channel": "Певец - Topic", "duration": 205},
        {"id": "DDDDDDDDDDD", "title": "Любовь", "channel": "Певец Official", "duration": 205},
    ]})
    candidates = await service._search_candidates(match(title="Любовь", artist="Певец"), 205)
    assert [candidate.video_id for candidate in candidates] == ["CCCCCCCCCCC", "DDDDDDDDDDD", "BBBBBBBBBBB"]
    await service.close()


@pytest.mark.asyncio
async def test_rejected_candidate_is_deleted_before_trying_next_and_verified_file_retained(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    seen = []

    async def source(command, video_id, path, *args):
        if seen:
            assert not (tmp_path / "music-0.m4a").exists()
            assert not (tmp_path / "source-0.media").exists()
        video_id = "AAAAAAAAAAA" if command == "prepare" else video_id
        seen.append(video_id)
        path.write_bytes(b"source")
        return {"id": video_id, "size": 6, "duration": 205, "candidate_index": 0, "candidates": [
            {"id": "AAAAAAAAAAA", "title": "Song", "duration": 205},
            {"id": "BBBBBBBBBBB", "title": "Song", "duration": 205}]}

    async def convert(source, target, duration, **metadata):
        target.write_bytes(b"converted")
        return 205

    service._source_command = AsyncMock(side_effect=source)
    service._convert_audio = AsyncMock(side_effect=convert)
    service._verify_identity = AsyncMock(side_effect=[False, True])
    target, duration, video_id = await service._prepare_audio(match(), tmp_path)
    assert target == tmp_path / "music-1.m4a" and target.is_file()
    assert duration == 205 and video_id == "BBBBBBBBBBB"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["music-1.m4a"]
    await service.close()


@pytest.mark.asyncio
async def test_same_fingerprint_radio_edit_rejected_by_known_duration_before_conversion(tmp_path):
    service = FullMusicService(settings(tmp_path), None)

    async def source(command, video_id, path, *args):
        path.write_bytes(b"radio-edit")
        return {"id": "6dYWe1c3OyU", "size": 10, "duration": 194, "candidate_index": 0,
            "candidates": [{"id": "6dYWe1c3OyU", "title": "Song", "duration": 296}]}

    service._source_command = AsyncMock(side_effect=source)
    service._convert_audio = AsyncMock()
    service._verify_identity = AsyncMock(return_value=True)
    with pytest.raises(FullMusicError, match="topilmadi"):
        await service._prepare_audio(match(duration_seconds=296.107), tmp_path)
    service._convert_audio.assert_not_awaited()
    service._verify_identity.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []
    await service.close()


@pytest.mark.asyncio
async def test_real_m4a_copy_preserves_audio_and_embeds_username_and_validates_duration(tmp_path):
    service = FullMusicService(settings(tmp_path), None)
    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(8000)
        audio.writeframes(b"\x01\x00" * (8000 * 75))
    encoded = tmp_path / "source.m4a"
    result = subprocess.run([full_music.audio_ffmpeg_binary(service.settings), "-nostdin", "-hide_banner",
        "-loglevel", "error", "-threads", "1", "-i", str(source), "-c:a", "aac", "-threads", "1", str(encoded)],
        capture_output=True, timeout=30)
    assert result.returncode == 0
    assert await service._convert_audio(encoded, tmp_path / "full.m4a", 75,
        title="Song - Artist", performer="@dynamic_bot") == pytest.approx(75, abs=0.1)
    from mutagen.mp4 import MP4
    tags = MP4(tmp_path / "full.m4a")
    assert tags["\xa9nam"] == ["Song - Artist"]
    assert tags["\xa9ART"] == ["@dynamic_bot"]
    assert tags.info.length == pytest.approx(MP4(encoded).info.length)
    # Packet hashes must match: this path copies AAC instead of encoding it.
    def audio_hash(path):
        result = subprocess.run([full_music.audio_ffmpeg_binary(service.settings), "-nostdin", "-hide_banner",
            "-loglevel", "error", "-i", str(path), "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-"],
            capture_output=True, timeout=15)
        assert result.returncode == 0
        return result.stdout
    assert audio_hash(encoded) == audio_hash(tmp_path / "full.m4a")
    with pytest.raises(FullMusicError, match="to‘liq emas"):
        await service._convert_audio(encoded, tmp_path / "truncated.m4a", 120)
    # Corrupt packet contents can survive remuxing; full decoding must reject.
    damaged = bytearray(encoded.read_bytes())
    payload = damaged.index(b"mdat") + 4
    damaged[payload:payload+512] = b"\xff" * 512
    encoded.write_bytes(damaged)
    with pytest.raises(FullMusicError, match="to‘liq emas"):
        await service._convert_audio(encoded, tmp_path / "corrupt.m4a", 75)
    await service.close()


@pytest.mark.asyncio
async def test_high_rss_rejects_full_music_before_starting_source_child(tmp_path, monkeypatch):
    from app import audio_resources
    monkeypatch.setattr(full_music, "audio_memory_available", audio_resources.audio_memory_available)
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    monkeypatch.setattr(audio_resources, "_children_memory", lambda **kwargs: (0, 0))
    rss = [211968]
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: f"VmRSS: {rss[0]} kB\n")
    monkeypatch.setattr(audio_resources, "_release_unused_memory", lambda: None)
    service = FullMusicService(settings(tmp_path), None)
    service._prepare_audio = AsyncMock()
    sender = bot()
    with pytest.raises(FullMusicBusy):
        await service.send(sender, match(), 1, 10)
    service._prepare_audio.assert_not_awaited()
    sender.send_audio.assert_not_awaited()
    assert not service._inflight and not service._work_slots.locked()
    rss[0] = 175 * 1024
    async def prepare(expected, directory, **metadata):
        path = directory / "verified.m4a"
        path.write_bytes(b"verified")
        return path, 205, "sMcWOaJFuw0"
    service._prepare_audio.side_effect = prepare
    await service.send(sender, match(), 1, 11)
    sender.send_audio.assert_awaited_once()
    await service.close()


@pytest.mark.asyncio
async def test_subprocess_output_bound_kills_worker_and_cancellation_reaps_tree(monkeypatch):
    process = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"too much"])),
                              returncode=None, wait=AsyncMock(return_value=0))
    monkeypatch.setattr(full_music.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    kill = AsyncMock()
    monkeypatch.setattr(full_music, "_kill_tree", kill)
    with pytest.raises(FullMusicError, match="kutilmagan"):
        await full_music._run_process("worker", stdout_limit=2)
    kill.assert_awaited_once_with(process)
    entered = asyncio.Event()

    async def block(*args):
        entered.set()
        await asyncio.Event().wait()

    process.stdout.read = AsyncMock(side_effect=block)
    kill.reset_mock()
    task = asyncio.create_task(full_music._run_process("worker"))
    await entered.wait(); task.cancel()
    assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
    kill.assert_awaited_once_with(process)


def test_source_worker_search_is_anonymous_bounded_and_returns_no_stream_urls(monkeypatch):
    import yt_dlp
    options = []

    class Downloader:
        def __init__(self, opts, *, auto_init):
            assert auto_init is False
            options.append(opts)
        def add_info_extractor(self, extractor):
            assert extractor.IE_NAME in {"youtube", "youtube:search"}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def extract_info(self, query, download):
            assert query.startswith("ytsearch12:") and download is False
            return {"entries": [{"id": "sMcWOaJFuw0", "title": "Carefree", "duration": 205,
                                 "url": "https://signed-secret-url.test", "channel": "Kevin MacLeod"}]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Downloader)
    result = source_search("Kevin MacLeod Carefree")
    assert result["entries"][0]["id"] == "sMcWOaJFuw0"
    assert "url" not in result["entries"][0]
    assert options[0]["cookiefile"] is None and options[0]["proxy"] == ""
    assert options[0]["remote_components"] == set()
    assert options[0]["retries"] == 0


def test_isolated_source_bootstrap_loads_only_the_installed_package():
    package = Path(importlib.util.find_spec("yt_dlp").origin).parent
    worker = Path(full_music.__file__).with_name("full_music_source.py")
    code = '''
import importlib.util,sys,json
spec=importlib.util.spec_from_file_location('source_worker',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
module._load_isolated_package(sys.argv[2])
print(json.dumps({'package':sys.modules['yt_dlp'].__file__,
    'optional':[name for name in ('requests','curl_cffi','numpy','shazamio') if name in sys.modules]}))
'''
    result = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(worker), str(package)],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert Path(response["package"]).parent.resolve() == package.resolve()
    assert response["optional"] == []


@pytest.mark.asyncio
async def test_source_process_disables_site_packages_and_receives_only_trusted_package_path(tmp_path, monkeypatch):
    process = AsyncMock(return_value=(0, b'{"entries":[]}'))
    monkeypatch.setattr(full_music, "_run_process", process)
    service = FullMusicService(settings(tmp_path), None)
    assert await service._source_command("search", "Song - Artist") == {"entries": []}
    args = process.await_args.args
    assert args[1:3] == ("-I", "-S")
    assert Path(args[3]).name == "full_music_source.py"
    assert args[4] == "--package" and Path(args[5]).name == "yt_dlp"
    assert args[-2:] == ("search", "Song - Artist")
    await service.close()


def test_source_worker_enforces_real_bytes_and_preview_duration(monkeypatch, tmp_path):
    import yt_dlp

    class Downloader:
        def __init__(self, opts, *, auto_init):
            assert auto_init is False
            self.options = opts
        def add_info_extractor(self, extractor):
            assert extractor.IE_NAME == "youtube"
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def extract_info(self, url, download):
            assert url == "https://www.youtube.com/watch?v=sMcWOaJFuw0"
            assert self.options["format"] == "bestaudio[ext=m4a][acodec^=mp4a]"
            assert self.options["match_filter"]({"duration": 30})
            self.options["progress_hooks"][0]({"downloaded_bytes": 2049})

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Downloader)
    with pytest.raises(ValueError, match="byte limit"):
        source_download("sMcWOaJFuw0", tmp_path / "source", 2048, 600)
    with pytest.raises(ValueError, match="video ID"):
        source_download("https://evil.test", tmp_path / "source", 2048, 600)


@pytest.mark.parametrize("changed", [None, {"ext": "webm"}, {"acodec": "opus"}, {"vcodec": "avc1"}, {"acodec": None}])
def test_source_worker_only_accepts_audio_only_m4a_aac(monkeypatch, tmp_path, changed):
    import yt_dlp
    class Downloader:
        def __init__(self, opts, *, auto_init): self.options = opts
        def add_info_extractor(self, extractor): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def extract_info(self, url, download):
            Path(self.options["outtmpl"]).write_bytes(b"bounded source")
            return {"id": "sMcWOaJFuw0", "duration": 205, "ext": "m4a", "acodec": "mp4a.40.2",
                    "vcodec": "none", **(changed or {})}
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Downloader)
    if changed:
        with pytest.raises(ValueError, match="incomplete"):
            source_download("sMcWOaJFuw0", tmp_path / "source", 2048, 600)
    else:
        assert source_download("sMcWOaJFuw0", tmp_path / "source", 2048, 600)["size"] == 14


def test_source_worker_error_categories_never_contain_extractor_secrets(monkeypatch, capsys):
    from app import full_music_source as source
    monkeypatch.setattr(sys, "argv", ["worker", "search", "query"])
    def fail(query):
        raise ValueError("HTTP Error 403: sign in to confirm https://secret.invalid/token=PRIVATE")
    monkeypatch.setattr(source, "search", fail)
    assert source.main() == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"error":"source_unavailable", "kind":"ValueError", "reason":"bot_check", "status":403}
    assert "secret" not in output and "PRIVATE" not in output
