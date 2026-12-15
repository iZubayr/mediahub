import asyncio
import logging
import hashlib
from dataclasses import replace
from html import escape
from pathlib import Path
from time import perf_counter, time
from urllib.parse import urlparse

import asyncpg
import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import FSInputFile, InputFile

from .config import Settings
from .audio import prepare_audio
from .audio_cover import audio_thumbnail, bot_audio_cover
from .downloader import InstagramDownloader, MediaItem
from .errors import MediaHubError, MediaNotFound, UnsupportedMedia
from .limits import RateLimiter
from .media_cache import (
    CachedTelegramMedia,
    cached_media_from_message,
    invalidate_cached_media,
    load_cached_media,
    store_cached_media,
)
from .models import DownloadJob
from .music_ui import music_markup
from .media_transport import MediaTransport, media_client, transport_for
from .queue import DownloadQueue
from .runtime_settings import get_bool
from .streaming import StreamingInputFile, Relay, active_relay
from .texts import TEXT_DEFS_BY_KEY, get_text
from .worker_state import WorkerActivityTracker
from .validation import STORY_PATH, is_story_url, validate_instagram_url


logger = logging.getLogger(__name__)
CHAT_ACTION_TIMEOUT_SECONDS = 3
CACHE_TIMEOUT_SECONDS = 2
_status_tasks: dict[str, set[asyncio.Task]] = {}
_UNSET_COVER = object()


async def _cache_call(operation):
    # A slow/missing cache must not hold up the established streaming path.
    async with asyncio.timeout(CACHE_TIMEOUT_SECONDS):
        return await operation


def _story_cache_options(settings: Settings) -> dict[str, str]:
    visibility = "public" if settings.public_stories_enabled else "session"
    # Telegram file_ids belong to a bot. Never share session-only stories
    # with public requests, including after a provider/configuration switch.
    bot_key = hashlib.sha256(settings.telegram_bot_token.encode()).hexdigest()[:16]
    return {"story_scope": f"{visibility}:{bot_key}"}


def _story_cache_record(cached: CachedTelegramMedia | None, items: list[MediaItem], settings: Settings) -> CachedTelegramMedia | None:
    if cached is None or settings.story_cache_ttl_seconds <= 0:
        return None
    expiries = [item.expires_at for item in items if item.expires_at is not None]
    if len(expiries) != len(items) or not expiries:
        return None
    return replace(cached, expires_at=min(*expiries, time() + settings.story_cache_ttl_seconds))


async def _status_text(pool: asyncpg.Pool, key: str, **format_args) -> str:
    """Status reporting must still work when customized texts cannot load."""
    try:
        async with asyncio.timeout(2):
            return await get_text(pool, key, **format_args)
    except Exception as error:
        logger.warning("status_text_read_failed key=%s error=%s", key, type(error).__name__)
        return TEXT_DEFS_BY_KEY[key].default.format(**format_args)


async def update_status(bot: Bot, job: DownloadJob, text: str) -> None:
    try:
        async with asyncio.timeout(CHAT_ACTION_TIMEOUT_SECONDS):
            await bot.edit_message_text(
                chat_id=job.chat_id,
                message_id=job.status_message_id,
                text=text,
            )
    except (TelegramAPIError, TimeoutError):
        logger.warning("status_update_failed job_id=%s", job.job_id, exc_info=True)


async def delete_status(bot: Bot, job: DownloadJob) -> bool:
    """Remove our progress message without holding a worker on a slow API."""
    try:
        async with asyncio.timeout(CHAT_ACTION_TIMEOUT_SECONDS):
            await bot.delete_message(chat_id=job.chat_id, message_id=job.status_message_id)
        return True
    except TelegramBadRequest as error:
        if "message to delete not found" in error.message.lower():
            return True
        logger.warning("status_delete_failed job_id=%s", job.job_id)
    except (TelegramAPIError, TimeoutError):
        # Failure to tidy the chat must not turn a delivered video into a
        # failed job. Leave a completed status if deletion is unavailable.
        logger.warning("status_delete_failed job_id=%s", job.job_id)
    return False


