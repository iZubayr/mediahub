"""Compatibility command: defaults to the lightweight streaming check.

The old conversion smoke test is explicitly opt-in via --offline-conversion.
It is never part of bot startup or deployment.
"""

import argparse
import asyncio
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from .config import Settings
from .errors import MediaHubError
from .video import VideoProcessor


async def check_video_tools(settings: Settings) -> bool:
    print(f"System: {platform.system()} {platform.machine()}")
    print(f"Working directory: {Path.cwd()}")
    print(f"Video quality: up to {settings.video_max_resolution}p, CRF {settings.video_crf}, preset {settings.video_preset}, up to 30 fps")
    print(f"Resources: workers={settings.worker_concurrency}, video_threads={settings.video_threads}, low_memory={settings.video_low_memory}")
    print(f"Interrupted-job detection: {settings.stuck_job_timeout_seconds}s without heartbeat; checks every 30s")
    available = True
    for name, command in (("ffmpeg", settings.ffmpeg_binary), ("ffprobe", settings.ffprobe_binary)):
        resolved = shutil.which(command)
        print(f"{name}: configured={command!r}; resolved={resolved or 'NOT FOUND'}")
        if not resolved:
            if Path(command).is_file():
                print(f"FAIL: {name} exists but is not executable; check chmod +x and mount permissions.")
            else:
                print(f"FAIL: install {name}, or set {name.upper()}_BINARY to its absolute path in .env.")
            available = False
            continue
        try:
            result = await asyncio.to_thread(
                subprocess.run, [command, "-version"], capture_output=True, text=True,
                errors="replace", timeout=10, check=True,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
            first_line = result.stdout.splitlines()
            print(first_line[0] if first_line else f"{name}: started successfully")
        except (OSError, subprocess.SubprocessError) as error:
            print(f"FAIL: {name} could not run ({type(error).__name__}); check OS/CPU build and runtime libraries.")
            available = False

    if not available:
        print("Reinstalling requirements.txt does not install these system executables.")
        return False

    # A version string alone cannot confirm libx264/AAC, filters, MP4 muxing,
    # actual subprocess execution, or write access to the service temp dir.
    stage = "TEMP_DIR write access"
    try:
        temp_root = Path(settings.temp_dir).resolve()
        temp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="tools-check-", dir=temp_root) as directory:
            assert Path(directory).resolve().is_relative_to(temp_root)
            processor = VideoProcessor(settings)
            source = Path(directory) / "sample.mp4"
            async with asyncio.timeout(60):
                stage = "sample generation (lavfi, libx264 and AAC)"
                await processor._run(
                    settings.ffmpeg_binary, "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", "0.5", "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
                    "-threads", "2", "-c:a", "aac", str(source),
                )
                stage = "mobile conversion and full decode"
                ready = await processor.prepare(source)
                stage = "output profile inspection"
                video, audio, _ = await processor._probe(ready.path)
                if not (
                    video.get("profile") == "Constrained Baseline"
                    and audio and audio.get("profile") == "LC"
                ):
                    print("FAIL: generated video/audio profiles do not meet the mobile requirements.")
                    return False
    except (MediaHubError, OSError, TimeoutError) as error:
        print(f"FAIL: {stage} ({type(error).__name__}). Check FFmpeg 5.1+, libx264/AAC support and TEMP_DIR permissions.")
        return False
    print("OK: ffmpeg + ffprobe + H.264 Baseline/AAC-LC conversion + temp directory.")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline-conversion", action="store_true", help="Run the legacy FFmpeg smoke test; not needed by the bot")
    if not parser.parse_args().offline_conversion:
        from .check_runtime import main as check_stream
        check_stream()
        return
    try:
        settings = Settings()
    except ValueError:
        print("FAIL: settings could not be loaded. Check .env; no credentials were printed.")
        raise SystemExit(1)
    raise SystemExit(0 if asyncio.run(check_video_tools(settings)) else 1)


if __name__ == "__main__":
    main()
