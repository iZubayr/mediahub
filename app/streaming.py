"""Bounded Instagram -> Telegram relay. No media files or conversion processes."""

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from contextvars import ContextVar
from urllib.parse import urlsplit
import asyncio

import httpx
from aiogram import Bot
from aiogram.types import InputFile

from .config import STREAM_CHUNK_SIZE, Settings
from .errors import MediaHubError, MediaTooLarge, UnsupportedMedia

if TYPE_CHECKING:
    from .downloader import MediaItem


_IMAGE_SIGNATURES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")
_VIDEO_PREVIEW_ERROR = "Instagram video o‘rniga rasm qaytardi. Qayta urinib ko‘ring."


class StreamingInputFile(InputFile):
    """Read the next source chunk only when Telegram's uploader requests it.

    The caller owns the HTTP client so an early Telegram rejection also
    closes the source connection. source_error survives aiogram wrapping
    an upload-body exception in TelegramNetworkError.
    """

    def __init__(self, item: "MediaItem", settings: Settings, client: httpx.AsyncClient, *, follow_redirects: bool | None = None):
        super().__init__(filename=item.filename, chunk_size=STREAM_CHUNK_SIZE)
        self.item = item
        self.settings = settings
        self.client = client
        self.source_error: MediaHubError | None = None
        self.bytes_sent = 0
        self.follow_redirects = follow_redirects
        self._prepared = None
        self._priming = False
        self._source_headers = None

    async def read(self, bot: Bot) -> AsyncGenerator[bytes, None]:
        if self._prepared is not None:
            chunks, remaining = self._prepared
            self._prepared = None
            for chunk in chunks:
                yield chunk
            async for chunk in remaining:
                yield chunk
            return
        self.source_error = None
        self.bytes_sent = 0
        try:
            if self.item.size and self.item.size > self.settings.max_media_size_bytes:
                raise self._too_large()
            # Identity avoids decompression buffers and makes Content-Length
            # comparable with the bytes actually relayed.
            headers = httpx.Headers(self.item.headers)
            headers["Accept-Encoding"] = "identity"
            options = {} if self.follow_redirects is None else {"follow_redirects": self.follow_redirects}
            async with self.client.stream("GET", self.item.url, headers=headers, **options) as response:
                response.raise_for_status()
                if self._priming:
                    if (response.status_code != 200 or "content-length" not in response.headers
                            or response.headers.get("content-type","").split(";")[0].strip().lower() != "video/mp4"):
                        raise UnsupportedMedia("MP4 sarlavhasi noto‘g‘ri.")
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type.startswith("text/") or content_type in {"application/json", "application/xhtml+xml"}:
                    raise UnsupportedMedia("Instagram media o‘rniga xato sahifasini qaytardi. Qayta urinib ko‘ring.")
                video = self.item.media_type == "video"
                if video and content_type.startswith("image/"):
                    raise UnsupportedMedia(_VIDEO_PREVIEW_ERROR)
                if response.status_code == 206 or "content-range" in response.headers:
                    raise UnsupportedMedia("Instagram faylning faqat bir qismini qaytardi. Qayta urinib ko‘ring.")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise UnsupportedMedia("Instagram kutilmagan siqilgan javob qaytardi. Qayta urinib ko‘ring.")
                length = response.headers.get("content-length")
                if length is not None and (not length.isascii() or not length.isdecimal()):
                    raise UnsupportedMedia("Instagram media hajmini noto‘g‘ri qaytardi. Qayta urinib ko‘ring.")
                expected = int(length) if length is not None else None
                if expected is not None and expected > self.settings.max_media_size_bytes:
                    raise self._too_large()
                if self._priming:
                    self._source_headers = (expected, response.headers.get("etag"),
                                            response.headers.get("last-modified"))
                async for chunk in response.aiter_raw(chunk_size=self.chunk_size):
                    received = self.bytes_sent + len(chunk)
                    if received > self.settings.max_media_size_bytes:
                        raise self._too_large()
                    if expected is not None and received > expected:
                        raise UnsupportedMedia("Instagram media hajmi javobga mos emas. Qayta urinib ko‘ring.")
                    if not self.bytes_sent and chunk.lstrip().lower().startswith((b"<!doctype html", b"<html", b"{\"")):
                        raise UnsupportedMedia("Instagram media o‘rniga xato sahifasini qaytardi. Qayta urinib ko‘ring.")
                    if video and not self.bytes_sent and (
                        chunk.startswith(_IMAGE_SIGNATURES)
                        or (chunk.startswith(b"RIFF") and chunk[8:12] == b"WEBP")
                    ):
                        raise UnsupportedMedia(_VIDEO_PREVIEW_ERROR)
                    self.bytes_sent = received
                    yield chunk
                if not self.bytes_sent or (expected is not None and self.bytes_sent != expected):
                    raise UnsupportedMedia("Instagram bo‘sh yoki to‘liq bo‘lmagan media qaytardi. Qayta urinib ko‘ring.")
        except MediaHubError as error:
            self.source_error = error
            raise
        except httpx.HTTPError:
            # Do not expose signed source URLs through exception chains/logs.
            self.source_error = UnsupportedMedia("Instagram’dan media oqimi uzildi yoki olinmadi. Qayta urinib ko‘ring.")
            raise self.source_error from None

    def _too_large(self) -> MediaTooLarge:
        return MediaTooLarge(f"Media fayl {self.settings.max_media_size_mb} MB limitidan katta. Fayl yuborilmadi.")