async def _acknowledge_delivery(bot: Bot, queue: DownloadQueue, job: DownloadJob, status: str) -> None:
    if job.source_message_id is None:
        await queue.acknowledge(job)
        return
    message_id = await queue.acknowledge(job, status=status)
    if message_id != job.source_message_id or status != "completed":
        return
    try:
        async with asyncio.timeout(CHAT_ACTION_TIMEOUT_SECONDS):
            await bot.delete_message(chat_id=job.chat_id, message_id=message_id)
    except (TelegramAPIError, TimeoutError):
        # Missing group permissions or a slow API must not undo delivery.
        logger.warning("source_message_delete_failed job_id=%s", job.job_id)


def notify_status_text(bot: Bot, job: DownloadJob, pool: asyncpg.Pool, key: str, **format_args) -> None:
    """Fire-and-forget status update where even the text lookup (get_text,
    a cache or DB read) happens inside the background task instead of being
    awaited before scheduling it. The earlier version awaited get_text()
    inline and only made the Telegram edit itself non-blocking, which still
    left a small but real delay on the critical path for every status
    update, multiplied by however many items are in a carousel.
    """

    async def _run() -> None:
        try:
            text = await _status_text(pool, key, **format_args)
            await update_status(bot, job, text)
        except Exception:
            logger.warning("background_status_failed job_id=%s", job.job_id)

    job_key = str(job.job_id)
    tasks = _status_tasks.setdefault(job_key, set())
    task = asyncio.create_task(_run())
    tasks.add(task)

    def finished(task: asyncio.Task) -> None:
        tasks.discard(task)
        if not tasks and _status_tasks.get(job_key) is tasks:
            _status_tasks.pop(job_key, None)

    task.add_done_callback(finished)


async def _stop_status_updates(job: DownloadJob) -> None:
    tasks = _status_tasks.pop(str(job.job_id), set())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _keep_job_alive(queue: DownloadQueue, job: DownloadJob, interval: float = 20) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await queue.touch(job)
        except Exception:
            logger.warning("job_heartbeat_failed job_id=%s", job.job_id)


