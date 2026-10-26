"""Find, verify and deliver bounded full-song audio without paid API keys."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from html import escape
import hashlib
import importlib.util
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import wave
from tempfile import TemporaryDirectory
from time import monotonic
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile

from .audio import audio_ffmpeg_binary
from .audio_cache import AudioResultCache
from .audio_timing import audio_slot, audio_stage
from .audio_cover import audio_thumbnail, bot_audio_cover
from .audio_resources import AudioSlots, audio_memory_available, audio_memory_pressure, audio_reserve_mb, guard_audio_process
from .errors import AudioProcessingBusy, InvalidInstagramUrl, MediaHubError
from .music_candidates import metadata_matches, rank_candidates, search_query
from .music_source_client import MusicSourceClient
from .validation import validate_instagram_url


KEY = re.compile(r"[1-9][0-9]{0,29}\Z")
METADATA_TOKEN = re.compile(r"[a-f0-9]{24}\Z")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
MAX_STDOUT = 65536
# The YouTube-only isolated worker peaked at 50.6 MiB in server profiling.
# Reserve its measured footprint plus headroom inside the 256 MiB budget.
SOURCE_RESERVE_MB = 56
MIN_FULL_DURATION = 60
logger = logging.getLogger(__name__)


class FullMusicError(MediaHubError):
    text_key = "full_music_error"
    pass


class FullMusicBusy(FullMusicError):
    text_key = "music_busy"
    pass


class FullMusicUnavailable(FullMusicError):
    """Provider-wide refusal; trying more videos cannot repair it."""
    text_key = "music_source_unavailable"


@dataclass(frozen=True, slots=True)
class _Candidate:
    video_id: str
    title: str
    duration: float


@dataclass(frozen=True, slots=True)
class _CachedAudio:
    file_id: str
    duration: float
    video_id: str
    expires_at: float
    size: int = 0


def _track_key(match):
    key = getattr(match, "shazam_key", "")
    return key if isinstance(key, str) and KEY.fullmatch(key) else None


def _duration(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _full_duration_matches(actual, expected):
    return abs(actual - expected) <= max(10, expected * 0.08)


async def _bot_username(bot):
    try:
        async with asyncio.timeout(3):
            username = (await bot.me()).username
        if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
            return f"@{username}"
    except Exception:
        pass
    return None


async def _kill_tree(process):
    try:
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(process.pid), "/T", "/F",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                async with asyncio.timeout(5):
                    await killer.wait()
            finally:
                if killer.returncode is None:
                    killer.kill()
                    await killer.wait()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()


async def _run_process(*args, stdout_limit=MAX_STDOUT, source_session=None):
    if source_session is not None:
        try:
            return await source_session.run(args, stdout_limit)
        except AudioProcessingBusy as error:
            raise FullMusicBusy(str(error)) from None
    role = ("recognition" if "app.music_recognize_worker" in args else
            "youtube" if any(str(arg).endswith("full_music_source.py") for arg in args) else "ffmpeg")
    started = monotonic()
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    process = await asyncio.create_subprocess_exec(
        *map(str, args), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **options,
    )
    logger.info("audio_child_started kind=%s", role)
    completed = False
    try:
        async with guard_audio_process(process, role, stop=_kill_tree, pressure=audio_memory_pressure):
            output = bytearray()
            while True:
                chunk = await process.stdout.read(4096)
                if not chunk:
                    break
                if len(output) + len(chunk) > stdout_limit:
                    raise FullMusicError("Musiqa manbasi kutilmagan javob qaytardi.")
                output.extend(chunk)
            code = await process.wait()
            completed = True
            return code, bytes(output)
    except AudioProcessingBusy as error:
        raise FullMusicBusy(str(error)) from None
    finally:
        if not completed:
            await _kill_tree(process)
        logger.info("audio_child_finished kind=%s code=%s elapsed_ms=%.0f",
                    role, process.returncode, (monotonic() - started) * 1000)


class FullMusicService:
    def __init__(self, settings, recognizer, pool=None):
        self.settings = settings
        self.recognizer = recognizer
        self._metadata = OrderedDict()
        self._files = OrderedDict()
        self._inflight = {}
        self._closed = False
        self._source_session = MusicSourceClient()
        self._work_slots = getattr(recognizer, "_work_slots", None) or asyncio.Semaphore(1)
        from .audio_resources import AudioReservations
        self._memory = getattr(recognizer, "_memory", None) or AudioReservations()
        self.concurrency = settings.music_full_concurrency
        self.queue_size = getattr(settings, "music_queue_size", 0)
        self._preparation_slots = AudioSlots(self.concurrency)
        self.verify_identity = getattr(settings, "music_full_verify_identity", False)
        self._persistent = AudioResultCache(pool, "full:verified-m4a:v1" if self.verify_identity else "full:matched-m4a:v1")
        self._verified_cache = None if self.verify_identity else AudioResultCache(pool, "full:verified-m4a:v1")

    @staticmethod
    def _scope(bot, match):
        return (bot.id, _track_key(match), getattr(match, "apple_music_id", ""),
                getattr(match, "duration_seconds", None))

    async def _cached(self, scope):
        self._prune(self._files)
        record = self._files.get(scope)
        if record is not None:
            self._files.move_to_end(scope)
            return record
        saved = await self._persistent.load(scope, self.settings.music_full_cache_ttl_seconds)
        if saved is None and self._verified_cache is not None:
            saved = await self._verified_cache.load(scope, self.settings.music_full_cache_ttl_seconds)
        if saved is None:
            return None
        value, ttl = saved
        duration, size = value.get("duration"), value.get("size")
        if (not isinstance(value.get("file_id"), str) or not value["file_id"]
                or not isinstance(value.get("video_id"), str) or not VIDEO_ID.fullmatch(value["video_id"])
                or not _duration(duration) or not MIN_FULL_DURATION <= duration <= self.settings.music_full_max_duration_seconds
                or (scope[3] is not None and not _full_duration_matches(duration, scope[3]))
                or type(size) is not int or not 0 < size <= self.settings.music_full_max_size_mb * 1024 * 1024):
            return None
        record = _CachedAudio(value["file_id"], duration, value["video_id"], monotonic() + ttl, size)
        self._files[scope] = record
        self._bound(self._files)
        logger.info("audio_cache_hit kind=full source=database")
        return record

    async def is_cached(self, bot, match):
        return (not self._closed and self.settings.music_full_enabled and _track_key(match) is not None
                and await self._cached(self._scope(bot, match)) is not None)

    def remember(self, match) -> str | None:
        key = _track_key(match)
        if (self._closed or not self.settings.music_full_enabled or key is None
                or not isinstance(getattr(match, "title", None), str)
                or not isinstance(getattr(match, "artist", None), str)):
            return None
        # A recording key can span catalog editions. Keep old cards bound to
        # their original metadata while keeping Telegram callback data short.
        identity = [key, getattr(match, "apple_music_id", ""),
                    getattr(match, "duration_seconds", None), match.title, match.artist]
        try:
            token = hashlib.sha256(json.dumps(identity, ensure_ascii=True, allow_nan=False,
                                             separators=(",", ":")).encode()).hexdigest()[:24]
        except (TypeError, ValueError):
            return None
        self._prune(self._metadata)
        self._metadata[token] = (monotonic() + max(300, self.settings.music_full_cache_ttl_seconds), match)
        self._metadata.move_to_end(token)
        self._bound(self._metadata)
        return token

    def get_match(self, key):
        if self._closed or not isinstance(key, str) or not METADATA_TOKEN.fullmatch(key):
            return None
        self._prune(self._metadata)
        record = self._metadata.get(key)
        if record is None:
            return None
        self._metadata.move_to_end(key)
        return record[1]

    def _bound(self, cache):
        while len(cache) > self.settings.music_max_cache_entries:
            cache.popitem(last=False)

    @staticmethod
    def _prune(cache):
        now = monotonic()
        for key, value in list(cache.items()):
            expires = value.expires_at if isinstance(value, _CachedAudio) else value[0]
            if expires <= now:
                cache.pop(key, None)

    async def send(self, bot, match, chat_id, reply_to_message_id, *, source_url=None):
        if source_url is not None:
            try:
                source_url = validate_instagram_url(source_url)
            except (InvalidInstagramUrl, ValueError, AttributeError):
                raise FullMusicError("Qo‘shiq qidirilgan Instagram havolasi noto‘g‘ri.") from None
        if not self.remember(match):
            raise FullMusicError("Bu qo‘shiqni to‘liq yuklash hozir mavjud emas.")
        # One Shazam recording may point at a different catalog edition.
        # A previous edition's file must not bypass the new duration check.
        scope = self._scope(bot, match)
        rejected = set()
        for _ in range(2):
            cached = await self._cached(scope)
            if cached is None or cached.file_id in rejected:
                break
            if await self._send_cached(bot, match, chat_id, reply_to_message_id, cached, source_url=source_url):
                return
            rejected.add(cached.file_id)
            await self._discard_cached(scope, cached)
        task = self._inflight.get(scope)
        if task is not None:
            cached = await asyncio.shield(task)
            if cached is None or not await self._send_cached(
                bot, match, chat_id, reply_to_message_id, cached, source_url=source_url,
            ):
                if cached is not None:
                    await self._discard_cached(scope, cached)
                raise FullMusicError("Tayyor audio nusxasini olib bo‘lmadi. Tugmani qayta bosing.")
            return
        if len(self._inflight) >= self.concurrency + self.queue_size:
            raise FullMusicBusy("To‘liq qo‘shiq yuklash band. Birozdan keyin qayta urinib ko‘ring.")
        task = asyncio.create_task(self._prepare_and_send(
            scope, bot, match, chat_id, reply_to_message_id, source_url=source_url))
        self._inflight[scope] = task
        task.add_done_callback(self._consume_exception)
        # Identical requests share preparation. Only this task performs the
        # first caller's upload; joiners send its confirmed file_id separately.
        await asyncio.shield(task)

    @staticmethod
    def _consume_exception(task):
        if not task.cancelled():
            task.exception()

    async def _discard_cached(self, scope, record):
        # A delayed rejection of an old ID must not delete a replacement
        # confirmed by another request/process during the Telegram round trip.
        if self._files.get(scope) is record:
            self._files.pop(scope, None)
        await self._persistent.invalidate(scope, file_id=record.file_id)
        if self._verified_cache is not None:
            await self._verified_cache.invalidate(scope, file_id=record.file_id)

    def _send_options(self, match, chat_id, reply_to_message_id, duration, video_id, username=None, *, source_url=None):
        label = f"{match.title[:240]} - {match.artist[:200]}"
        # Attribution belongs to this request, never to the shared audio
        # cache: the same song can be found in different Instagram posts.
        source_line = f'<a href="{escape(source_url, quote=True)}">Manba havolasi</a>\n' if source_url else ""
        result = {
            "chat_id": chat_id, "title": label[:300], "performer": username,
            "duration": round(duration),
            "caption": f"{escape(label)}\n"
                       f'{source_line}ㅤ\n'
                       f'{escape(username or "@hubm_bot")}',
            "parse_mode": "HTML",
            "request_timeout": min(self.settings.upload_timeout_seconds, self.settings.music_full_timeout_seconds),
        }
        return result

    async def _send_cached(self, bot, match, chat_id, reply_id, cached, *, source_url=None):
        try:
            async with asyncio.timeout(self.settings.music_full_timeout_seconds):
                username = await _bot_username(bot)
                with audio_stage("full", "cached_upload"):
                    await bot.send_audio(audio=cached.file_id,
                        **self._send_options(match, chat_id, reply_id, cached.duration, cached.video_id, username,
                                             source_url=source_url))
            return True
        except TelegramBadRequest as error:
            text = error.message.casefold()
            if any(marker in text for marker in ("wrong file", "file_id", "file identifier", "file reference")):
                return False
            raise FullMusicError("Telegram audio xabarini qabul qilmadi. Keyinroq qayta urinib ko‘ring.") from None
        except Exception:
            # An upload timeout/network failure has an uncertain outcome.
            # Never evict and re-upload automatically after such a failure.
            raise FullMusicError("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring.") from None

    async def _prepare_and_send(self, scope, bot, match, chat_id, reply_id, *, source_url=None):
        upload_started = False
        cover_task = None
        try:
            async with asyncio.timeout(self.settings.music_full_timeout_seconds):
                check = getattr(self.recognizer, "ensure_available", None) if self.verify_identity else None
                if callable(check):
                    check()
                cover_task = asyncio.create_task(bot_audio_cover(bot))
                root = Path(self.settings.temp_dir)
                root.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(prefix="full-music-", dir=root) as temporary:
                    username = await _bot_username(bot)
                    async with self._preparation_slots:
                        async with audio_slot(self._work_slots, "full"):
                            if callable(check):
                                check()
                            reserve = self._source_session.reserve_mb(SOURCE_RESERVE_MB) if self.concurrency == 1 else SOURCE_RESERVE_MB
                            if not audio_memory_available(audio_reserve_mb(self._work_slots, reserve)):
                                logger.warning("audio_admission_rejected kind=full_music reason=memory")
                                raise FullMusicBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                            with self._memory.claim(SOURCE_RESERVE_MB) as admitted:
                                if not admitted:
                                    raise FullMusicBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
                                audio, duration, video_id = await self._prepare_audio(match, Path(temporary), username=username)
                    try:
                        cover = await cover_task
                    except Exception:
                        cover = None
                    upload_started = True
                    label = f"{match.title[:240]} - {match.artist[:200]}"
                    filename = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", label).strip(" .")[:180] or "music"
                    with audio_stage("full", "upload"):
                        message = await bot.send_audio(audio=FSInputFile(audio, filename=f"{filename}.m4a"),
                            thumbnail=audio_thumbnail(cover),
                            **self._send_options(match, chat_id, reply_id, duration, video_id, username, source_url=source_url))
                    file_id = getattr(getattr(message, "audio", None), "file_id", None)
                    if not isinstance(file_id, str) or not file_id:
                        # The first send succeeded. Missing cache metadata is
                        # not permission to replay an already-sent message.
                        return None
                    record = _CachedAudio(file_id, duration, video_id,
                        monotonic() + self.settings.music_full_cache_ttl_seconds, audio.stat().st_size)
                    if self.settings.music_full_cache_ttl_seconds > 0:
                        self._prune(self._files)
                        self._files[scope] = record
                        self._bound(self._files)
            # Cache I/O cannot turn a confirmed upload into a delivery timeout.
            await self._persistent.store(scope, {"file_id": record.file_id, "duration": record.duration,
                "video_id": record.video_id, "size": record.size}, self.settings.music_full_cache_ttl_seconds)
            return record
        except FullMusicError:
            raise
        except MediaHubError as error:
            logger.warning("full_music_preparation_failed error=%s",type(error).__name__)
            raise FullMusicError(str(error)) from None
        except TimeoutError:
            text = ("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring." if upload_started else
                    "To‘liq qo‘shiq qidirish vaqti tugadi. Keyinroq qayta urinib ko‘ring.")
            raise FullMusicError(text) from None
        except Exception as error:
            logger.warning("full_music_failed error=%s upload_started=%s",type(error).__name__,upload_started)
            text = ("Audioni yuborish tasdiqlanmadi. Chatda audio borligini tekshiring." if upload_started else
                    "To‘liq qo‘shiqni olib bo‘lmadi. Keyinroq qayta urinib ko‘ring.")
            raise FullMusicError(text) from None
        finally:
            self._inflight.pop(scope, None)
            if cover_task is not None:
                cover_task.cancel()
                await asyncio.gather(cover_task, return_exceptions=True)

    async def _source_command(self, *args):
        reserve = self._source_session.reserve_mb(SOURCE_RESERVE_MB) if self.concurrency == 1 else SOURCE_RESERVE_MB
        if not audio_memory_available(audio_reserve_mb(self._work_slots, reserve)):
            logger.warning("audio_admission_rejected kind=youtube reason=memory")
            raise FullMusicBusy("Server xotirasi hozir band. Birozdan keyin qayta urinib ko‘ring.")
        package = Path(importlib.util.find_spec("yt_dlp").origin).resolve().parent
        try:
            async with asyncio.timeout(min(self.settings.music_full_timeout_seconds,
                                           30 if args[0] == "search" else self.settings.music_full_timeout_seconds)):
                with audio_stage("full", f"youtube_{args[0]}"):
                    code, output = await _run_process(
                        sys.executable, "-I", "-S", Path(__file__).with_name("full_music_source.py"),
                        "--package", package, *args,
                        source_session=self._source_session if self.concurrency == 1 else None,
                    )
        except TimeoutError:
            logger.warning("music_source_child_failed reason=timeout")
            raise FullMusicError("Musiqa manbasidan javob olish vaqti tugadi.") from None
        try:
            result = json.loads(output)
        except (ValueError, UnicodeError):
            raise FullMusicError("Musiqa manbasidan javob olinmadi.") from None
        if code != 0 or not isinstance(result, dict) or "error" in result:
            details = result if isinstance(result, dict) else {}
            reason = details.get("reason")
            if not isinstance(reason, str) or reason not in {
                "bot_check", "format_unavailable", "timeout", "tls", "challenge", "unavailable", "no_match",
            }:
                reason = "unavailable"
            status = details.get("status")
            status = status if type(status) is int and 100 <= status <= 599 else None
            if reason == "no_match":
                logger.info("music_source_no_match")
                raise FullMusicError("Bu qo‘shiqning nomi va ijrochisi mos to‘liq audiosi YouTube’da topilmadi.", text_key="full_music_not_found")
            logger.warning("music_source_child_failed reason=%s status=%s", reason, status)
            if reason == "bot_check" or status == 429:
                raise FullMusicUnavailable("YouTube hozir so‘rovni chekladi. Birozdan keyin qayta urinib ko‘ring.")
            raise FullMusicError("Musiqa manbasi vaqtincha mavjud emas.")
        return result

    async def _expected_duration(self, match):
        # A regional Apple catalog is optional metadata, not a prerequisite
        # for searching YouTube. Most recognition results contain no length.
        supplied = getattr(match, "duration_seconds", None)
        if supplied is None:
            return None
        if not _duration(supplied) or not MIN_FULL_DURATION <= supplied <= self.settings.music_full_max_duration_seconds:
            raise FullMusicError("Qo‘shiq davomiyligi audio yuklash limitiga mos emas.")
        return float(supplied)

    async def _search_candidates(self, match, expected_duration=None):
        query = search_query(match.title, match.artist, expected_duration)
        response = await self._source_command("search", query)
        try:
            entries = rank_candidates(response.get("entries"), match.title, match.artist,
                                      expected_duration, self.settings.music_full_max_duration_seconds)
        except ValueError:
            raise FullMusicError("Musiqa manbasi kutilmagan javob qaytardi.")
        return [_Candidate(entry["id"], entry["title"], entry["duration"]) for entry in entries]

    async def _prepare_source(self, match, directory, expected_duration):
        metadata = json.dumps({"title": match.title, "artist": match.artist, "duration": expected_duration,
                              "require_identity": not self.verify_identity},
                              ensure_ascii=True, allow_nan=False)
        response = await self._source_command("prepare", metadata, directory / "source-0.media",
            self.settings.music_full_max_size_mb * 1024 * 1024, self.settings.music_full_max_duration_seconds)
        rows, index = response.get("candidates"), response.get("candidate_index")
        if (not isinstance(rows, list) or not 1 <= len(rows) <= 3 or type(index) is not int
                or not 0 <= index < len(rows)):
            raise FullMusicError("Musiqa manbasi kutilmagan javob qaytardi.")
        candidates, seen = [], set()
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not VIDEO_ID.fullmatch(row["id"])
                    or row["id"] in seen or not isinstance(row.get("title"), str)
                    or not _duration(row.get("duration"))
                    or not MIN_FULL_DURATION <= row["duration"] <= self.settings.music_full_max_duration_seconds
                    or (expected_duration is not None and not _full_duration_matches(row["duration"], expected_duration))):
                raise FullMusicError("Musiqa manbasi kutilmagan javob qaytardi.")
            if not self.verify_identity and not metadata_matches(row, match.title, match.artist):
                raise FullMusicError("Manbadagi qo‘shiq nomi yoki ijrochisi mos kelmadi.")
            seen.add(row["id"])
            candidates.append(_Candidate(row["id"], row["title"][:500], float(row["duration"])))
        for stage in ("search", "download"):
            value = response.get(stage + "_ms")
            if _duration(value) and value >= 0:
                logger.info("music_source_stage stage=%s elapsed_ms=%.0f", stage, value)
        return candidates, response

    async def _prepare_audio(self, match, directory, *, username=None):
        expected_duration = await self._expected_duration(match)
        prefetched = directory / "source-0.media"
        try:
            candidates, prepared = await self._prepare_source(match, directory, expected_duration)
            first = prepared["candidate_index"]
            for index in range(first, len(candidates)):
                candidate = candidates[index]
                source = prefetched if index == first else directory / f"source-{index}.media"
                target = directory / f"music-{index}.m4a"
                samples = [directory / f"check-{index}-{slot}.wav" for slot in range(2)] if self.verify_identity else None
                accepted = False
                try:
                    response = prepared if index == first else await self._source_command("download", candidate.video_id, source,
                        self.settings.music_full_max_size_mb * 1024 * 1024, self.settings.music_full_max_duration_seconds)
                    duration, size = response.get("duration"), response.get("size")
                    if (response.get("id") != candidate.video_id or not _duration(duration)
                            or not MIN_FULL_DURATION <= duration <= self.settings.music_full_max_duration_seconds
                            or (expected_duration is not None and not _full_duration_matches(duration, expected_duration))
                            or type(size) is not int or not source.is_file()
                            or size != source.stat().st_size or not 0 < size <= self.settings.music_full_max_size_mb * 1024 * 1024):
                        continue
                    metadata = {"title": f"{match.title[:240]} - {match.artist[:200]}"}
                    if username:
                        metadata["performer"] = username
                    with audio_stage("full", "remux_and_validate"):
                        decoded_duration = await self._convert_audio(source, target, float(duration), samples=samples, **metadata)
                    if expected_duration is not None and not _full_duration_matches(decoded_duration, expected_duration):
                        continue
                    verified = True
                    if self.verify_identity:
                        with audio_stage("full", "fingerprints"):
                            verified = await self._verify_identity(target, match, decoded_duration, directory, index, samples=samples)
                    if verified:
                        accepted = True
                        return target, decoded_duration, candidate.video_id
                except (FullMusicBusy, FullMusicUnavailable):
                    raise
                except FullMusicError:
                    continue
                finally:
                    source.unlink(missing_ok=True)
                    for sample in samples or ():
                        sample.unlink(missing_ok=True)
                    if not accepted:
                        target.unlink(missing_ok=True)
        finally:
            prefetched.unlink(missing_ok=True)
            Path(f"{prefetched}.part").unlink(missing_ok=True)
        raise FullMusicError("Aynan shu qo‘shiqning tekshirilgan to‘liq audiosi topilmadi." if self.verify_identity
            else "Nomi va ijrochisi mos to‘liq audio topilmadi.", text_key="full_music_not_found")

    async def _convert_audio(self, source, target, declared_duration, *, title=None, performer=None, samples=None):
        max_bytes = self.settings.music_full_max_size_mb * 1024 * 1024
        metadata = []
        if title:
            metadata.extend(("-metadata", f"title={title}"))
        if performer:
            metadata.extend(("-metadata", f"artist={performer}"))
        code, output = await _run_process(
            audio_ffmpeg_binary(self.settings), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-y",
            "-protocol_whitelist", "file,pipe", "-threads", "1", "-i", source, "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-map_metadata", "-1", *metadata, "-threads", "1", "-c:a", "copy", "-movflags", "+faststart",
            "-t", str(self.settings.music_full_max_duration_seconds + 1), "-fs", str(max_bytes),
            "-progress", "pipe:1", "-stats_period", "1", target,
        )
        progress = output.decode("ascii", errors="ignore")
        timings = re.findall(r"(?m)^out_time_us=([0-9]+)\r?$", progress)
        duration = int(timings[-1]) / 1_000_000 if timings else 0
        tolerance = max(2, declared_duration * 0.02)
        if (code != 0 or "progress=end" not in progress or not target.is_file()
                or not 0 < target.stat().st_size <= max_bytes
                or not MIN_FULL_DURATION <= duration <= self.settings.music_full_max_duration_seconds
                or abs(duration - declared_duration) > tolerance):
            raise FullMusicError("Manba audiosi to‘liq emas yoki hajm limitidan katta.")
        # Decode the FINISHED file in full; split that one decode into the
        # two recognition windows instead of opening/decoding it twice more.
        graph, mapping, outputs = [], "0:a:0", []
        if samples is not None:
            if len(samples) != 2 or samples[0] == samples[1]:
                raise FullMusicError("Audio tekshiruvi uchun ikkita alohida namuna kerak.")
            second = min(60, max(0, declared_duration - 12))
            graph = ["-filter_complex_threads", "1", "-filter_complex",
                f"[0:a:0]asplit=3[whole][a][b];"
                f"[whole]asetnsamples=n=65536:p=0[verify];"
                f"[a]atrim=start=20:duration=12,asetpts=PTS-STARTPTS[first];"
                f"[b]atrim=start={second}:duration=12,asetpts=PTS-STARTPTS[second]"]
            mapping = "[verify]"
            for label, sample in zip(("[first]", "[second]"), samples):
                outputs.extend(("-map", label, "-vn", "-sn", "-dn", "-map_metadata", "-1", "-threads", "1",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-fs", "388096", sample))
        try:
            verification = ["-f", "null", "-"] if samples is None else [
                "-c:a", "pcm_s16le", "-f", "framecrc", "-"]
            reporting = ["-progress", "pipe:1", "-stats_period", "1"] if samples is None else []
            code, output = await _run_process(
                audio_ffmpeg_binary(self.settings), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-y",
                "-protocol_whitelist", "file,pipe", "-threads", "1", "-i", target, *graph, *outputs,
                "-map", mapping, "-vn", "-sn", "-dn", "-threads", "1",
                "-t", str(self.settings.music_full_max_duration_seconds + 1),
                *reporting, *verification,
                stdout_limit=262144 if samples is not None else MAX_STDOUT,
            )
            progress = output.decode("ascii", errors="ignore")
            timings = re.findall(r"(?m)^out_time_us=([0-9]+)\r?$", progress)
            if samples is None:
                decoded_duration = int(timings[-1]) / 1_000_000 if timings else 0
                # The null output reports AAC frame padding beyond the MP4
                # endpoint. Normalize only a sub-100ms difference, including
                # an otherwise complete file at the exact duration ceiling.
                if abs(decoded_duration - duration) <= .1:
                    decoded_duration = duration
            else:
                # FFmpeg's multi-output progress can end at a short WAV's
                # timestamp. Count the complete verifier's PCM samples instead.
                frames = re.findall(r"(?m)^\s*0,\s*-?\d+,\s*-?\d+,\s*(\d+),\s*\d+,\s*0x", progress)
                timebase = re.search(r"(?m)^#tb 0:\s*(\d+)/(\d+)", progress)
                decoded_duration = (sum(map(int, frames)) * int(timebase[1]) / int(timebase[2])
                                    if timebase and int(timebase[2]) > 0 else 0)
                # AAC's last decoded frame can contain a few padding samples
                # beyond the MP4 edit-list endpoint (including exactly 600s).
                if timebase and int(timebase[2]) > 0:
                    padding = 2048 * int(timebase[1]) / int(timebase[2])
                    if abs(decoded_duration - duration) <= padding:
                        decoded_duration = duration
            if (code != 0 or (samples is None and "progress=end" not in progress)
                    or not MIN_FULL_DURATION <= decoded_duration <= self.settings.music_full_max_duration_seconds
                    or abs(decoded_duration - declared_duration) > tolerance
                    or abs(decoded_duration - duration) > tolerance
                    or (samples is not None and not self._valid_samples(samples))):
                raise FullMusicError("Manba audiosi to‘liq emas yoki uni tekshirib bo‘lmadi.")
        except BaseException:
            for sample in samples or ():
                sample.unlink(missing_ok=True)
            raise
        return decoded_duration

    @staticmethod
    def _valid_samples(samples):
        try:
            if len(samples) != 2 or samples[0] == samples[1]:
                return False
            for sample in samples:
                if not 0 < sample.stat().st_size <= 388096:
                    return False
                with wave.open(str(sample), "rb") as clip:
                    if (clip.getnchannels() != 1 or clip.getsampwidth() != 2 or clip.getframerate() != 16000
                            or not 11.5 * 16000 <= clip.getnframes() <= 12 * 16000):
                        return False
            return True
        except (OSError, EOFError, wave.Error):
            return False

    async def _verify_identity(self, path, expected, duration, directory, index, *, samples=None):
        expected_key = _track_key(expected)
        if expected_key is None:
            return False
        segments = samples if samples is not None else [directory / f"check-{index}-{offset}.wav"
                    for offset in (20, min(60, max(0, duration - 12)))]
        try:
            if samples is not None:
                if not self._valid_samples(samples):
                    return False
            else:
                for offset, segment in zip((20, min(60, max(0, duration - 12))), segments):
                    if not await self.recognizer._extract_segment(path, segment, offset):
                        return False
            results = await self.recognizer._recognize_files(segments)
            return len(results) == 2 and all(_track_key(actual) == expected_key for actual in results)
        finally:
            for segment in segments:
                segment.unlink(missing_ok=True)

    async def close(self):
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self._files.clear()
        self._metadata.clear()
        await self._source_session.close()