class Relay:
    """A worker-owned stream. Shared metadata and cache entries never own sockets."""
    def __init__(self, settings, client):
        self.settings, self.client = settings, client
        self.remaining = self.file = None
        self.closed = False

    async def prepare(self, item):
        from .mp4_audio import MAX_PREFIX_BYTES, inspect_prefix
        u = urlsplit(item.url)
        if (self.closed or self.remaining or item.media_type != "video"
                or u.scheme != "https" or u.netloc != u.hostname
                or not (u.hostname or "").endswith((".cdninstagram.com", ".fbcdn.net"))
                or not item.filename.lower().endswith(".mp4")
                or any(k.lower() in {"cookie", "authorization", "range"} for k in item.headers)):
            return False
        file = StreamingInputFile(item, self.settings, self.client, follow_redirects=False)
        file._priming = True
        remaining = file.read(None)
        chunks = []
        try:
            # A slow first read is part of the real file transfer. Bound it
            # separately from subsequent prefix inspection and never retry it.
            limit = getattr(self.settings, "download_timeout_seconds", 120)
            loop = asyncio.get_running_loop()
            end = loop.time() + limit
            async with asyncio.timeout(min(25, limit)) as budget:
                async for chunk in remaining:
                    if not chunks:
                        budget.reschedule(min(end, loop.time() + 8))
                    chunks.append(chunk)
                    if len(chunks) == 1 and chunk[4:8] != b"ftyp":
                        raise UnsupportedMedia("MP4 sarlavhasi noto‘g‘ri.")
                    total = file._source_headers[0]
                    decision = inspect_prefix(b"".join(chunks), total)
                    if decision != "unknown" or file.bytes_sent >= MAX_PREFIX_BYTES or file.bytes_sent == total:
                        if self.closed:
                            return False
                        file._prepared = (chunks, remaining)
                        self.remaining, self.file = remaining, file
                        # An inconclusive prefix still goes through the ordinary
                        # range probe and alternate selection. Reuse only the
                        # exact URL if it is subsequently selected.
                        return decision == "audible"
        finally:
            if self.remaining is not remaining:
                await remaining.aclose()
        return False

    def probe_seed(self, item):
        """Reuse the exact selected body only. Alternate URLs start independent probes."""
        from .mp4_audio import ProbeSeed
        file = self.file
        if (self.closed or file is None or file.item.url != item.url
                or file.item.headers != item.headers or not file._prepared):
            return None
        return ProbeSeed(b"".join(file._prepared[0]), *file._source_headers)

    def take(self, item):
        if self.file and self.file.item.url == item.url and self.file.item.headers == item.headers:
            file, self.file = self.file, None
            return file
        return None

    async def close(self):
        self.closed = True
        if self.remaining:
            await self.remaining.aclose()


active_relay: ContextVar[Relay | None] = ContextVar("active_relay", default=None)