async def send_items(
    bot: Bot,
    pool: asyncpg.Pool,
    downloader: InstagramDownloader,
    settings: Settings,
    job: DownloadJob,
    items: list[MediaItem],
    total: int,
) -> CachedTelegramMedia | None:
    """Sends every item in `items`, with up to 2 uploads in flight at once.
    Telegram upload requests are the single biggest remaining cost in the
    total pipeline (network-bound, not CPU-bound), so overlapping a couple
    of them meaningfully cuts total time for multi-image carousels versus
    sending strictly one-at-a-time, without saturating Telegram's per-chat
    rate limits the way full parallelism across a large carousel could.
    """
    caption_base = await build_caption(pool, job.source_url)
    semaphore = asyncio.Semaphore(2)
    story_match = STORY_PATH.fullmatch(urlparse(job.source_url).path) if is_story_url(job.source_url) else None
    # Exact links have a cache fast path before extraction. A username link
    # must resolve its current list, then reuse/cache each exact story ID.
    cache_story_items = story_match is not None and (not story_match.group(2) or total > 1)
    options = _story_cache_options(settings) if cache_story_items else {}
    ttl = min(settings.story_cache_ttl_seconds, settings.telegram_file_cache_ttl_seconds) if cache_story_items else 0

    async def _send_with_limit(index: int, item: MediaItem) -> CachedTelegramMedia | None:
        async with semaphore:
            notify_status_text(bot, job, pool, "uploading", index=index, total=total)
            source_url = item.source_url if cache_story_items and ttl > 0 else None
            if source_url:
                try:
                    cached = await _cache_call(load_cached_media(pool, source_url, ttl, **options))
                except Exception as error:
                    logger.warning("story_file_cache_read_failed error=%s", type(error).__name__)
                    cached = None
                if cached is not None and cached.media_type == item.media_type:
                    caption = f"{caption_base} • {index}/{total}" if total > 1 else caption_base
                    try:
                        await send_cached_item(bot, pool, settings, job, cached, caption=caption)
                    except TelegramBadRequest:
                        try:
                            await _cache_call(invalidate_cached_media(pool, source_url, file_id=cached.file_id, **options))
                        except Exception as error:
                            logger.warning("story_file_cache_invalidate_failed error=%s", type(error).__name__)
                    else:
                        return cached
            sent = await send_item(bot, downloader, settings, job, item, index, total, caption_base)
            if source_url and (item.media_type != "video" or item.has_audio is True):
                record = _story_cache_record(sent, [item], settings)
                if record is not None:
                    try:
                        # Global retention avoids pruning day-long post entries
                        # whenever a short-lived story is inserted.
                        await _cache_call(store_cached_media(pool, source_url, record,
                            settings.telegram_file_cache_ttl_seconds, **options))
                    except Exception as error:
                        logger.warning("story_file_cache_write_failed error=%s", type(error).__name__)
            return sent

    tasks = [asyncio.create_task(_send_with_limit(index, item)) for index, item in enumerate(items, start=1)]
    try:
        sent = await asyncio.gather(*tasks)
        # Cache only an all-or-nothing single delivery. A partial carousel
        # cache could duplicate already-sent slides during recovery.
        return sent[0] if total == 1 and sent else None
    except BaseException:
        # gather does not cancel siblings on failure. Close their source
        # connections before the job releases its worker/queue slot.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _send_items_with_heartbeat(
    bot: Bot,
    pool: asyncpg.Pool,
    downloader: InstagramDownloader,
    settings: Settings,
    job: DownloadJob,
    items: list[MediaItem],
    total: int,
    heartbeat_interval_seconds: float = 20,
) -> CachedTelegramMedia | None:
    """Wraps send_items with a periodic "still working" status update for
    uploads that take a while (typically a single large video, where
    send_items itself has no natural progress steps to report between
    start and finish). Without this, a multi-minute upload leaves the same
    status text on screen the whole time, which reads as the bot having
    frozen. The heartbeat task is cancelled the moment send_items actually
    finishes, so a fast upload never shows it at all.
    """

    async def _heartbeat() -> None:
        elapsed = 0.0
        while True:
            await asyncio.sleep(heartbeat_interval_seconds)
            elapsed += heartbeat_interval_seconds
            notify_status_text(bot, job, pool, "still_uploading", elapsed_seconds=int(elapsed))

    heartbeat_task = asyncio.create_task(_heartbeat())
    try:
        return await send_items(bot, pool, downloader, settings, job, items, total)
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)


async def build_caption(pool: asyncpg.Pool, source_url: str) -> str:
    """Builds the caption. When the "caption link" toggle is on (default):
    1. A hidden link — the editable "link text" wrapped in <a href> pointing
       at the original Instagram post/reel URL. Tapping it opens the
       original post; Telegram does not render a link preview for links
       inside a photo/video caption (only in plain text messages), so
       there's nothing further to configure there.
    2. The plain editable caption text on the line below.
    When the toggle is off, only the plain caption text is sent (no link
    line at all) — useful if the link isn't needed for a while without
    having to clear the link-text field itself.
    Requires HTML parse mode to be set on the Bot instance sending this
    (see webhook.py's Bot(default=...) setup) —
    otherwise Telegram would show the raw <a href=...> markup as text.
    """
    link_enabled, link_text, caption_text = await asyncio.gather(
        get_bool(pool, "caption_link_enabled", True),
        get_text(pool, "media_caption_link_text"),
        get_text(pool, "media_caption"),
    )
    escaped_caption = escape(caption_text)
    if not link_enabled:
        return escaped_caption
    escaped_url = escape(source_url, quote=True)
    escaped_link_text = escape(link_text)
    return f'<a href="{escaped_url}">{escaped_link_text}</a>\n{escaped_caption}'


