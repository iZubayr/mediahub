from unittest.mock import AsyncMock

import pytest

from app.full_music import _run_process
from app.music import MusicRecognitionError, MusicService
from app.music_recognize_worker import recognize
from app.config import Settings


@pytest.mark.asyncio
async def test_native_child_returns_only_the_validated_recognition_contract(monkeypatch, tmp_path):
    run = AsyncMock(return_value=(0, b'{"matches":[{}],"track":{"title":"Song","subtitle":"Artist","key":"123","trackadamid":"456"}}'))
    monkeypatch.setattr("app.full_music._run_process", run)
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    match = await service._recognize_file(tmp_path / "sample.wav")
    assert match.shazam_key == "123" and match.apple_music_id == "456"
    assert run.await_args.args[1:3] == ("-m", "app.music_recognize_worker")
    assert service._shazam is None and service._http is None
    await service.close()


@pytest.mark.asyncio
async def test_native_child_failure_does_not_expose_provider_diagnostics(monkeypatch, tmp_path):
    monkeypatch.setattr("app.full_music._run_process", AsyncMock(return_value=(2, b'PRIVATE ERROR')))
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    with pytest.raises(MusicRecognitionError, match="vaqtincha") as failure:
        await service._recognize_file(tmp_path / "sample.wav")
    assert "PRIVATE" not in str(failure.value)
    await service.close()


@pytest.mark.asyncio
async def test_oversize_segment_rejected_before_loading_native_dependencies(tmp_path):
    source = tmp_path / "large.wav"
    source.write_bytes(b"x" * (512 * 1024 + 1))
    with pytest.raises(ValueError, match="limit"):
        await recognize(source)
