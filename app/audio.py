"""Bounded per-post audio extraction; ordinary media keeps streaming."""

import asyncio
import os
from pathlib import Path
import shutil
import subprocess

import aiofiles
import httpx
from aiogram import Bot

from .config import Settings
from .audio_timing import audio_stage
from .audio_resources import guard_audio_process
from .downloader import MediaItem
from .errors import MediaTooLarge, UnsupportedMedia
from .streaming import StreamingInputFile


def audio_ffmpeg_binary(settings: Settings) -> str:
    configured = settings.ffmpeg_binary.strip()
    if configured.casefold() == "bundled":
        # Use the dependency's platform-specific executable even when the
        # host happens to have a much larger system FFmpeg installation.
        try:
            import imageio_ffmpeg
            package_binaries = Path(imageio_ffmpeg.__file__).resolve().parent / "binaries"
            binary = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
            # The public resolver also accepts IMAGEIO_FFMPEG_EXE, Conda and
            # PATH fallbacks. Bundled mode must stay inside the package.
            if binary.is_relative_to(package_binaries) and binary.is_file() and os.access(binary, os.X_OK):
                return str(binary)
        except Exception as error:
            raise UnsupportedMedia(
                "Bundled audio vositasi topilmadi. imageio-ffmpeg paketini qayta o‘rnating."
            ) from error
        raise UnsupportedMedia(
            "Bundled audio vositasi topilmadi. imageio-ffmpeg paketini qayta o‘rnating."
        )

    binary = shutil.which(configured)
    if binary:
        return binary
    raise UnsupportedMedia("Audio vositasi topilmadi. Admin FFMPEG_BINARY sozlamasini tekshirsin.")


async def extract_audio(source: Path, target: Path, settings: Settings) -> None:
    await _extract(source, target, settings, copy=False)


async def _extract(source: Path, target: Path, settings: Settings, *, copy: bool) -> None:
    codec = ["-c:a", "copy", "-movflags", "+faststart", "-f", "ipod"] if copy else [
        "-c:a", "libmp3lame", "-b:a", "192k"]
    # Copy packets and decode a second output to null in the same process.
    # This retains corruption checks without the cost of MP3 encoding or
    # another FFmpeg startup; neither output decodes any video frames.
    validation = ["-map", "0:a:0", "-vn", "-sn", "-dn", "-threads", "1",
                  "-c:a", "pcm_s16le", "-f", "null", "-"] if copy else []
    process = await asyncio.create_subprocess_exec(
        audio_ffmpeg_binary(settings), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
        "-y", "-protocol_whitelist", "file,pipe", "-threads", "1", "-i", str(source),
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1",
        "-threads", "1", *codec,
        "-fs", str(settings.max_media_size_bytes + 65536), str(target), *validation,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        **({"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}),
    )
    try:
        async with guard_audio_process(process, "post_audio"), asyncio.timeout(settings.video_processing_timeout_seconds):
            returncode = await process.wait()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if target.is_file() and target.stat().st_size > settings.max_media_size_bytes:
        raise MediaTooLarge(f"Audio fayl {settings.max_media_size_mb} MB limitidan katta.")
    if returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise UnsupportedMedia("Bu havoladagi mediadan audio topilmadi yoki ovozni ajratib bo‘lmadi.")


async def prepare_audio_file(source: Path, directory: Path, settings: Settings, *, stem="audio") -> Path:
    """Copy M4A-compatible packets; encode MP3 only for other source codecs."""
    target = directory / f"{stem}.m4a"
    try:
        with audio_stage("post", "m4a_copy"):
            await _extract(source, target, settings, copy=True)
        return target
    except UnsupportedMedia:
        # An unsupported M4A codec is expected to use the established MP3
        # path. Size violations and cancellation must never trigger a retry.
        target.unlink(missing_ok=True)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    target = directory / f"{stem}.mp3"
    try:
        with audio_stage("post", "mp3_encode"):
            await extract_audio(source, target, settings)
        return target
    except BaseException:
        target.unlink(missing_ok=True)
        raise


async def prepare_audio(
    bot: Bot, client: httpx.AsyncClient, item: MediaItem, settings: Settings,
    directory: Path, index: int,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / f"source-{index}.media"
    # Reuse the existing validated relay reader: size, completeness, content
    # type, identity encoding and signed-URL-safe errors have the same guards.
    try:
        with audio_stage("post", "source_download"):
            async with asyncio.timeout(settings.download_timeout_seconds):
                async with aiofiles.open(source, "wb") as stream:
                    async for chunk in StreamingInputFile(item, settings, client).read(bot):
                        await stream.write(chunk)
        return await prepare_audio_file(source, directory, settings, stem=f"audio-{index}")
    except TimeoutError:
        raise UnsupportedMedia("Audioni tayyorlash vaqti tugadi. Keyinroq qayta urinib ko‘ring.") from None
    finally:
        source.unlink(missing_ok=True)