async def send_item(
    bot: Bot,
    downloader: InstagramDownloader,
    settings: Settings,
    job: DownloadJob,
    item: MediaItem,
    index: int,
    total: int,
    caption_base: str,
) -> CachedTelegramMedia | None:
    caption = f"{caption_base} • {index}/{total}" if total > 1 else caption_base
    markup = music_markup(job.source_url, index - 1, music_enabled=settings.music_enabled) if (
        job.chat_id == job.user_id
        and item.media_type == "video" and item.has_audio is not False
    ) else None
    # No download-to-disk or conversion fallback, including on upload errors.
    # A request-wide deadline bounds source reads, Telegram upload and flood
    # waits together. Never replay an upload with an uncertain outcome.
    timeout = httpx.Timeout(connect=15, read=settings.download_timeout_seconds, write=30, pool=15)
    try:
        async with asyncio.timeout(settings.upload_timeout_seconds):
            async with media_client(transport_for(downloader), timeout) as client:
                for attempt in range(settings.retry_attempts + 1):
                    relay = active_relay.get()
                    prepared = relay.take(item) if relay and not attempt else None
                    direct_file = prepared or StreamingInputFile(item, settings, client)
                    upload_started = perf_counter()
                    logger.info("stream_upload_started job_id=%s index=%s type=%s attempt=%s", job.job_id, index, item.media_type, attempt + 1)
                    try:
                        message = await _send_file(bot, job.chat_id, item, direct_file, caption,
                            settings.upload_timeout_seconds, reply_markup=markup)
                        logger.info("stream_upload_completed job_id=%s index=%s bytes=%s elapsed_ms=%.0f",
                                    job.job_id, index, direct_file.bytes_sent, (perf_counter() - upload_started) * 1000)
                        return cached_media_from_message(message, item.media_type)
                    except TelegramRetryAfter as error:
                        if attempt >= settings.retry_attempts:
                            raise
                        # Telegram explicitly rejected this request: safe to retry.
                        await asyncio.sleep(error.retry_after)
                    except TelegramAPIError:
                        if direct_file.source_error is not None:
                            raise direct_file.source_error from None
                        raise
    except (TimeoutError, TelegramNetworkError):
        raise UnsupportedMedia(
            "Telegram’ga yuklash uzildi yoki vaqt tugadi. Yuborish tasdiqlanmadi; "
            "chatda media borligini tekshiring, kelmagan bo‘lsa havolani qayta yuboring."
        ) from None


async def _send_file(
    bot: Bot,
    chat_id: int,
    item: MediaItem,
    input_file: InputFile | str,
    caption: str,
    request_timeout: int = 180,
    *, reply_markup=None,
) -> object:
    if item.media_type == "video":
        return await bot.send_video(
            chat_id=chat_id,
            video=input_file,
            caption=caption,
            supports_streaming=True,
            width=item.width,
            height=item.height,
            duration=item.duration,
            request_timeout=request_timeout,
            reply_markup=reply_markup,
        )
    elif item.media_type == "audio":
        return await bot.send_audio(chat_id=chat_id, audio=input_file, caption=caption, request_timeout=request_timeout)
    elif item.media_type == "photo":
        return await bot.send_photo(chat_id=chat_id, photo=input_file, caption=caption, request_timeout=request_timeout)
    return await bot.send_document(chat_id=chat_id, document=input_file, caption=caption, request_timeout=request_timeout)


