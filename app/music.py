"""On-demand, bounded song recognition through the free ShazamIO client.

Only a short audio fingerprint reaches Shazam. Telegram file URLs and bot
credentials stay inside aiogram; downloads and extracted clips are temporary.
"""

import asyncio
import json
import logging
import sys
from collections import OrderedDict
from dataclasses import asdict, dataclass
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlsplit, urlunsplit
import wave

import aiofiles
import httpx

from .audio import audio_ffmpeg_binary
from .audio_cache import AudioResultCache
from .audio_timing import audio_slot, audio_stage
from .audio_resources import AudioSlots, audio_memory_available, audio_reserve_mb, guard_audio_process
from .errors import AudioProcessingBusy, MediaHubError
from .media_transport import media_client, transport_for
from .streaming import StreamingInputFile
from .validation import validate_instagram_url


TELEGRAM_DOWNLOAD_LIMIT = 20 * 1024 * 1024
SEGMENT_SECONDS = 12
SAMPLE_RATE = 16000
MAX_SEGMENT_BYTES = SEGMENT_SECONDS * SAMPLE_RATE * 2 + 4096
NO_MATCH_CACHE_SECONDS = 60
logger = logging.getLogger(__name__)


class MusicRecognitionError(MediaHubError):
    """A safe message suitable for display to the requesting user."""
    text_key = "music_error"


class MusicBusy(MusicRecognitionError):
    text_key = "music_busy"
    pass


@dataclass(frozen=True, slots=True)
class MusicMatch:
    title: str
    artist: str
    url: str = ""
    shazam_key: str = ""
    apple_music_id: str = ""
    duration_seconds: float | None = None


