"""Bounded audio extraction for /audio jobs; ordinary media keeps streaming."""

import asyncio
from pathlib import Path
import shutil
import subprocess

import aiofiles
import httpx
from aiogram import Bot

from .config import Settings
from .downloader import MediaItem
from .errors import MediaTooLarge, UnsupportedMedia
from .streaming import StreamingInputFile


def audio_ffmpeg_binary(settings: Settings) -> str:
    binary = shutil.which(settings.ffmpeg_binary)
    if binary:
        return binary
    if settings.ffmpeg_binary != "ffmpeg":
        raise UnsupportedMedia("Audio vositasi topilmadi. Admin FFMPEG_BINARY sozlamasini tekshirsin.")
    # The wheel ships FFmpeg, including on the shared Linux host. No apt or
    # runtime executable download is needed for the supported wheel platforms.
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


async def extract_audio(source: Path, target: Path, settings: Settings) -> None:
    process = await asyncio.create_subprocess_exec(
        audio_ffmpeg_binary(settings), "-nostdin", "-hide_banner", "-loglevel", "error",
        "-y", "-protocol_whitelist", "file,pipe", "-i", str(source),
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1",
        "-threads", "1", "-c:a", "libmp3lame", "-b:a", "192k",
        "-fs", str(settings.max_media_size_bytes + 65536), str(target),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        **({"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}),
    )
    try:
        async with asyncio.timeout(settings.video_processing_timeout_seconds):
            returncode = await process.wait()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise UnsupportedMedia("Bu havoladagi mediadan audio topilmadi yoki ovozni ajratib bo‘lmadi.")
    if target.stat().st_size > settings.max_media_size_bytes:
        raise MediaTooLarge(f"Audio fayl {settings.max_media_size_mb} MB limitidan katta.")


async def prepare_audio(
    bot: Bot, client: httpx.AsyncClient, item: MediaItem, settings: Settings,
    directory: Path, index: int,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / f"source-{index}.media"
    target = directory / f"audio-{index}.mp3"
    # Reuse the existing validated relay reader: size, completeness, content
    # type, identity encoding and signed-URL-safe errors have the same guards.
    try:
        async with asyncio.timeout(settings.download_timeout_seconds):
            async with aiofiles.open(source, "wb") as stream:
                async for chunk in StreamingInputFile(item, settings, client).read(bot):
                    await stream.write(chunk)
        await extract_audio(source, target, settings)
        return target
    except TimeoutError:
        raise UnsupportedMedia("Audioni tayyorlash vaqti tugadi. Keyinroq qayta urinib ko‘ring.") from None
    finally:
        source.unlink(missing_ok=True)