async def send_audio_items(
    bot: Bot, pool: asyncpg.Pool, settings: Settings, job: DownloadJob, items: list[MediaItem],
    *, transport: MediaTransport | None = None,
    cover=_UNSET_COVER, cache_record: list[CachedTelegramMedia] | None = None,
) -> int:
    # Never send carousel photos or a video fallback in audio mode.
    videos = [item for item in items if item.media_type == "video" and item.has_audio is not False]
    if not videos:
        raise UnsupportedMedia("Bu havolada ovozli video topilmadi. Ovozli video yoki Reel havolasini yuboring.")
    caption_base = await build_caption(pool, job.source_url)
    directory = Path(settings.temp_dir) / str(job.job_id)
    timeout = httpx.Timeout(connect=15, read=settings.download_timeout_seconds, write=30, pool=15)
    # Fetch once, in parallel with download/extraction; repeated jobs use RAM.
    async def resolve_cover():
        return await bot_audio_cover(bot) if cover is _UNSET_COVER else cover
    cover_task = asyncio.create_task(resolve_cover())
    try:
        return await _send_audio_with_cover(bot, pool, settings, job, videos, caption_base, directory, timeout, cover_task, transport, cache_record)
    finally:
        cover_task.cancel()
        await asyncio.gather(cover_task, return_exceptions=True)


async def _send_audio_with_cover(
    bot: Bot, pool: asyncpg.Pool, settings: Settings, job: DownloadJob,
    videos: list[MediaItem], caption_base: str, directory: Path,
    timeout: httpx.Timeout, cover_task: asyncio.Task[bytes | None],
    transport: MediaTransport | None = None,
    cache_record: list[CachedTelegramMedia] | None = None,
) -> int:
    async with media_client(transport, timeout) as client:
        for index, item in enumerate(videos, 1):
            notify_status_text(bot, job, pool, "audio_processing", index=index, total=len(videos))
            if transport is None:
                target = await prepare_audio(bot, client, item, settings, directory, index)
            else:
                async with transport.audio_slots:
                    target = await prepare_audio(bot, client, item, settings, directory, index)
            cover = await cover_task
            caption = f"{caption_base} • {index}/{len(videos)}" if len(videos) > 1 else caption_base
            try:
                async with asyncio.timeout(settings.upload_timeout_seconds):
                    for attempt in range(settings.retry_attempts + 1):
                        try:
                            sent = await bot.send_audio(
                                chat_id=job.chat_id, audio=FSInputFile(target, filename=f"@hubm_bot{target.suffix}"), caption=caption,
                                request_timeout=settings.upload_timeout_seconds,
                                thumbnail=audio_thumbnail(cover),
                            )
                            if len(videos) == 1 and cache_record is not None:
                                cached = cached_media_from_message(sent, "audio")
                                if cached is not None:
                                    cache_record.append(cached)
                            break
                        except TelegramRetryAfter as error:
                            if attempt >= settings.retry_attempts:
                                raise
                            await asyncio.sleep(error.retry_after)
            except (TimeoutError, TelegramNetworkError):
                raise UnsupportedMedia(
                    "Telegram’ga audio yuborish tasdiqlanmadi. Chatda audio borligini tekshiring."
                ) from None
            finally:
                target.unlink(missing_ok=True)
    return len(videos)


async def send_cached_item(
    bot: Bot,
    pool: asyncpg.Pool,
    settings: Settings,
    job: DownloadJob,
    cached: CachedTelegramMedia,
    *, caption: str | None = None,
) -> None:
    """Send Telegram's own stored copy without contacting Instagram."""
    if caption is None:
        caption = await build_caption(pool, job.source_url)
    item = MediaItem(url="", filename="cached", media_type=cached.media_type)
    started = perf_counter()
    try:
        async with asyncio.timeout(settings.upload_timeout_seconds):
            for attempt in range(settings.retry_attempts + 1):
                try:
                    await _send_file(
                        bot,
                        job.chat_id,
                        item,
                        cached.file_id,
                        caption,
                        settings.upload_timeout_seconds,
                        reply_markup=music_markup(job.source_url, music_enabled=settings.music_enabled) if (
                            job.chat_id == job.user_id and cached.media_type == "video"
                        ) else None,
                    )
                    logger.info(
                        "telegram_file_cache_sent job_id=%s type=%s elapsed_ms=%.0f",
                        job.job_id,
                        cached.media_type,
                        (perf_counter() - started) * 1000,
                    )
                    return
                except TelegramRetryAfter as error:
                    if attempt >= settings.retry_attempts:
                        raise
                    await asyncio.sleep(error.retry_after)
    except (TimeoutError, TelegramNetworkError):
        raise UnsupportedMedia(
            "Telegram’ga yuklash uzildi yoki vaqt tugadi. Yuborish tasdiqlanmadi; "
            "chatda media borligini tekshiring, kelmagan bo‘lsa havolani qayta yuboring."
        ) from None


