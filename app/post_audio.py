"""Per-video audio, sharing preparation and durable confirmed Telegram IDs."""

import asyncio
from collections import OrderedDict
from html import escape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile

from .audio import extract_audio, prepare_audio_file
from .audio_cache import AudioResultCache
from .audio_cover import audio_thumbnail, bot_audio_cover
from .audio_resources import AudioReservations, AudioSlots, audio_memory_available, audio_reserve_mb
from .audio_timing import audio_slot, audio_stage
from .errors import MediaHubError
from .music import MusicService


class PostAudioError(MediaHubError):
    text_key = "post_audio_error"
    pass


class PostAudioBusy(PostAudioError):
    text_key = "post_audio_busy"
    pass


class PostAudioService:
    def __init__(self, settings, recognizer, pool=None):
        self.settings = settings.model_copy(update={
            "max_media_size_mb": min(settings.max_media_size_mb, settings.music_full_max_size_mb),
            "video_processing_timeout_seconds": min(60, settings.video_processing_timeout_seconds),
        })
        self._reader = MusicService(self.settings, getattr(recognizer, "downloader", None))
        self._slots = AudioSlots(settings.audio_concurrency)
        self._memory = getattr(recognizer, "_memory", None) or AudioReservations()
        self._cache = OrderedDict()
        self._persistent = AudioResultCache(pool, "post:m4a-copy-mp3:v1")
        self._inflight = {}
        self._waiters = {}
        self._closed = False

    @staticmethod
    async def _audio_identity(bot):
        # Aiogram caches Bot.me(). Resolve the actual bot username instead of
        # copying the historical /audio filename's account into every bot.
        try:
            async with asyncio.timeout(3):
                username = (await bot.me()).username
            if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
                name = f"@{username}"
                return name, None, f"{name}.mp3"
        except Exception:
            pass
        return "Video audiosi", None, "video-audio.mp3"

    async def send(self, bot, source_url, item_index, video, chat_id, reply_id, *, caption=None):
        if self._closed:
            raise PostAudioError("Video audiosi hozir mavjud emas.")
        duration = getattr(video, "duration", 0)
        if not isinstance(duration, (int, float)) or not 0 < duration <= self.settings.music_full_max_duration_seconds:
            raise PostAudioError("Bu videoning davomiyligi audio ajratish limitidan katta yoki noma’lum.")
        key = (bot.id, getattr(video, "file_unique_id", ""))
        if not isinstance(key[1], str) or not key[1]:
            raise PostAudioError("Video faylini aniqlab bo‘lmadi.")
        options = dict(chat_id=chat_id,
            caption=caption if isinstance(caption, str) else f'🎧 <a href="{escape(source_url, quote=True)}">Video audiosi</a>', parse_mode="HTML",
            request_timeout=min(90, self.settings.upload_timeout_seconds))
        rejected = set()
        for _ in range(2):
            cached = await self._cached(key)
            if cached is None or cached[1] in rejected:
                break
            if await self._send_cached(bot, cached, options):
                return
            rejected.add(cached[1])
            await self._discard_cached(key, cached)
        task = self._inflight.get(key)
        first = task is None
        if first:
            if len(self._inflight) >= self.settings.audio_concurrency + self.settings.music_queue_size:
                raise PostAudioBusy("Audio navbati to‘lgan. Birozdan keyin qayta urinib ko‘ring.")
            task = asyncio.create_task(self._prepare_and_send(key, bot, source_url, item_index, video, options))
            self._inflight[key] = task
        self._waiters[key] = self._waiters.get(key, 0) + 1
        try:
            record = await asyncio.shield(task)
            if not first:
                if record is None or not await self._send_cached(bot, record, options):
                    if record is not None:
                        await self._discard_cached(key, record)
                    raise PostAudioError("Tayyor audio nusxasini olib bo‘lmadi. Tugmani qayta bosing.")
        finally:
            self._waiters[key] -= 1
            if self._waiters[key] == 0:
                self._waiters.pop(key, None)
                if self._inflight.get(key) is task:
                    self._inflight.pop(key, None)
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _cached(self, key):
        now = monotonic()
        for old, record in list(self._cache.items()):
            if record[0] <= now:
                self._cache.pop(old, None)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        saved = await self._persistent.load(key, self.settings.music_full_cache_ttl_seconds)
        if saved is None:
            return None
        payload, ttl = saved
        size = payload.get("size")
        if (not isinstance(payload.get("file_id"), str) or not payload["file_id"]
                or type(size) is not int or not 0 < size <= self.settings.max_media_size_bytes):
            return None
        record = (monotonic() + ttl, payload["file_id"], size)
        self._remember(key, record)
        return record

    async def _discard_cached(self, key, record):
        if self._cache.get(key) is record:
            self._cache.pop(key, None)
        await self._persistent.invalidate(key, file_id=record[1])

    def _remember(self, key, record):
        if self.settings.music_full_cache_ttl_seconds > 0:
            self._cache[key] = record
            self._cache.move_to_end(key)
            while len(self._cache) > self.settings.music_max_cache_entries:
                self._cache.popitem(last=False)

    async def is_cached(self, bot, video):
        key = (bot.id, getattr(video, "file_unique_id", ""))
        return (not self._closed and isinstance(key[1], str) and bool(key[1])
                and await self._cached(key) is not None)

    async def _send_cached(self, bot, cached, options):
        try:
            title, performer, _ = await self._audio_identity(bot)
            with audio_stage("post", "cached_upload"):
                await bot.send_audio(audio=cached[1], title=title, performer=performer, **options)
            return True
        except TelegramBadRequest as error:
            if any(value in error.message.casefold() for value in ("wrong file", "file_id", "file identifier", "file reference")):
                return False
            raise PostAudioError("Telegram audio xabarini qabul qilmadi.") from None
        except Exception:
            raise PostAudioError("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring.") from None

    async def _prepare_and_send(self, key, bot, source_url, item_index, video, options):
        uploading = False
        cover_task = None
        try:
            async with asyncio.timeout(min(90, self.settings.music_full_timeout_seconds)):
                cover_task = asyncio.create_task(bot_audio_cover(bot))
                root = Path(self.settings.temp_dir)
                root.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(prefix="post-audio-", dir=root) as temporary:
                    async with audio_slot(self._slots, "post"):
                        if not audio_memory_available(audio_reserve_mb(self._slots, 32)):
                            raise PostAudioBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                        with self._memory.claim(32) as admitted:
                            if not admitted:
                                raise PostAudioBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                            source = Path(temporary) / "source.media"
                            with audio_stage("post", "source_download"):
                                await self._reader._download_source(bot, source_url, item_index, video, source)
                            target = await prepare_audio_file(source, Path(temporary), self.settings)
                            source.unlink(missing_ok=True)
                    title, performer, filename = await self._audio_identity(bot)
                    filename = str(Path(filename).with_suffix(target.suffix).name)
                    try:
                        cover = await cover_task
                    except Exception:
                        cover = None
                    uploading = True
                    with audio_stage("post", "upload"):
                        sent = await bot.send_audio(audio=FSInputFile(target, filename=filename),
                            title=title, performer=performer, thumbnail=audio_thumbnail(cover), **options)
                    file_id = getattr(getattr(sent, "audio", None), "file_id", None)
                    if not isinstance(file_id, str) or not file_id:
                        return None
                    record = (monotonic() + self.settings.music_full_cache_ttl_seconds, file_id, target.stat().st_size)
                    self._remember(key, record)
            await self._persistent.store(key, {"file_id": file_id, "size": record[2]},
                                         self.settings.music_full_cache_ttl_seconds)
            return record
        except PostAudioError:
            raise
        except Exception:
            text = ("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring." if uploading else
                    "Videodan audio ajratib bo‘lmadi. Fayl katta, ovozsiz yoki manba mavjud emas.")
            raise PostAudioError(text) from None
        finally:
            if cover_task is not None:
                cover_task.cancel()
                await asyncio.gather(cover_task, return_exceptions=True)

    async def close(self):
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        await self._reader.close()
