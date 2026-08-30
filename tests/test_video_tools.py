import errno
import shutil
from unittest.mock import AsyncMock

import pytest

from app import check_video_tools as checks
from app.config import Settings
from app.errors import UnsupportedMedia
from app.video import VideoProcessor


@pytest.mark.parametrize("tool", ["ffmpeg", "ffprobe"])
@pytest.mark.parametrize("error,expected", [
    (FileNotFoundError(errno.ENOENT, "sensitive-path"), "topilmadi"),
    (PermissionError(errno.EACCES, "sensitive-path"), "ruxsat"),
    (OSError(errno.ENOEXEC, "sensitive-path"), "arxitekturasiga"),
])
@pytest.mark.asyncio
async def test_executable_start_failures_explain_tool_without_leaking_paths(monkeypatch, tool, error, expected):
    monkeypatch.setattr("app.video.asyncio.create_subprocess_exec", AsyncMock(side_effect=error))
    with pytest.raises(UnsupportedMedia) as caught:
        await VideoProcessor(Settings())._run(tool, "-version")
    assert tool in str(caught.value) and expected in str(caught.value)
    assert "sensitive-path" not in str(caught.value)


@pytest.mark.asyncio
async def test_killed_ffmpeg_is_not_reported_as_a_corrupt_source(monkeypatch):
    from unittest.mock import MagicMock

    process = MagicMock(pid=123, returncode=-9, communicate=AsyncMock(return_value=(b"", None)))
    monkeypatch.setattr("app.video.asyncio.create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(UnsupportedMedia) as caught:
        await VideoProcessor(Settings())._run("ffmpeg", "-version")
    assert "majburan" in str(caught.value) and "buzilgan" not in str(caught.value)


@pytest.mark.asyncio
async def test_diagnostic_reports_both_missing_tools_without_touching_temp(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(checks.shutil, "which", lambda command: None)
    temp = tmp_path / "not-created"
    assert not await checks.check_video_tools(Settings(TEMP_DIR=str(temp)))
    output = capsys.readouterr().out
    assert "FFMPEG_BINARY" in output and "FFPROBE_BINARY" in output
    assert "requirements.txt does not install" in output
    assert not temp.exists()


@pytest.mark.asyncio
async def test_diagnostic_reports_unusable_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(checks.shutil, "which", lambda command: command)
    monkeypatch.setattr(checks.asyncio, "to_thread", AsyncMock(side_effect=OSError(errno.ENOEXEC, "secret")))
    assert not await checks.check_video_tools(Settings(TEMP_DIR=str(tmp_path)))
    output = capsys.readouterr().out
    assert "OS/CPU build" in output and "secret" not in output
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_diagnostic_real_conversion_and_cleanup_with_absolute_paths(tmp_path, capsys):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg and ffprobe required")
    assert await checks.check_video_tools(Settings(FFMPEG_BINARY=ffmpeg, FFPROBE_BINARY=ffprobe, TEMP_DIR=str(tmp_path)))
    assert "OK: ffmpeg + ffprobe" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_diagnostic_identifies_unwritable_temp_directory(tmp_path, monkeypatch, capsys):
    from subprocess import CompletedProcess

    monkeypatch.setattr(checks.shutil, "which", lambda command: command)
    monkeypatch.setattr(checks.asyncio, "to_thread", AsyncMock(return_value=CompletedProcess([], 0, "version\n")))
    target = tmp_path / "file-instead-of-directory"
    target.write_text("keep me")
    assert not await checks.check_video_tools(Settings(TEMP_DIR=str(target)))
    assert "TEMP_DIR write access" in capsys.readouterr().out
    assert target.read_text() == "keep me"