async def user_error_message(pool: asyncpg.Pool, error: Exception) -> str:
    if isinstance(error, MediaHubError):
        return str(error)
    if isinstance(error, TelegramAPIError):
        return "Faylni Telegram’ga yuborishda xatolik yuz berdi."
    return await _status_text(pool, "unexpected_download_error")


async def process_job(
    bot: Bot,
    pool: asyncpg.Pool,
    queue: DownloadQueue,
    limiter: RateLimiter,
    downloader: InstagramDownloader,
    settings: Settings,
    job: DownloadJob,
) -> None:
    status = "completed"
    media_type: str | None = None
    item_count = 0
    cancelled = False
    cache_to_store: CachedTelegramMedia | None = None
    cache_options = {}
    audio_cover = None
    cover_task = asyncio.create_task(bot_audio_cover(bot)) if job.audio_only else None
    job_started = perf_counter()
    lease_task = asyncio.create_task(_keep_job_alive(queue, job))
    relay = None
    token = None
    try:
        if job.interrupted:
            raise UnsupportedMedia(
                "Yuklash server uzilishi sababli to‘xtadi. Ayrim fayllar oldin yuborilgan bo‘lishi mumkin. "
                "Yetishmayotgan media uchun havolani qayta yuboring."
            )
        # Recheck queued jobs too: an admin may have been removed since
        # enqueueing, or a job may have bypassed the message router.
        validate_instagram_url(job.source_url,
            allow_stories=job.user_id in settings.admin_id_set or settings.public_stories_enabled)
        story = is_story_url(job.source_url)
        if story and not settings.public_stories_enabled and not settings.instagram_story_cookies_enabled:
            raise UnsupportedMedia("Public story olish xizmati yoqilmagan.")
        cache_ttl = settings.telegram_file_cache_ttl_seconds
        if story:
            cache_options.update(_story_cache_options(settings))
            cache_ttl = min(cache_ttl, settings.story_cache_ttl_seconds)
        notify_status_text(bot, job, pool, "checking")
        partial = False
        cache_hit = False
        cached: CachedTelegramMedia | None = None
        try:
            audio_cover = await cover_task if cover_task is not None else None
            if job.audio_only:
                digest = hashlib.sha256(audio_cover or b"").hexdigest()
                cache_options["variant"] = f"audio:m4a-copy-mp3-v2:{digest}"
            cached = await _cache_call(load_cached_media(
                pool,
                job.source_url,
                cache_ttl,
                **cache_options,
            ))
        except Exception as cache_error:
            # The cache is an optimization. A migration/pool issue must not
            # prevent the established Instagram streaming path from working.
            logger.warning(
                "telegram_file_cache_read_failed job_id=%s error=%s",
                job.job_id,
                type(cache_error).__name__,
            )

        result = None
        if cached is not None and not story:
            # A durable Telegram file ID does not prove the post is still public.
            resolve_started = perf_counter()
            result = await downloader.resolve(job.source_url)
            logger.info("media_resolved job_id=%s elapsed_ms=%.0f", job.job_id, (perf_counter() - resolve_started) * 1000)
            source_type = "video" if job.audio_only else cached.media_type
            if result.partial or len(result.items) != 1 or result.items[0].media_type != source_type:
                cached = None

        if cached is not None:
            notify_status_text(bot, job, pool, "uploading", index=1, total=1)
            try:
                await send_cached_item(bot, pool, settings, job, cached)
            except TelegramBadRequest:
                # Telegram definitively rejected the request, so no media was
                # sent and it is safe to invalidate then use the normal path.
                logger.warning("telegram_file_cache_rejected job_id=%s", job.job_id)
                try:
                    await _cache_call(invalidate_cached_media(pool, job.source_url, file_id=cached.file_id, **cache_options))
                except Exception as cache_error:
                    logger.warning(
                        "telegram_file_cache_invalidate_failed job_id=%s error=%s",
                        job.job_id,
                        type(cache_error).__name__,
                    )
            else:
                cache_hit = True
                media_type = cached.media_type
                item_count = 1

        if not cache_hit:
            if result is None:
                if (not story and not job.audio_only and getattr(settings, "stream_first", False) is True
                        and transport_for(downloader) is not None):
                    relay = Relay(settings, downloader.transport.client)
                    token = active_relay.set(relay)
                resolve_started = perf_counter()
                if story and job.user_id not in settings.admin_id_set:
                    # Public mode must never borrow the owner's cookie session,
                    # even if it could see a private profile that this user cannot.
                    result = await downloader.resolve(job.source_url, allow_story_session=False)
                else:
                    result = await downloader.resolve(job.source_url)
                logger.info("media_resolved job_id=%s elapsed_ms=%.0f", job.job_id, (perf_counter() - resolve_started) * 1000)
            items = result.items
            total = len(items)
            item_count = total
            media_type = items[0].media_type if items else None
            partial = result.partial

            if job.audio_only:
                audio_cache = []
                item_count = await send_audio_items(
                    bot, pool, settings, job, items, transport=transport_for(downloader),
                    cover=audio_cover, cache_record=audio_cache,
                )
                media_type = "audio"
                if not partial and audio_cache:
                    cache_to_store = audio_cache[0]
            else:
                sent_cache = await _send_items_with_heartbeat(
                    bot, pool, downloader, settings, job, items, total
                )
                if (
                    not partial and total == 1 and sent_cache is not None
                    and (items[0].media_type != "video" or items[0].has_audio is True)
                ):
                    cache_to_store = sent_cache
            if story:
                cache_to_store = _story_cache_record(cache_to_store, items, settings)
        await _stop_status_updates(job)

        if partial:
            status = "partial"
            await update_status(bot, job, await _status_text(pool, "partial_carousel"))
        elif not await delete_status(bot, job):
            await update_status(bot, job, await _status_text(pool, "done"))
        logger.info("job_completed job_id=%s items=%s partial=%s cache_hit=%s elapsed_ms=%.0f",
                    job.job_id, item_count, partial, cache_hit, (perf_counter() - job_started) * 1000)
    except asyncio.CancelledError:
        cancelled = True
        raise
    except Exception as error:
        status = "failed"
        if isinstance(error, MediaHubError):
            logger.info("job_unavailable job_id=%s reason=%s", job.job_id, type(error).__name__)
        else:
            logger.exception("job_failed job_id=%s", job.job_id)
        message = await user_error_message(pool, error)
        await _stop_status_updates(job)
        icon = "ℹ️" if isinstance(error, MediaNotFound) else "❌"
        await update_status(bot, job, f"{icon} {message}")
    finally:
        if relay is not None:
            active_relay.reset(token)
            await asyncio.gather(relay.close(), return_exceptions=True)
        if cover_task is not None:
            cover_task.cancel()
            await asyncio.gather(cover_task, return_exceptions=True)
        lease_task.cancel()
        await asyncio.gather(lease_task, return_exceptions=True)
        await _stop_status_updates(job)
        # Clean temporary files and acknowledge the job independently.
        # Submitted links must never be copied to a per-user history.
        if cancelled:
            # A graceful shutdown must not acknowledge an unfinished job.
            # Its status message is still needed by the next worker process.
            operations = ("interrupt", "cleanup")
            results = await asyncio.gather(
                queue.interrupt(job), downloader.cleanup(str(job.job_id)), return_exceptions=True,
            )
        else:
            operations = ("cleanup", "acknowledge")
            finalizers = [
                downloader.cleanup(str(job.job_id)),
                _acknowledge_delivery(bot, queue, job, status),
            ]
            if cache_to_store is not None:
                operations += ("file_cache",)
                finalizers.append(
                    _cache_call(store_cached_media(
                        pool,
                        job.source_url,
                        cache_to_store,
                        settings.telegram_file_cache_ttl_seconds,
                        **cache_options,
                    ))
                )
            results = await asyncio.gather(*finalizers, return_exceptions=True)
        for operation, result in zip(operations, results):
            if isinstance(result, BaseException):
                logger.error("job_finalization_failed job_id=%s operation=%s error=%s", job.job_id, operation, type(result).__name__)