class _LimitedWriter:
    """aiogram's download destination, enforcing actual rather than declared size."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit
        self.received = 0

    def write(self, data):
        if self.received + len(data) > self.limit:
            raise MusicRecognitionError("Video hajmi qo‘shiq qidirish limitidan katta.")
        written = self.stream.write(data)
        self.received += written
        return written

    def flush(self):
        self.stream.flush()

    def seek(self, *args):
        return self.stream.seek(*args)


class _ShazamHTTPClient:
    """The released ShazamIO client interface, with our bounded HTTP settings."""

    def __init__(self, client):
        self.client = client

    async def request(self, method, url, *args, **kwargs):
        # ShazamIO 0.8.1 supplies proxy=None. httpx configures proxies at client
        # construction; this service deliberately never accepts user proxies.
        if kwargs.pop("proxy", None) is not None:
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati vaqtincha ishlamayapti.")
        response = await self.client.request(method, url, *args, **kwargs)
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Invalid recognition response")
        return result


def _parse_match(result) -> MusicMatch | None:
    if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
        raise ValueError("Invalid recognition response")
    if not result["matches"]:
        return None
    track = result.get("track")
    if not isinstance(track, dict):
        raise ValueError("Invalid recognition track")
    title, artist = track.get("title"), track.get("subtitle")
    if not isinstance(title, str) or not title.strip() or not isinstance(artist, str) or not artist.strip():
        raise ValueError("Invalid recognition title")
    # Provider metadata is untrusted. Never turn an arbitrary returned URL
    # into a Telegram button; reconstruct a public URL when a track key exists.
    url = ""
    candidate = track.get("url")
    if isinstance(candidate, str) and len(candidate) <= 2048:
        parsed = urlsplit(candidate)
        if (parsed.scheme == "https" and parsed.netloc in {"www.shazam.com", "shazam.com"}
                and parsed.path.startswith(("/track/", "/song/"))):
            url = urlunsplit(("https", "www.shazam.com", parsed.path, "", ""))
    key = track.get("key")
    valid_key = isinstance(key, str) and key.isascii() and key.isdecimal() and 0 < len(key) <= 30
    if not url and valid_key:
        url = f"https://www.shazam.com/track/{key}"
    apple_id = track.get("trackadamid")
    valid_apple = isinstance(apple_id, str) and apple_id.isascii() and apple_id.isdecimal() and 0 < len(apple_id) <= 30
    return MusicMatch(title.strip()[:300], artist.strip()[:300], url, key if valid_key else "", apple_id if valid_apple else "")


class MusicService:
    def __init__(self, settings, downloader=None, pool=None):
        self.settings = settings
        self.downloader = downloader
        self._cache = OrderedDict()
        self._inflight = {}
        self._closed = False
        self._http = None
        self._shazam = None
        self._provider_retry_at = 0.0
        transport = transport_for(downloader)
        self._work_slots = transport.audio_slots if transport is not None else AudioSlots(getattr(settings, "audio_concurrency", 1))
        from .audio_resources import AudioReservations
        self._memory = AudioReservations()
        self.concurrency = settings.music_concurrency
        self._persistent = AudioResultCache(pool, "recognition:v1")

    async def cached_match(self, bot, video):
        """Return only positive results; callers may bypass the heavy queue."""
        key = getattr(video, "file_unique_id", None) or getattr(video, "file_id", None)
        if not isinstance(key, str) or not key or self._closed or not self.settings.music_enabled:
            return None
        cached = self._cache.get(key)
        if cached is not None and cached[0] > monotonic():
            return cached[1]
        saved = await self._persistent.load((getattr(bot, "id", None), key), self.settings.music_cache_ttl_seconds)
        if saved is None:
            return None
        payload, ttl = saved
        value = payload.get("match")
        if not isinstance(value, dict):
            return None
        try:
            match = MusicMatch(**value)
            if (not isinstance(match.title, str) or not 0 < len(match.title) <= 300
                    or not isinstance(match.artist, str) or not 0 < len(match.artist) <= 300
                    or not isinstance(match.shazam_key, str) or not match.shazam_key.isascii()
                    or not match.shazam_key.isdecimal() or not 0 < len(match.shazam_key) <= 30
                    or not isinstance(match.apple_music_id, str) or len(match.apple_music_id) > 30
                    or (match.apple_music_id and not match.apple_music_id.isdecimal())
                    or (match.duration_seconds is not None and (type(match.duration_seconds) not in (int, float)
                        or not math.isfinite(match.duration_seconds) or match.duration_seconds <= 0))):
                return None
            # Reconstruct the link instead of trusting a persisted provider URL.
            match = MusicMatch(match.title, match.artist, f"https://www.shazam.com/track/{match.shazam_key}",
                               match.shazam_key, match.apple_music_id, match.duration_seconds)
        except (TypeError, ValueError):
            return None
        self._cache[key] = (monotonic() + ttl, match)
        while len(self._cache) > self.settings.music_max_cache_entries:
            self._cache.popitem(last=False)
        logger.info("audio_cache_hit kind=recognition source=database")
        return match

    async def recognize(self, bot, source_url: str | None, item_index: int, video) -> MusicMatch | None:
        if self._closed or not self.settings.music_enabled:
            raise MusicRecognitionError("Qo‘shiq qidirish hozir o‘chirilgan.")
        key = getattr(video, "file_unique_id", None) or getattr(video, "file_id", None)
        if not isinstance(key, str) or not key or item_index < 0:
            raise MusicRecognitionError("Bu videodan qo‘shiq qidirib bo‘lmadi. Havolani qayta yuboring.")
        cached = self._cache.get(key)
        now = monotonic()
        if cached is not None:
            expires_at, match = cached
            if expires_at > now:
                self._cache.move_to_end(key)
                return match
            self._cache.pop(key, None)
        task = self._inflight.get(key)
        if task is None:
            # No await between admission and insertion: capacity is atomic on
            # the event loop and additional work cannot build an unbounded queue.
            if len(self._inflight) >= self.concurrency:
                raise MusicBusy("Qo‘shiq qidirish band. Birozdan keyin qayta bosing.")
            task = asyncio.create_task(self._run_and_cache(key, bot, source_url, item_index, video))
            self._inflight[key] = task
            task.add_done_callback(self._consume_exception)
        # A cancelled waiter must not cancel another user's identical request.
        return await asyncio.shield(task)

    @staticmethod
    def _consume_exception(task):
        if not task.cancelled():
            task.exception()

    async def _run_and_cache(self, key, bot, source_url, item_index, video):
        try:
            async with asyncio.timeout(self.settings.music_timeout_seconds):
                cached = await self.cached_match(bot, video)
                if cached is not None:
                    return cached
                self.ensure_available()
                async with audio_slot(self._work_slots, "recognition"):
                    if not audio_memory_available(audio_reserve_mb(self._work_slots, 40)):
                        logger.warning("audio_admission_rejected kind=recognition reason=memory")
                        raise MusicBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                    with self._memory.claim(40) as admitted:
                        if not admitted:
                            raise MusicBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                        match = await self._recognize_video(bot, source_url, item_index, video)
            ttl = self.settings.music_cache_ttl_seconds
            if match is None:
                ttl = min(ttl, NO_MATCH_CACHE_SECONDS)
            now = monotonic()
            # Also prune stale entries rather than retaining every expired
            # file until it is requested again.
            for old_key, (expires_at, _) in list(self._cache.items()):
                if expires_at <= now:
                    self._cache.pop(old_key, None)
            if ttl > 0:
                self._cache[key] = (now + ttl, match)
                while len(self._cache) > self.settings.music_max_cache_entries:
                    self._cache.popitem(last=False)
            if match is not None:
                await self._persistent.store((getattr(bot, "id", None), key), {"match": asdict(match)}, ttl)
            return match
        except MusicRecognitionError:
            raise
        except TimeoutError:
            raise MusicRecognitionError("Qo‘shiq qidirish vaqti tugadi. Keyinroq qayta urinib ko‘ring.", text_key="music_timeout") from None
        except Exception:
            # Provider/library exceptions may contain request URLs. Neither
            # chain nor raw text may escape into dispatcher logging.
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati vaqtincha ishlamayapti. Keyinroq qayta urinib ko‘ring.") from None
        finally:
            self._inflight.pop(key, None)

    async def _recognize_video(self, bot, source_url, item_index, video):
        root = Path(self.settings.temp_dir)
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="music-", dir=root) as directory:
            directory = Path(directory)
            source = directory / "source.media"
            first_sample = directory / "prefix.wav"
            checked_first = False
            if await self._prepare_prefix_sample(bot, video, source, first_sample):
                with audio_stage("recognition", "fingerprint"):
                    match = await self._recognize_file(first_sample)
                if match is not None:
                    return match
                checked_first = True
            with audio_stage("recognition", "source_download"):
                await self._download_source(bot, source_url, item_index, video, source)
            duration = getattr(video, "duration", None)
            offsets = [0, SEGMENT_SECONDS] if duration is None or duration >= 18 else [0]
            if checked_first:
                # The complete first 12 seconds were already checked. A
                # negative match still gets the normal second-sample fallback.
                offsets = [offset for offset in offsets if offset != 0]
            for offset in offsets:
                segment = directory / f"segment-{offset}.wav"
                extracted = await self._extract_segment(source, segment, offset)
                if not extracted:
                    if offset == 0:
                        raise MusicRecognitionError("Bu videoda qo‘shiq qidirish uchun ovoz topilmadi.", text_key="music_no_audio")
                    break
                with audio_stage("recognition", "fingerprint"):
                    match = await self._recognize_file(segment)
                if match is not None:
                    return match
            return None

    async def _prepare_prefix_sample(self, bot, video, source, target):
        """Try the first 12s without receiving the rest of a large Telegram file.

        Fast-start MP4s can be decoded from a bounded prefix. Tail-moov files,
        incomplete samples and slow reads use the existing complete download.
        Only local files reach FFmpeg; Telegram's credential URL stays in its
        own session and the response generator is always closed explicitly.
        """
        size, duration = getattr(video, "file_size", None), getattr(video, "duration", None)
        if (type(size) is not int or not 2 * 1024 * 1024 < size <= min(
                TELEGRAM_DOWNLOAD_LIMIT, self.settings.max_media_size_bytes)
                or type(duration) not in (int, float) or not math.isfinite(duration) or duration < 24):
            return False
        limit = min(4 * 1024 * 1024, max(512 * 1024, int(size * 18 / duration) + 256 * 1024))
        if limit >= size:
            return False
        received = 0
        try:
            async with asyncio.timeout(min(8, self.settings.music_timeout_seconds / 4)):
                if bot.session.api.is_local:
                    return False
                file = await bot.get_file(video.file_id)
                if not isinstance(file.file_path, str) or not file.file_path:
                    return False
                url = bot.session.api.file_url(bot.token, file.file_path)
                stream = bot.session.stream_content(url, timeout=8, chunk_size=65536)
                try:
                    with audio_stage("recognition", "prefix_download"):
                        async with aiofiles.open(source, "wb") as destination:
                            async for chunk in stream:
                                data = chunk[:limit - received]
                                await destination.write(data)
                                received += len(data)
                                if received >= limit:
                                    break
                finally:
                    await stream.aclose()
                if not await self._extract_segment(source, target, 0):
                    return False
                with wave.open(str(target), "rb") as segment:
                    if segment.getnframes() < SEGMENT_SECONDS * SAMPLE_RATE:
                        return False
                logger.info("audio_prefix_ready bytes=%s source_bytes=%s", received, size)
                return True
        except Exception as error:
            logger.debug("audio_prefix_fallback error=%s", type(error).__name__)
            return False
        finally:
            source.unlink(missing_ok=True)

    async def _download_source(self, bot, source_url, item_index, video, target):
        size = getattr(video, "file_size", None)
        if size is not None and size > self.settings.max_media_size_bytes:
            raise MusicRecognitionError("Video hajmi qo‘shiq qidirish limitidan katta.")
        if size is None or size <= TELEGRAM_DOWNLOAD_LIMIT:
            try:
                with target.open("wb") as stream:
                    await bot.download(
                        video.file_id,
                        destination=_LimitedWriter(stream, min(TELEGRAM_DOWNLOAD_LIMIT, self.settings.max_media_size_bytes)),
                        timeout=min(self.settings.download_timeout_seconds, self.settings.music_timeout_seconds),
                        seek=False,
                    )
                if target.stat().st_size > 0:
                    return
            except MusicRecognitionError:
                raise
            except Exception:
                # A rejected Telegram file_id can still use the original
                # public Instagram post. Do not log its credential-bearing URL.
                pass
        fallback_error = "Video faylini Telegram’dan olib bo‘lmadi. 20 MB dan kichik video yoki alohida Reel havolasini yuboring."
        if not source_url or self.downloader is None:
            raise MusicRecognitionError(fallback_error)
        source_url = validate_instagram_url(source_url, allow_stories=False)
        # A post carousel can be reordered after delivery. An ordinal alone
        # cannot prove that a newly resolved item is the clicked Telegram
        # video, so source fallback is limited to standalone Reel/TV videos.
        source_kind = urlsplit(source_url).path.strip("/").split("/", 1)[0]
        if source_kind not in {"reel", "reels", "tv"} or item_index != 0:
            raise MusicRecognitionError(fallback_error)
        result = await self.downloader.resolve(source_url, allow_story_session=False)
        if result.partial or len(result.items) != 1:
            raise MusicRecognitionError(fallback_error)
        item = result.items[0]
        if item.media_type != "video" or item.has_audio is False:
            raise MusicRecognitionError("Bu videoda qo‘shiq qidirish uchun ovoz topilmadi.", text_key="music_no_audio")
        timeout = httpx.Timeout(connect=10, read=self.settings.download_timeout_seconds, write=15, pool=10)
        async with media_client(transport_for(self.downloader), timeout) as client:
            async with aiofiles.open(target, "wb") as stream:
                async for chunk in StreamingInputFile(item, self.settings, client).read(bot):
                    await stream.write(chunk)

    async def _extract_segment(self, source, target, offset):
        process = await asyncio.create_subprocess_exec(
            audio_ffmpeg_binary(self.settings), "-nostdin", "-hide_banner", "-loglevel", "error",
            "-y", "-protocol_whitelist", "file,pipe", "-ss", str(offset), "-threads", "1", "-i", str(source),
            "-t", str(SEGMENT_SECONDS), "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-map_metadata", "-1", "-threads", "1", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "pcm_s16le", "-fs", str(MAX_SEGMENT_BYTES), str(target),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}),
        )
        try:
            async with guard_audio_process(process, "recognition_sample"), asyncio.timeout(
                    min(self.settings.video_processing_timeout_seconds, self.settings.music_timeout_seconds)):
                code = await process.wait()
        except AudioProcessingBusy as error:
            raise MusicBusy(str(error)) from None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if code != 0 or not target.is_file() or target.stat().st_size > MAX_SEGMENT_BYTES:
            raise MusicRecognitionError("Videodan ovozni ajratib bo‘lmadi.")
        try:
            with wave.open(str(target), "rb") as audio:
                return audio.getnframes() > 0
        except (OSError, EOFError, wave.Error):
            raise MusicRecognitionError("Videodan ovozni ajratib bo‘lmadi.") from None

    def ensure_available(self):
        if monotonic() < self._provider_retry_at:
            raise MusicBusy("Qo‘shiqni tekshirish xizmati hozir band. Biroz kutib, qayta bosing.")

    async def _recognize_payload(self, *arguments):
        # Import the generic bounded process runner lazily to keep module
        # initialization acyclic. NumPy/Rust never load in the bot process.
        from .full_music import FullMusicBusy, _run_process
        self.ensure_available()
        try:
            code, output = await _run_process(sys.executable, "-m", "app.music_recognize_worker", *arguments)
        except FullMusicBusy as error:
            raise MusicBusy(str(error)) from None
        if code != 0:
            try:
                detail = json.loads(output)
                kind = detail.get("kind", "unknown")
                kind = kind if isinstance(kind,str) and kind.isascii() and kind.isalnum() and len(kind)<=40 else "unknown"
                status = detail.get("status")
                status = status if isinstance(status,int) and 100<=status<=599 else None
            except (ValueError,TypeError,AttributeError):
                kind,status="unknown",None
            logger.warning("music_recognition_child_failed code=%s kind=%s status=%s",code,kind,status)
            if status == 429:
                wait = detail.get("retry_after", 30)
                wait = min(3600, max(30, wait)) if type(wait) is int else 30
                self._provider_retry_at = monotonic() + wait
                self.ensure_available()
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati vaqtincha ishlamayapti.")
        try:
            return json.loads(output)
        except (ValueError, TypeError):
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati kutilmagan javob qaytardi.") from None

    async def _recognize_file(self, segment):
        try:
            return _parse_match(await self._recognize_payload(segment))
        except (ValueError, TypeError):
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati kutilmagan javob qaytardi.") from None

    async def _recognize_files(self, segments):
        if len(segments) != 2 or segments[0] == segments[1]:
            raise MusicRecognitionError("Audio tekshiruvi uchun ikkita namuna kerak.")
        payload = await self._recognize_payload("--batch", *segments)
        try:
            if not isinstance(payload, list) or len(payload) != 2:
                raise ValueError("Invalid batch response")
            return [_parse_match(item) for item in payload]
        except (ValueError, TypeError):
            raise MusicRecognitionError("Qo‘shiq aniqlash xizmati kutilmagan javob qaytardi.") from None

    async def close(self):
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self._cache.clear()
        if self._http is not None:
            await self._http.aclose()
