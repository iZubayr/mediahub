"""Offline full-song validation/sample benchmark against a saved Git revision.

Each mode runs in a fresh child, allowing Linux to report its FFmpeg CPU and
child peak RSS separately. Peak RSS includes interpreter startup memory;
it is not the bot's RAM or FFmpeg-only memory. Network timing is excluded.
"""

import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(*args):
    options = {"capture_output": True, "check": True, "timeout": 120}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(list(map(str, args)), **options).stdout


def usage():
    try:
        import resource
        value = resource.getrusage(resource.RUSAGE_CHILDREN)
        return value.ru_utime + value.ru_stime, value.ru_maxrss
    except ImportError:
        return None, None


async def worker(args):
    from app import full_music
    from app.config import Settings
    from app.music import MusicService
    settings = Settings(_env_file=None)
    recognizer = MusicService(settings)
    module = full_music
    with TemporaryDirectory(prefix="full-audio-bench-") as temporary:
        folder = Path(temporary)
        if args.mode == "baseline":
            source = run("git", "-C", args.repository, "show", args.baseline + ":app/full_music.py")
            saved = folder / "baseline.py"
            saved.write_bytes(source)
            spec = importlib.util.spec_from_file_location("app._full_music_benchmark_baseline", saved)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        service = module.FullMusicService(settings, recognizer)
        count, real_spawn = [0], asyncio.create_subprocess_exec

        async def spawn(*values, **kwargs):
            count[0] += 1
            return await real_spawn(*values, **kwargs)

        asyncio.create_subprocess_exec = spawn
        times = []
        cpu_before, _ = usage()
        try:
            for index in range(args.rounds):
                target = folder / f"audio-{index}.m4a"
                samples = [folder / f"sample-{index}-{slot}.wav" for slot in range(2)]
                started = perf_counter()
                if args.mode == "baseline":
                    await service._convert_audio(args.input, target, args.duration)
                    for offset, sample in zip((20, min(60, args.duration-12)), samples):
                        assert await recognizer._extract_segment(target, sample, offset)
                else:
                    await service._convert_audio(args.input, target, args.duration, samples=samples)
                    assert service._valid_samples(samples)
                times.append(perf_counter() - started)
                for path in samples:
                    path.unlink()
            cpu_after, peak = usage()
        finally:
            asyncio.create_subprocess_exec = real_spawn
            await service.close()
            await recognizer.close()
        binary = full_music.audio_ffmpeg_binary(settings)
        assert run(binary, "-v", "error", "-i", args.input, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-") == run(
            binary, "-v", "error", "-i", target, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-")
        return {"mode": args.mode, "seconds": times, "median_seconds": median(times),
                "ffmpeg_processes_per_round": count[0] / args.rounds,
                "ffmpeg_cpu_seconds": cpu_after-cpu_before if cpu_after is not None else None,
                "peak_child_rss_kib": peak if platform.system() == "Linux" else None,
                "aac_packets_identical": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--mode", choices=("baseline", "optimized"))
    parser.add_argument("--input", type=Path)
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--baseline", default="ae9ee4667367e6e44eaae78d00825eaeecc12f86")
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 60 <= args.duration <= 600 or not 1 <= args.rounds <= 10:
        parser.error("duration must be 60-600; rounds must be 1-10")
    if args.worker:
        print(json.dumps(asyncio.run(worker(args))))
        return
    # Keep the coordinator light: app.audio also imports the Telegram and
    # downloader stacks, which the active worker already loads separately.
    import imageio_ffmpeg
    with TemporaryDirectory(prefix="full-audio-fixture-") as temporary:
        source = args.input
        if source is None:
            source = Path(temporary) / "source.m4a"
            binary = imageio_ffmpeg.get_ffmpeg_exe()
            run(binary, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                "-t", args.duration, "-ac", "2", "-c:a", "aac", "-b:a", "128k", "-threads", "1", source)
        results = {}
        for mode in ("baseline", "optimized"):
            value = json.loads(run(sys.executable, Path(__file__), "--worker", "--mode", mode, "--input", source,
                "--repository", args.repository, "--baseline", args.baseline, "--duration", args.duration, "--rounds", args.rounds))
            results[mode] = value
        results.update(scope="Offline generated stereo AAC: full validation and two 12s samples; no provider/network timing",
            duration_seconds=args.duration, platform=platform.system(),
            speedup=results["baseline"]["median_seconds"]/results["optimized"]["median_seconds"])
    report = json.dumps(results, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
