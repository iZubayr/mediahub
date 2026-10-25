"""Reproducible offline MP3-vs-M4A preparation benchmark, with packet checks.

Run: python scripts/benchmark_audio.py --output artifacts/audio-speed.json
No provider, Telegram account, API key or developer .env is used.
"""

import argparse
import asyncio
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.audio import audio_ffmpeg_binary, extract_audio, prepare_audio_file
from app.config import Settings


def run(binary, *args):
    options = {"capture_output": True, "check": True, "timeout": 120}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run([binary, "-nostdin", "-v", "error", *map(str, args)], **options).stdout


async def benchmark(duration, rounds):
    settings = Settings(_env_file=None)
    binary = audio_ffmpeg_binary(settings)
    old, new = [], []
    with TemporaryDirectory(prefix="mediahub-audio-benchmark-") as folder:
        directory = Path(folder)
        source = directory / "fixture.mp4"
        run(binary, "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=15",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", duration,
            "-c:v", "libx264", "-threads", "1", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", source)
        for index in range(rounds):
            # Alternate order to reduce the effect of a warm file cache.
            for mode in (("mp3", "copy") if index % 2 == 0 else ("copy", "mp3")):
                started = perf_counter()
                if mode == "mp3":
                    await extract_audio(source, directory / f"old-{index}.mp3", settings)
                    old.append(perf_counter() - started)
                else:
                    target = await prepare_audio_file(source, directory, settings, stem=f"new-{index}")
                    new.append(perf_counter() - started)
                    assert target.suffix == ".m4a"
        source_hash = run(binary, "-i", source, "-map", "0:a:0", "-c:a", "copy",
                          "-f", "hash", "-hash", "sha256", "-")
        output_hash = run(binary, "-i", target, "-map", "0:a:0", "-c:a", "copy",
                          "-f", "hash", "-hash", "sha256", "-")
        assert source_hash == output_hash
        run(binary, "-xerror", "-i", target, "-map", "0:a:0", "-f", "null", "-")
        return {"scope": "Offline generated fixture; excludes queue, providers and Telegram network",
                "platform": platform.system(), "python": platform.python_version(),
                "duration_seconds": duration, "rounds": rounds,
                "source_bytes": source.stat().st_size, "output_bytes": target.stat().st_size,
                "mp3_seconds": old, "m4a_copy_seconds": new,
                "mp3_median_seconds": median(old), "m4a_copy_median_seconds": median(new),
                "preparation_speedup": median(old) / median(new), "aac_packets_identical": True,
                "output_decodes": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=120, help="Fixture seconds (1-600)")
    parser.add_argument("--rounds", type=int, default=3, help="Measured rounds (1-10)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 1 <= args.duration <= 600 or not 1 <= args.rounds <= 10:
        parser.error("duration must be 1-600 and rounds must be 1-10")
    result = asyncio.run(benchmark(args.duration, args.rounds))
    report = json.dumps(result, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
