"""Validate and prepare local videos before Telegram sees any bytes."""

import asyncio
from dataclasses import dataclass
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import subprocess

from .config import Settings
from .errors import MediaTooLarge, UnsupportedMedia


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


def _mobile_geometry(video: dict) -> tuple[int, int]:
    """Fit the displayed image into landscape/portrait 720p without stretching."""
    sar = _ratio(video.get("sample_aspect_ratio"), Fraction(1))
    if sar <= 0:
        sar = Fraction(1)
    width, height = float(video["width"] * sar), float(video["height"])
    if _rotation(video) in {90, 270}:
        width, height = height, width
    scale = min(1.0, 1280 / max(width, height), 720 / min(width, height))
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)


def _mobile_frame_rate(video: dict) -> Fraction:
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate"))
    return min(fps, Fraction(30)) if fps > 0 else Fraction(30)


def _can_copy_video(video: dict) -> bool:
    # A desktop software decoder accepting H.264 says little about a
    # phone's hardware decoder. Only keep a conservative mobile profile;
    # High/Main, B-frames and excessive levels need real re-encoding.
    fps = _ratio(video.get("avg_frame_rate"))
    return (
        video.get("codec_name") == "h264"
        and video.get("codec_tag_string") == "avc1"
        and video.get("profile") in {"Baseline", "Constrained Baseline"}
        and video.get("pix_fmt") == "yuv420p"
        and 0 < video.get("level", 0) <= 31
        and video.get("has_b_frames") == 0
        and video.get("field_order") == "progressive"
        and _rotation(video) == 0
        and _ratio(video.get("sample_aspect_ratio"), Fraction(1)) == 1
        and _mobile_geometry(video) == (video["width"], video["height"])
        and 0 < fps <= 30
        and fps == _ratio(video.get("r_frame_rate"))
        and _ratio(video.get("start_time"), Fraction(-1)) == 0
        and 0 < _ratio(video.get("bit_rate")) <= 8_000_000
    )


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
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
        except OSError:
            raise UnsupportedMedia(
                "Video tekshiruvi ishga tushmadi. Serverda FFmpeg va ffprobe o‘rnatilganini tekshiring."
            ) from None
        try:
            output, _ = await process.communicate()
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        if process.returncode:
            raise UnsupportedMedia(
                "Video fayli buzilgan yoki to‘liq yuklanmagan. Havolani qayta yuboring."
            )
        return output

    async def _probe(self, path: Path) -> tuple[dict, dict | None, float]:
        output = await self._run(
            self.settings.ffprobe_binary, "-v", "error", "-protocol_whitelist", "file",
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
                    copy_video = _can_copy_video(video)
                    width, height = _mobile_geometry(video)
                    frame_rate = _mobile_frame_rate(video)
                    args = [
                        self.settings.ffmpeg_binary, "-nostdin", "-hide_banner", "-v", "error",
                        "-xerror", "-y", "-fflags", "+genpts", "-protocol_whitelist", "file",
                        "-threads", "2", "-i", str(source),
                        "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
                    ]
                    if copy_video:
                        args += ["-c:v", "copy"]
                    else:
                        args += [
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                            "-profile:v", "baseline", "-level:v", "3.1", "-pix_fmt", "yuv420p",
                            "-bf", "0", "-refs", "1", "-g", str(max(1, round(frame_rate * 2))),
                            "-maxrate", "8M", "-bufsize", "8M", "-tag:v", "avc1",
                            "-vf", f"scale={width}:{height}:flags=lanczos,setsar=1,fps={frame_rate}",
                            "-fps_mode", "cfr", "-threads", "2", "-filter_threads", "1",
                        ]
                    copy_audio = (
                        audio and audio.get("codec_name") == "aac" and audio.get("profile") == "LC"
                        and audio.get("channels", 0) in {1, 2}
                        and audio.get("sample_rate") in {"44100", "48000"}
                    )
                    args += ["-c:a", "copy"] if copy_audio else [
                        "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ac", "2", "-ar", "48000",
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
                        "-err_detect", "explode", "-protocol_whitelist", "file", "-threads", "2",
                        "-i", str(target), "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-",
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
