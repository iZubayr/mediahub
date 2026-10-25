"""Per-video MP3 extraction; shares the single heavy-audio work slot."""

import asyncio
from collections import OrderedDict
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, ReplyParameters

from .audio import extract_audio
from .audio_resources import audio_memory_available
from .errors import MediaHubError
from .music import MusicService


class PostAudioError(MediaHubError):
    pass


class PostAudioBusy(PostAudioError):
    pass


class PostAudioService:
    def __init__(self, settings, recognizer):
        self.settings = settings.model_copy(update={
            "max_media_size_mb": min(settings.max_media_size_mb, settings.music_full_max_size_mb),
            "video_processing_timeout_seconds": min(60, settings.video_processing_timeout_seconds),
        })
        self._reader = MusicService(self.settings, getattr(recognizer, "downloader", None))
        self._slots = getattr(recognizer, "_work_slots", None) or asyncio.Semaphore(1)
        self._cache = OrderedDict()
        self._closed = False

    async def send(self, bot, source_url, item_index, video, chat_id, reply_id, *, caption=None):
        if self._closed:
            raise PostAudioError("Video audiosi hozir mavjud emas.")
        duration = getattr(video, "duration", 0)
        if not isinstance(duration, (int, float)) or not 0 < duration <= self.settings.music_full_max_duration_seconds:
            raise PostAudioError("Bu videoning davomiyligi audio ajratish limitidan katta yoki noma’lum.")
        key = (bot.id, getattr(video, "file_unique_id", ""))
        if not isinstance(key[1], str) or not key[1]:
            raise PostAudioError("Video faylini aniqlab bo‘lmadi.")
        now = monotonic()
        for old, (expires, _) in list(self._cache.items()):
            if expires <= now:
                self._cache.pop(old, None)
        options = dict(chat_id=chat_id, title="Video audiosi",
            caption=caption if isinstance(caption, str) else f'🎧 <a href="{escape(source_url, quote=True)}">Video audiosi</a>', parse_mode="HTML",
            reply_parameters=ReplyParameters(message_id=reply_id, allow_sending_without_reply=True),
            request_timeout=min(90, self.settings.upload_timeout_seconds))
        cached = self._cache.get(key)
        if cached:
            try:
                await bot.send_audio(audio=cached[1], **options)
                self._cache.move_to_end(key)
                return
            except TelegramBadRequest as error:
                if not any(value in error.message.casefold() for value in ("wrong file", "file_id", "file identifier", "file reference")):
                    raise PostAudioError("Telegram audio xabarini qabul qilmadi.") from None
                self._cache.pop(key, None)
            except Exception:
                raise PostAudioError("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring.") from None
        if self._slots.locked() or not audio_memory_available(32):
            raise PostAudioBusy("Audio bilan ishlash band. Birozdan keyin qayta urinib ko‘ring.")
        uploading = False
        try:
            async with self._slots:
                async with asyncio.timeout(min(90, self.settings.music_full_timeout_seconds)):
                    root = Path(self.settings.temp_dir)
                    root.mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(prefix="post-audio-", dir=root) as temporary:
                        source, target = Path(temporary) / "source.media", Path(temporary) / "video-audio.mp3"
                        await self._reader._download_source(bot, source_url, item_index, video, source)
                        await extract_audio(source, target, self.settings)
                        source.unlink(missing_ok=True)
                        uploading = True
                        sent = await bot.send_audio(audio=FSInputFile(target, filename="video-audio.mp3"), **options)
                        file_id = getattr(getattr(sent, "audio", None), "file_id", None)
                        if isinstance(file_id, str) and file_id and self.settings.music_full_cache_ttl_seconds > 0:
                            self._cache[key] = (monotonic() + self.settings.music_full_cache_ttl_seconds, file_id)
                            while len(self._cache) > self.settings.music_max_cache_entries:
                                self._cache.popitem(last=False)
        except PostAudioError:
            raise
        except Exception:
            text = ("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring." if uploading else
                    "Videodan audio ajratib bo‘lmadi. Fayl katta, ovozsiz yoki manba mavjud emas.")
            raise PostAudioError(text) from None

    async def close(self):
        self._closed = True
        self._cache.clear()
        await self._reader.close()
