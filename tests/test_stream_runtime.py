import asyncio
import subprocess
import sys
from unittest.mock import Mock

import pytest

from app.check_runtime import check_runtime


@pytest.mark.parametrize("strict", [False, True])
def test_runtime_reports_the_selected_full_audio_mode(capsys, strict):
    check_runtime(Settings(_env_file=None, MUSIC_FULL_VERIFY_IDENTITY=strict))
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("Full music:"))
    assert ("two Shazam identity checks" in line) is strict
    assert ("no repeated Shazam checks" in line) is not strict
from app.config import Settings


def test_missing_ffmpeg_and_unwritable_temp_do_not_block_stream_check(tmp_path, monkeypatch, capsys):
    forbidden = Mock(side_effect=AssertionError("Stream check must not run processes"))
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    target = tmp_path / "file-not-directory"
    target.write_text("keep")
    settings = Settings(TELEGRAM_BOT_TOKEN="private-token", DATABASE_URL="private-database",
                        PUBLIC_BASE_URL="https://bot.example", TELEGRAM_WEBHOOK_SECRET="a" * 32,
                        FFMPEG_BINARY="nonexistent", FFPROBE_BINARY="nonexistent", TEMP_DIR=str(target))
    assert check_runtime(settings)
    output = capsys.readouterr().out
    assert "not required" in output and "disabled" in output
    assert "private-token" not in output and "private-database" not in output
    assert target.read_text() == "keep"
    forbidden.assert_not_called()


def test_legacy_command_defaults_to_stream_check(monkeypatch):
    from app import check_video_tools

    monkeypatch.setattr(sys, "argv", ["check_video_tools"])
    stream_main = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr("app.check_runtime.main", stream_main)
    forbidden = Mock(side_effect=AssertionError("No conversion"))
    monkeypatch.setattr(check_video_tools, "check_video_tools", forbidden)
    with pytest.raises(SystemExit) as caught:
        check_video_tools.main()
    assert caught.value.code == 0
    stream_main.assert_called_once()
    forbidden.assert_not_called()


def test_runtime_check_reports_concurrency_and_warns_about_stale_recovery(capsys):
    assert check_runtime(Settings(TELEGRAM_BOT_TOKEN="x", DATABASE_URL="x", PUBLIC_BASE_URL="https://bot.example", TELEGRAM_WEBHOOK_SECRET="a" * 32, WORKER_CONCURRENCY=4, STUCK_JOB_TIMEOUT_SECONDS=600))
    output = capsys.readouterr().out
    assert "Media slots: 4" in output
    assert "no idle queue polling" in output
    assert "Webhook update workers:" in output
    assert "Database pool:" in output
    assert "STUCK_JOB_TIMEOUT_SECONDS=120" in output


def test_runtime_check_rejects_missing_required_config(capsys):
    assert not check_runtime(Settings())
    output = capsys.readouterr().out
    assert "TELEGRAM_BOT_TOKEN is not configured" in output and "DATABASE_URL is not configured" in output
