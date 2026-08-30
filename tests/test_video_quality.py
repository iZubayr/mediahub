import os
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.errors import MediaTooLarge
from app.video import VideoProcessor, _video_maxrate


def ffmpeg(*args):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", *args], check=True,
        capture_output=True, timeout=30,
        **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
    ).stdout


@pytest.fixture
def video_tools():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/ffprobe required")


@pytest.mark.asyncio
async def test_mobile_compatible_full_hd_is_copied_without_quality_loss(tmp_path, video_tools):
    source = tmp_path / "baseline.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30", "-t", "0.5",
        "-c:v", "libx264", "-profile:v", "baseline", "-level:v", "4.0", "-crf", "22",
        "-preset", "veryfast", "-threads", "2", "-pix_fmt", "yuv420p", "-bf", "0", str(source),
    )
    processor = VideoProcessor(Settings())
    ready = await processor.prepare(source)

    def stream_hash(path):
        return ffmpeg("-i", str(path), "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-hash", "sha256", "-")

    assert (ready.width, ready.height) == (1920, 1080)
    assert stream_hash(source) == stream_hash(ready.path)


@pytest.mark.asyncio
async def test_quality_encoding_fits_small_limit_without_truncation(tmp_path, video_tools):
    source = tmp_path / "detailed.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3",
        "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-threads", "2",
        "-c:a", "aac", str(source),
    )
    settings = Settings(MAX_MEDIA_SIZE_MB=1)
    processor = VideoProcessor(settings)
    ready = await processor.prepare(source)
    video, audio, duration = await processor._probe(ready.path)
    assert ready.path.stat().st_size <= settings.max_media_size_bytes
    assert 2.95 <= duration <= 3.1
    assert video["profile"] == "Constrained Baseline" and audio["profile"] == "LC"


def test_budget_reserves_audio_and_container_and_rejects_impossible_duration():
    limit, duration, audio = 50 * 1024 * 1024, 300, 256_000
    maxrate = _video_maxrate(limit, duration, audio, 40)
    assert (maxrate + audio) * (duration + 2) < limit * 8
    with pytest.raises(MediaTooLarge):
        _video_maxrate(1024, duration, audio, 40)


def test_quality_settings_load_from_service_environment(monkeypatch):
    monkeypatch.setenv("VIDEO_MAX_RESOLUTION", "1080")
    monkeypatch.setenv("VIDEO_CRF", "18")
    monkeypatch.setenv("VIDEO_PRESET", "fast")
    settings = Settings()
    assert settings.video_max_resolution == 1080 and settings.video_crf == 18
    assert settings.video_preset == "fast"


@pytest.mark.parametrize("setting", [
    {"VIDEO_MAX_RESOLUTION": 2160}, {"VIDEO_CRF": 0}, {"VIDEO_CRF": 50}, {"VIDEO_PRESET": "placebo"},
])
def test_unsafe_or_unbounded_quality_settings_are_rejected(setting):
    with pytest.raises(ValidationError):
        Settings(**setting)