async def worker_loop(
    bot: Bot,
    pool: asyncpg.Pool,
    queue: DownloadQueue,
    limiter: RateLimiter,
    downloader: InstagramDownloader,
    settings: Settings,
    activity_tracker: WorkerActivityTracker | None = None,
) -> None:
    while True:
        try:
            job = await queue.claim()
        except Exception:
            # A transient DB/network hiccup here must not kill this loop —
            # without this guard, one failed claim() would propagate out of
            # asyncio.gather() in main() and take the entire worker process
            # offline until someone notices and restarts it by hand.
            logger.exception("queue_claim_failed")
            await asyncio.sleep(settings.poll_interval_seconds)
            continue

        if job is None:
            if activity_tracker is not None:
                await activity_tracker.wait_for_work(settings.poll_interval_seconds)
            else:
                await asyncio.sleep(settings.poll_interval_seconds)
            continue

        if activity_tracker is not None:
            await activity_tracker.enter()
        try:
            await process_job(bot, pool, queue, limiter, downloader, settings, job)
        except Exception:
            # process_job already handles and reports expected errors to the
            # user; this is a final safety net for anything that slipped
            # through, so a single bad job can't kill the whole worker.
            logger.exception("process_job_crashed job_id=%s", job.job_id)
        finally:
            if activity_tracker is not None:
                await activity_tracker.exit()


