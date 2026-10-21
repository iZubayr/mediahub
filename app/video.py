"""Legacy offline conversion utility. Never used by the streaming bot."""

import asyncio
from dataclasses import dataclass
from fractions import Fraction
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import time

from .config import Settings
from .audio import audio_ffmpeg_binary
from .errors import MediaTooLarge, UnsupportedMedia
from .logging_config import current_rss_mb


logger = logging.getLogger(__name__)


def _ratio(value: object, default: Fraction = Fraction(0)) -> Fraction:
    try:
        return Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return default


def _rotation(video: dict) -> int:
    for side_data in video.get("side_data_list", []):
        if "rotation" in side_data:
            return int(side_data["rotation"]) % 360
    return int(video.get("tags", {}).get("rotate", 0)) % 360


def _mobile_geometry(video: dict, max_resolution: int = 1080) -> tuple[int, int]:
    """Fit within landscape/portrait Full HD, without upscaling or stretching."""
    sar = _ratio(video.get("sample_aspect_ratio"), Fraction(1))
    if sar <= 0:
        sar = Fraction(1)
    width, height = float(video["width"] * sar), float(video["height"])
    if _rotation(video) in {90, 270}:
        width, height = height, width
    scale = min(1.0, (max_resolution * 16 / 9) / max(width, height), max_resolution / min(width, height))
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)


def _mobile_frame_rate(video: dict) -> Fraction:
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate"))
    return min(fps, Fraction(30)) if fps > 0 else Fraction(30)


def _mobile_level(width: int, height: int) -> int:
    # Level 3.1 covers 3600 macroblocks/frame at <=30 fps; Full HD needs 4.0.
    return 31 if math.ceil(width / 16) * math.ceil(height / 16) <= 3600 else 40


def _can_copy_video(video: dict, max_resolution: int = 1080) -> bool:
    # A desktop software decoder accepting H.264 says little about a
    # phone's hardware decoder. Only keep a conservative mobile profile;
    # High/Main, B-frames and excessive levels need real re-encoding.
    fps = _ratio(video.get("avg_frame_rate"))
    width, height = _mobile_geometry(video, max_resolution)
    return (
        video.get("codec_name") == "h264"
        and video.get("codec_tag_string") == "avc1"
        and video.get("profile") in {"Baseline", "Constrained Baseline"}
        and video.get("pix_fmt") == "yuv420p"
        and 0 < video.get("level", 0) <= _mobile_level(width, height)
        and video.get("has_b_frames") == 0
        and video.get("field_order") == "progressive"
        and _rotation(video) == 0
        and _ratio(video.get("sample_aspect_ratio"), Fraction(1)) == 1
        and (width, height) == (video["width"], video["height"])
        and 0 < fps <= 30
        and fps == _ratio(video.get("r_frame_rate"))
        and _ratio(video.get("start_time"), Fraction(-1)) == 0
        and 0 < _ratio(video.get("bit_rate")) <= 12_000_000
    )


def _video_maxrate(max_bytes: int, duration: float, audio_bitrate: int, level: int) -> int:
    # Reserve space for audio, the MP4 index and an initial VBV burst. CRF
    # retains detail where possible, but a longer video must still fit in
    # Telegram's configured file limit. -fs and duration checks stay as guards.
    budget = int(max_bytes * 8 * 0.95 / (duration + 2) - audio_bitrate)
    if budget < 64_000:
        raise MediaTooLarge("Video juda uzun: sifatli tayyorlash uchun fayl hajmi limiti yetarli emas.")
    return min(8_000_000 if level == 31 else 12_000_000, budget)


@dataclass(slots=True)
class PreparedVideo:
    path: Path
    width: int
    height: int
    duration: int


class VideoProcessor:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Bound CPU/RAM usage independently of the network worker pool.
        self._slots = asyncio.Semaphore(1)

    async def _run(self, *args: str) -> bytes:
        tool = "ffprobe" if args[0] == self.settings.ffprobe_binary else "ffmpeg"
        if tool == "ffmpeg" and args[0].strip().casefold() == "bundled":
            args = (audio_ffmpeg_binary(self.settings), *args[1:])
        started = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
        except OSError as error:
            logger.error("video_tool_start_failed tool=%s error=%s errno=%s", tool, type(error).__name__, error.errno)
            if isinstance(error, FileNotFoundError):
                detail = f"Serverda {tool} topilmadi. {tool.upper()}_BINARY yo‘lini tekshiring yoki FFmpeg paketini o‘rnating."
            elif isinstance(error, PermissionError):
                detail = f"Serverda {tool} dasturini ishga tushirishga ruxsat yo‘q. Faylning bajarish ruxsatini tekshiring."
            else:
                detail = f"Serverda {tool} ishga tushmadi. Server tizimi/arxitekturasiga mos FFmpeg o‘rnating."
            raise UnsupportedMedia(detail) from None
        logger.info("video_tool_started tool=%s pid=%s python_rss_mb=%s", tool, process.pid, current_rss_mb())
        try:
            output, _ = await process.communicate()
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        logger.info("video_tool_finished tool=%s pid=%s code=%s seconds=%.2f", tool, process.pid, process.returncode, time.monotonic() - started)
        if process.returncode is not None and process.returncode < 0:
            raise UnsupportedMedia(
                "Server video tekshiruvi yoki tayyorlash jarayonini majburan to‘xtatdi. "
                "Serverning RAM/resurs limitlarini tekshirish kerak."
            )
        if process.returncode:
            raise UnsupportedMedia(
                "Video fayli buzilgan yoki to‘liq yuklanmagan. Havolani qayta yuboring."
            )
        return output

    async def _probe(self, path: Path) -> tuple[dict, dict | None, float]:
        output = await self._run(
            self.settings.ffprobe_binary, "-v", "error", "-threads", str(self.settings.video_threads), "-protocol_whitelist", "file",
            "-show_streams", "-show_format", "-of", "json", str(path),
        )
        try:
            info = json.loads(output)
            video = next(s for s in info["streams"] if s.get("codec_type") == "video")
            audio = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
            duration = float(info.get("format", {}).get("duration") or video.get("duration") or 0)
            if not math.isfinite(duration) or duration <= 0 or not video.get("width") or not video.get("height"):
                raise ValueError
        except (ValueError, KeyError, StopIteration, TypeError):
            raise UnsupportedMedia("Yaroqli video oqimi topilmadi. Boshqa havola yuboring.") from None
        return video, audio, duration

    async def prepare(self, source: Path) -> PreparedVideo:
        target = source.with_name(source.stem + ".telegram.mp4")
        async with self._slots:
            try:
                async with asyncio.timeout(self.settings.video_processing_timeout_seconds):
                    video, audio, source_duration = await self._probe(source)
                    copy_video = _can_copy_video(video, self.settings.video_max_resolution)
                    width, height = _mobile_geometry(video, self.settings.video_max_resolution)
                    frame_rate = _mobile_frame_rate(video)
                    level = _mobile_level(width, height)
                    threads = str(self.settings.video_threads)
                    logger.info(
                        "video_prepare_started mode=%s width=%s height=%s seconds=%.2f crf=%s preset=%s threads=%s low_memory=%s",
                        "copy" if copy_video else "encode", width, height, source_duration,
                        self.settings.video_crf, self.settings.video_preset, threads, self.settings.video_low_memory,
                    )
                    copy_audio = (
                        audio and audio.get("codec_name") == "aac" and audio.get("profile") == "LC"
                        and audio.get("channels", 0) in {1, 2}
                        and audio.get("sample_rate") in {"44100", "48000"}
                    )
                    audio_bitrate = (
                        max(256_000, int(_ratio(audio.get("bit_rate"))))
                        if copy_audio else 192_000 if audio else 0
                    )
                    args = [
                        self.settings.ffmpeg_binary, "-nostdin", "-hide_banner", "-v", "error",
                        "-xerror", "-y", "-fflags", "+genpts", "-protocol_whitelist", "file",
                        "-threads", threads, "-filter_threads", "1", "-filter_complex_threads", "1", "-i", str(source),
                        "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
                    ]
                    if copy_video:
                        args += ["-c:v", "copy"]
                    else:
                        maxrate = _video_maxrate(self.settings.max_media_size_bytes, source_duration, audio_bitrate, level)
                        args += [
                            "-c:v", "libx264", "-preset", self.settings.video_preset, "-crf", str(self.settings.video_crf),
                            "-profile:v", "baseline", "-level:v", f"{level / 10:.1f}", "-pix_fmt", "yuv420p",
                            "-bf", "0", "-refs", "1", "-g", str(max(1, round(frame_rate * 2))),
                            "-maxrate", str(maxrate), "-bufsize", str(maxrate), "-tag:v", "avc1",
                            "-vf", f"scale={width}:{height}:flags=lanczos,setsar=1,fps={frame_rate}",
                            "-fps_mode", "cfr", "-threads", threads,
                        ]
                        if self.settings.video_low_memory:
                            # x264's fast preset otherwise buffers dozens of
                            # Full HD frames for lookahead. Keep CRF/resolution,
                            # but avoid that RAM spike on shared hosting.
                            args += ["-x264-params", "rc-lookahead=0:sync-lookahead=0:mbtree=0"]
                    args += ["-c:a", "copy"] if copy_audio else [
                        "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192k", "-ac", "2", "-ar", "48000",
                    ]
                    args += [
                        "-avoid_negative_ts", "make_zero", "-video_track_timescale", "90000",
                        "-movflags", "+faststart", "-fs", str(self.settings.max_media_size_bytes + 1), str(target),
                    ]
                    await self._run(*args)
                    if target.stat().st_size > self.settings.max_media_size_bytes:
                        raise MediaTooLarge("Tayyorlangan video Telegram fayl hajmi limitidan katta.")
                    # Probe alone does not detect damaged packets later in a file.
                    # Decode the complete result before claiming it is playable.
                    await self._run(
                        self.settings.ffmpeg_binary, "-nostdin", "-v", "error", "-xerror",
                        "-err_detect", "explode", "-protocol_whitelist", "file", "-threads", threads,
                        "-filter_threads", "1", "-filter_complex_threads", "1",
                        "-i", str(target), "-map", "0:v:0", "-map", "0:a:0?", "-threads", threads, "-f", "null", "-",
                    )
                    ready, _, duration = await self._probe(target)
                    if duration < source_duration - max(0.25, source_duration * 0.01):
                        raise UnsupportedMedia("Video to‘liq tayyorlanmadi. Havolani qayta yuboring.")
                    return PreparedVideo(target, int(ready["width"]), int(ready["height"]), math.ceil(duration))
            except TimeoutError:
                target.unlink(missing_ok=True)
                raise UnsupportedMedia("Video tayyorlash vaqti tugadi. Qisqaroq video bilan qayta urinib ko‘ring.") from None
            except BaseException:
                target.unlink(missing_ok=True)
                raise