async def stuck_job_recovery_loop(queue: DownloadQueue, settings: Settings, notify=None) -> None:
    # Heartbeats distinguish slow living jobs from abandoned ones. Do not
    # re-upload uncertain deliveries automatically after a process crash.
    while True:
        await asyncio.sleep(30)
        try:
            recovered = await queue.recover_stuck()
            if recovered and notify is not None:
                notify()
        except Exception:
            logger.exception("stuck_job_recovery_failed")


async def _supervised_worker(
    bot: Bot,
    pool: asyncpg.Pool,
    queue: DownloadQueue,
    limiter: RateLimiter,
    downloader: InstagramDownloader,
    settings: Settings,
    worker_index: int,
    activity_tracker: WorkerActivityTracker | None = None,
) -> None:
    """Wraps worker_loop so that if it ever exits unexpectedly (it shouldn't,
    since worker_loop already catches everything internally, but this is a
    last-resort safety net), it gets logged and restarted instead of quietly
    reducing worker capacity until the whole process is restarted by hand."""
    while True:
        try:
            await worker_loop(bot, pool, queue, limiter, downloader, settings, activity_tracker)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("worker_%s_crashed_restarting", worker_index)
            await asyncio.sleep(5)


async def rate_limit_cleanup_loop(limiter: RateLimiter) -> None:
    """Periodically deletes old rate-minute buckets, replacing the inline
    per-request cleanup that used to run on every single allow_request()
    call (an extra DB round-trip on every incoming message for a cleanup
    that only needs to happen occasionally)."""
    while True:
        await asyncio.sleep(120)
        try:
            await limiter.cleanup_old_buckets()
        except Exception:
            logger.exception("rate_limit_cleanup_failed")


async def main() -> None:
    raise SystemExit("Workers are embedded in the webhook server. Run python -m app.webhook; do not run a separate worker Service.")


if __name__ == "__main__":
    asyncio.run(main())
