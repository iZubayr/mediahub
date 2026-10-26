import asyncio
import logging
from contextlib import suppress
from collections import OrderedDict, deque
from time import perf_counter
from time import monotonic
from html import escape

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    KeyboardButton,
    Message,
    MenuButtonCommands,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from .admin import create_admin_router, is_admin
from .audio_mode import delete_audio_messages, stop_audio_session
from .audio_resources import AudioSlots
from .config import Settings
from .downloader import InstagramDownloader
from .errors import AuthenticationRequired, InvalidInstagramUrl, QueueFull
from .instagram_session import require_story_session
from .inline import InlineService, create_inline_router
from .force_sub import ForceSubscribeMiddleware
from .limits import RateLimiter
from .models import DownloadJob
from .music import MusicService, MusicRecognitionError
from .music_ui import MUSIC_CALLBACK_PREFIX, FULL_MUSIC_CALLBACK_PREFIX, POST_AUDIO_CALLBACK_PREFIX, music_source, post_audio_source
from .full_music import FullMusicService, FullMusicError
from .post_audio import PostAudioService, PostAudioError
from .audio_timing import audio_stage
from .queue import DownloadQueue
from .runtime_settings import RATE_LIMIT_DEFS_BY_KEY, get_int
from .texts import TEXT_DEFS_BY_KEY, get_error_text, get_text
from .ui_constants import ADMIN_PANEL_BUTTON_TEXT
from .users import UserTracker, upsert_user
from .validation import extract_urls, is_story_url, validate_instagram_url
from .worker_state import WorkerActivityTracker


logger = logging.getLogger(__name__)


async def answer_callback(callback: CallbackQuery, *args, **kwargs):
    """An expired spinner must not discard a persisted, validated request."""
    try:
        return await callback.answer(*args, **kwargs)
    except TelegramBadRequest as error:
        text = error.message.casefold()
        if "query is too old" not in text and "query id is invalid" not in text:
            raise
        logger.info("callback_ack_expired")


USER_COMMANDS = [
    BotCommand(command="start", description="Botni boshlash"),
    BotCommand(command="help", description="Yordam"),
]

ADMIN_EXTRA_COMMANDS = [
    BotCommand(command="admin", description="🛠 Admin panel"),
]


def admin_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=ADMIN_PANEL_BUTTON_TEXT)]],
        resize_keyboard=True,
        is_persistent=True,
    )


async def setup_menu_button(bot: Bot, settings: Settings) -> None:
    """Configures the ☰ menu button next to the message input. For everyone,
    it shows the default command list (/start, /help, /audio). For each admin ID
    individually, it additionally lists /admin — so tapping ☰ then "Admin
    panel" opens the same inline-button panel /admin does, without typing
    anything, and without exposing that option to non-admin users (Telegram
    command scopes are per-chat, so a chat-specific command list is only
    ever visible to that one user).
    """
    await bot.set_my_commands(commands=USER_COMMANDS, scope=BotCommandScopeDefault())
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())

    for admin_id in settings.admin_id_set:
        try:
            await bot.set_my_commands(
                commands=USER_COMMANDS + ADMIN_EXTRA_COMMANDS,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception:
            # Most common cause: this admin has never started a chat with
            # the bot yet, so Telegram has no chat to scope commands to.
            # Not fatal — falls back to the default list until they do.
            logger.warning("menu_button_setup_failed_for_admin admin_id=%s", admin_id, exc_info=True)


def create_dispatcher(
    settings: Settings,
    pool: asyncpg.Pool,
    activity_tracker: WorkerActivityTracker | None = None,
    downloader: InstagramDownloader | None = None,
    scheduler=None,
) -> Dispatcher:
    """Persist each request once, then use the local scheduler when available."""
    dispatcher = Dispatcher()
    dispatcher.message.middleware(ForceSubscribeMiddleware(settings, pool))
    dispatcher.callback_query.middleware(ForceSubscribeMiddleware(settings, pool))
    dispatcher.inline_query.middleware(ForceSubscribeMiddleware(settings, pool))
    inline_service = InlineService(settings, pool, getattr(downloader, "transport", None) if isinstance(downloader, InstagramDownloader) else None,
        downloader=downloader)
    dispatcher["inline_service"] = inline_service
    dispatcher.include_router(create_inline_router(inline_service))

    @dispatcher.shutdown()
    async def close_inline():
        await inline_service.close()

    music_service = MusicService(settings, downloader, pool)
    full_music_service = FullMusicService(settings, music_service, pool)
    post_audio_service = PostAudioService(settings, music_service, pool)
    music_tasks: set[asyncio.Task] = set()
    music_users: set[int] = set()
    full_music_users: set[int] = set()
    post_audio_users: set[int] = set()
    music_limits: OrderedDict[int, deque[float]] = OrderedDict()
    audio_limits: OrderedDict[int, deque[float]] = OrderedDict()
    music_slots = AudioSlots(settings.music_concurrency)
    post_slots = AudioSlots(settings.audio_concurrency)
    music_closing = False
    dispatcher["music_service"] = music_service
    dispatcher["music_tasks"] = music_tasks
    dispatcher["full_music_service"] = full_music_service
    dispatcher["post_audio_service"] = post_audio_service

    @dispatcher.shutdown()
    async def close_music():
        nonlocal music_closing
        music_closing = True
        for task in list(music_tasks):
            task.cancel()
        await asyncio.gather(*list(music_tasks), return_exceptions=True)
        await full_music_service.close()
        await post_audio_service.close()
        await music_service.close()

    queue = DownloadQueue(pool, settings)
    limiter = RateLimiter(pool, settings)
    user_tracker = UserTracker(pool, persist=lambda *args: upsert_user(*args))

    # Admin router is included first: /broadcast's text-capture handler must
    # see the admin's next message before the generic link_handler below
    # tries to parse it as an Instagram URL.
    dispatcher.include_router(create_admin_router(settings, pool,
        on_limits_changed=lambda: current_music_limits()))

    router = Router()

    async def delete_audio_progress(bot: Bot, message: Message) -> None:
        try:
            await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id, request_timeout=5)
        except (TelegramAPIError, TimeoutError) as error:
            # Delivery is already confirmed; cleanup failure must not turn it
            # into a failed upload or cause another audio to be sent.
            logger.warning("audio_progress_delete_failed error=%s", type(error).__name__)

    async def show_recognized_progress(bot, progress, match):
        try:
            async with asyncio.timeout(2):
                await bot.edit_message_text(chat_id=progress.chat.id, message_id=progress.message_id,
                    text=await get_text(pool, "music_preparing", title=escape(match.title[:240]),
                                        artist=escape(match.artist[:200])),
                    parse_mode="HTML", reply_markup=None, request_timeout=2)
        except Exception as error:
            logger.debug("music_progress_update_failed error=%s", type(error).__name__)

    async def find_music(bot: Bot, message: Message, source_url: str, index: int, user_id: int) -> None:
        progress = None
        audio_sent = False
        match = None
        try:
            async with asyncio.timeout(settings.music_timeout_seconds + settings.music_full_timeout_seconds + 30):
                progress = await bot.send_message(
                    chat_id=message.chat.id, text=await get_text(pool, "music_searching"),
                    request_timeout=10,
                )
                try:
                    match = await music_service.recognize(bot, source_url, index, message.video)
                    if match is None:
                        text = await get_text(pool, "music_not_found")
                    else:
                        update = asyncio.create_task(show_recognized_progress(bot, progress, match))
                        try:
                            await full_music_service.send(bot, match, message.chat.id, message.message_id,
                                source_url=source_url)
                        finally:
                            # An optional edit cannot delay audio or arrive
                            # after its final error/progress deletion.
                            update.cancel()
                            await asyncio.gather(update, return_exceptions=True)
                        audio_sent = True
                        await delete_audio_progress(bot, progress)
                        return
                except (MusicRecognitionError, FullMusicError) as error:
                    text = await get_error_text(pool, error)
                    if match is not None:
                        found = await get_text(pool, "music_found", title=escape(match.title[:240]),
                                               artist=escape(match.artist[:200]))
                        text = f"{found}\n\n{text}"
                await bot.edit_message_text(
                    chat_id=message.chat.id, message_id=progress.message_id, text=text,
                    parse_mode="HTML", reply_markup=None, request_timeout=10,
                )
        except asyncio.CancelledError:
            if progress is not None and not audio_sent:
                with suppress(TelegramAPIError, TimeoutError):
                    await bot.edit_message_text(chat_id=message.chat.id, message_id=progress.message_id,
                        text=await get_text(pool, "music_cancelled"), request_timeout=3)
            raise
        except Exception as error:
            logger.warning("music_search_failed error=%s", type(error).__name__)
            if progress is not None and not audio_sent:
                with suppress(TelegramAPIError, TimeoutError):
                    await bot.edit_message_text(chat_id=message.chat.id, message_id=progress.message_id,
                        text=await get_text(pool, "music_error"), request_timeout=5)
        finally:
            music_users.discard(user_id)

    async def current_music_limits() -> dict[str, int]:
        keys = ("music_requests_per_minute", "music_downloads_per_minute", "music_concurrency",
                "music_full_concurrency", "audio_concurrency", "music_queue_size")
        try:
            values = {key: await get_int(pool, key, settings) for key in keys}
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as error:
            logger.warning("music_limit_read_failed error=%s", type(error).__name__)
            values = {key: getattr(settings, key) for key in keys}
        for key, value in values.items():
            definition = RATE_LIMIT_DEFS_BY_KEY[key]
            if type(value) is not int or not definition.min_value <= value <= definition.max_value:
                values[key] = getattr(settings, key)
        music_slots.set_limit(values["music_concurrency"])
        post_slots.set_limit(values["audio_concurrency"])
        post_work_slots = getattr(post_audio_service, "_slots", None)
        if isinstance(post_work_slots, AudioSlots):
            post_work_slots.set_limit(values["audio_concurrency"])
        music_service.concurrency = values["music_concurrency"]
        full_music_service.concurrency = values["music_full_concurrency"]
        full_music_service.queue_size = values["music_queue_size"] + values["music_concurrency"]
        for slots, key in ((getattr(music_service, "_work_slots", None), "audio_concurrency"),
                           (getattr(full_music_service, "_preparation_slots", None), "music_full_concurrency")):
            if isinstance(slots, AudioSlots):
                slots.set_limit(values[key])
        return values

    async def cached_full(bot, match):
        lookup = getattr(full_music_service, "is_cached", None)
        return callable(lookup) and await lookup(bot, match) is True

    async def cached_post(bot, video):
        lookup = getattr(post_audio_service, "is_cached", None)
        return callable(lookup) and await lookup(bot, video) is True

    async def cached_music(bot, video):
        lookup = getattr(music_service, "cached_match", None)
        if not callable(lookup):
            return False
        match = await lookup(bot, video)
        return match is not None and await cached_full(bot, match)

    async def run_music_job(work, bot, message, user_id, cache_ready=None, *, post=False):
        """Bounded FIFO waiting; a user's second click cannot reserve twice."""
        queued = None
        acquired = False
        slots = post_slots if post else music_slots
        try:
            # Warm only verified metadata/file IDs. Services still enforce
            # their own bounded preparation slots if an ID expires/rejects.
            if cache_ready is not None and await cache_ready():
                logger.info("audio_queue_bypassed reason=verified_cache")
                await work()
                return
            if slots.locked():
                queued = await bot.send_message(chat_id=message.chat.id,
                    text="⏳ Audio so‘rovi navbatga olindi. Navbat kelganda avtomatik bajariladi.",
                    request_timeout=10)
            async with asyncio.timeout(settings.music_timeout_seconds + settings.music_full_timeout_seconds):
                with audio_stage("callback", "queue_wait"):
                    await slots.acquire()
            acquired = True
            if queued is not None:
                await delete_audio_progress(bot, queued)
                queued = None
            await work()
        except TimeoutError:
            if queued is not None:
                with suppress(TelegramAPIError, TimeoutError):
                    await bot.edit_message_text(chat_id=message.chat.id, message_id=queued.message_id,
                        text="Audio navbatida kutish vaqti tugadi. Qayta urinib ko‘ring.", request_timeout=5)
                queued = None
        except Exception as error:
            logger.warning("audio_queue_failed error=%s", type(error).__name__)
        finally:
            if acquired:
                slots.release()
            if post:
                post_audio_users.discard(user_id)
            else:
                music_users.discard(user_id)
                full_music_users.discard(user_id)
            if queued is not None:
                await delete_audio_progress(bot, queued)

    @router.callback_query(F.data.startswith(MUSIC_CALLBACK_PREFIX))
    async def music_handler(callback: CallbackQuery, bot: Bot) -> None:
        message = callback.message
        source = music_source(callback.data or "")
        if not settings.music_enabled or not settings.music_full_enabled or music_closing:
            await answer_callback(callback, "Qo‘shiq qidirish hozir o‘chiq.", show_alert=True)
            return
        if (source is None or not isinstance(message, Message) or message.video is None
            or message.chat.type != ChatType.PRIVATE or message.chat.id != callback.from_user.id
            or message.from_user is None or not message.from_user.is_bot or message.from_user.id != bot.id
            or message.reply_markup is None
            or not any(button.callback_data == callback.data
                for row in message.reply_markup.inline_keyboard for button in row)):
            await answer_callback(callback, "Bu tugmani bot yuborgan videoning shaxsiy chatida bosing.", show_alert=True)
            return
        user_id = callback.from_user.id
        limits = await current_music_limits()
        music_limit = limits["music_requests_per_minute"]
        # Refreshing settings may yield to another callback or shutdown.
        # All admission checks below must stay together without an await.
        if music_closing:
            await answer_callback(callback, "Qo‘shiq qidirish hozir o‘chiq.", show_alert=True)
            return
        if user_id in music_users:
            await answer_callback(callback, "Qidirish davom etyapti. Birozdan keyin qayta urinib ko‘ring.", show_alert=True)
            return
        if len(music_users) >= limits["music_concurrency"] + limits["music_queue_size"]:
            await answer_callback(callback, "Audio navbati to‘lgan. Birozdan keyin qayta urinib ko‘ring.", show_alert=True)
            return
        now = monotonic()
        attempts = music_limits.setdefault(user_id, deque())
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= music_limit:
            await answer_callback(callback, "Bir daqiqalik qidirish limiti tugadi. Biroz kuting.", show_alert=True)
            return
        attempts.append(now)
        music_limits.move_to_end(user_id)
        while len(music_limits) > 4096:
            music_limits.popitem(last=False)
        music_users.add(user_id)
        try:
            await answer_callback(callback)
        except BaseException:
            music_users.discard(user_id)
            raise
        if music_closing:
            music_users.discard(user_id)
            return
        task = asyncio.create_task(run_music_job(
            lambda: find_music(bot, message, source[0], source[1], user_id), bot, message, user_id,
            lambda: cached_music(bot, message.video)))
        music_tasks.add(task)
        task.add_done_callback(music_tasks.discard)

    async def send_full_music(bot: Bot, message: Message, match, user_id: int, post_source=None) -> None:
        progress = None
        audio_sent = False
        try:
            async with asyncio.timeout(settings.music_full_timeout_seconds + 20):
                progress = await bot.send_message(chat_id=message.chat.id,
                    text=await get_text(pool, "post_audio_preparing" if post_source else "full_music_searching"),
                    request_timeout=10)
                try:
                    if post_source:
                        await post_audio_service.send(bot, post_source[0], post_source[1], message.video, message.chat.id,
                            message.message_id, caption=message.html_text)
                    else:
                        await full_music_service.send(bot, match, message.chat.id, message.message_id)
                    audio_sent = True
                    await delete_audio_progress(bot, progress)
                    return
                except (FullMusicError, PostAudioError) as error:
                    text = await get_error_text(pool, error)
                await bot.edit_message_text(chat_id=message.chat.id, message_id=progress.message_id,
                    text=text, parse_mode="HTML", request_timeout=10)
        except asyncio.CancelledError:
            if progress is not None and not audio_sent:
                with suppress(TelegramAPIError, TimeoutError):
                    await bot.edit_message_text(chat_id=message.chat.id, message_id=progress.message_id,
                        text=await get_text(pool, "audio_cancelled"), request_timeout=3)
            raise
        except Exception as error:
            logger.warning("full_music_failed error=%s", type(error).__name__)
            if progress is not None and not audio_sent:
                with suppress(TelegramAPIError, TimeoutError):
                    await bot.edit_message_text(chat_id=message.chat.id, message_id=progress.message_id,
                        text=await get_text(pool, "post_audio_error" if post_source else "full_music_error"), request_timeout=5)
        finally:
            if post_source:
                post_audio_users.discard(user_id)
            else:
                music_users.discard(user_id)
                full_music_users.discard(user_id)

    @router.callback_query(F.data.startswith(FULL_MUSIC_CALLBACK_PREFIX))
    async def full_music_handler(callback: CallbackQuery, bot: Bot) -> None:
        message = callback.message
        key = (callback.data or "").removeprefix(FULL_MUSIC_CALLBACK_PREFIX)
        if not settings.music_enabled or not settings.music_full_enabled or music_closing:
            await answer_callback(callback, "To‘liq audio yuklash hozir o‘chiq.", show_alert=True)
            return
        if (len(key) != 24 or any(char not in "0123456789abcdef" for char in key)
            or not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE
            or message.chat.id != callback.from_user.id or message.from_user is None
            or not message.from_user.is_bot or message.from_user.id != bot.id
            or message.reply_markup is None or not any(button.callback_data == callback.data
                for row in message.reply_markup.inline_keyboard for button in row)):
            await answer_callback(callback, "Bu tugmani botning shaxsiy chatida bosing.", show_alert=True)
            return
        match = full_music_service.get_match(key)
        if match is None:
            await answer_callback(callback, "Tugma eskirgan. Videodagi Find music tugmasini qayta bosing.", show_alert=True)
            return
        user_id = callback.from_user.id
        limits = await current_music_limits()
        music_limit = limits["music_downloads_per_minute"]
        if music_closing:
            await answer_callback(callback, "To‘liq audio yuklash hozir o‘chiq.", show_alert=True)
            return
        if user_id in music_users:
            await answer_callback(callback, "Audio so‘rovingiz bajarilmoqda yoki navbatda turibdi.", show_alert=True)
            return
        if len(music_users) >= limits["music_concurrency"] + limits["music_queue_size"]:
            await answer_callback(callback, "Audio navbati to‘lgan. Birozdan keyin qayta urinib ko‘ring.", show_alert=True)
            return
        now = monotonic()
        attempts = audio_limits.setdefault(user_id, deque())
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= music_limit:
            await answer_callback(callback, "Bir daqiqalik audio yuklash limiti tugadi. Biroz kuting.", show_alert=True)
            return
        attempts.append(now)
        audio_limits.move_to_end(user_id)
        while len(audio_limits) > 4096:
            audio_limits.popitem(last=False)
        music_users.add(user_id)
        full_music_users.add(user_id)
        try:
            await answer_callback(callback)
        except BaseException:
            music_users.discard(user_id)
            full_music_users.discard(user_id)
            raise
        if music_closing:
            music_users.discard(user_id)
            full_music_users.discard(user_id)
            return
        task = asyncio.create_task(run_music_job(
            lambda: send_full_music(bot, message, match, user_id), bot, message, user_id,
            lambda: cached_full(bot, match)))
        music_tasks.add(task)
        task.add_done_callback(music_tasks.discard)

    @router.callback_query(F.data.startswith(POST_AUDIO_CALLBACK_PREFIX))
    async def post_audio_handler(callback: CallbackQuery, bot: Bot) -> None:
        message = callback.message
        source = post_audio_source(callback.data or "")
        if music_closing or (source is None or not isinstance(message, Message) or message.video is None
            or message.chat.type != ChatType.PRIVATE or message.chat.id != callback.from_user.id
            or message.from_user is None or not message.from_user.is_bot or message.from_user.id != bot.id
            or message.reply_markup is None or not any(button.callback_data == callback.data
                for row in message.reply_markup.inline_keyboard for button in row)):
            await answer_callback(callback, "Bu tugmani bot yuborgan videoning shaxsiy chatida bosing.", show_alert=True)
            return
        user_id = callback.from_user.id
        limits = await current_music_limits()
        music_limit = limits["music_downloads_per_minute"]
        if music_closing:
            await answer_callback(callback, "Audio yuklash hozir o‘chiq.", show_alert=True)
            return
        if user_id in post_audio_users:
            await answer_callback(callback, "Audio so‘rovingiz bajarilmoqda yoki navbatda turibdi.", show_alert=True)
            return
        if len(post_audio_users) >= limits["audio_concurrency"] + limits["music_queue_size"]:
            await answer_callback(callback, "Audio navbati to‘lgan. Birozdan keyin qayta urinib ko‘ring.", show_alert=True)
            return
        now = monotonic()
        attempts = audio_limits.setdefault(user_id, deque())
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= music_limit:
            await answer_callback(callback, "Bir daqiqalik audio yuklash limiti tugadi. Biroz kuting.", show_alert=True)
            return
        attempts.append(now)
        audio_limits.move_to_end(user_id)
        while len(audio_limits) > 4096:
            audio_limits.popitem(last=False)
        post_audio_users.add(user_id)
        try:
            await answer_callback(callback)
        except BaseException:
            post_audio_users.discard(user_id)
            raise
        if music_closing:
            post_audio_users.discard(user_id)
            return
        task = asyncio.create_task(run_music_job(
            lambda: send_full_music(bot, message, None, user_id, source), bot, message, user_id,
            lambda: cached_post(bot, message.video), post=True))
        music_tasks.add(task)
        task.add_done_callback(music_tasks.discard)

    @router.message.middleware()
    async def track_user(handler, message: Message, data):
        if message.from_user is not None and message.chat.type == ChatType.PRIVATE:
            tracking_started = perf_counter()
            await user_tracker.track(
                message.from_user.id, message.from_user.username, message.from_user.first_name
            )
            update = data.get("event_update")
            logger.info("user_tracking_completed update_id=%s elapsed_ms=%.0f",
                        getattr(update, "update_id", None), (perf_counter() - tracking_started) * 1000)
        return await handler(message, data)

    @router.callback_query(F.data == "force_sub_check")
    async def force_sub_recheck(callback: CallbackQuery) -> None:
        # If this handler runs at all, ForceSubscribeMiddleware already
        # confirmed membership for this callback (it would have blocked the
        # request otherwise), so we just confirm to the user.
        if isinstance(callback.message, Message):
            text = await get_text(pool, "force_sub_confirmed")
            await callback.message.answer(text)
        await answer_callback(callback)

    @router.message(CommandStart())
    async def start_handler(message: Message, bot: Bot, command: CommandObject) -> None:
        if command.args and command.args.startswith("inline_") and message.from_user is not None and message.chat.type == ChatType.PRIVATE:
            source_url = inline_service.pending_source(command.args, message.from_user.id)
            if source_url:
                await link_handler(message.model_copy(update={"text": source_url}), bot)
            else:
                identity = await bot.me()
                await message.answer(await get_text(pool, "inline_help", bot_username=identity.username))
            return
        text = await get_text(pool, "start")
        if message.from_user is not None and is_admin(settings, message.from_user.id):
            await message.answer(
                text,
                reply_markup=admin_reply_keyboard(),
            )
        else:
            await message.answer(text)

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        requests_per_minute, daily_download_limit = await asyncio.gather(
            get_int(pool, "requests_per_minute", settings),
            get_int(pool, "daily_download_limit", settings),
        )
        text = await get_text(
            pool,
            "help",
            include_public_story_help=settings.public_stories_enabled,
            requests_per_minute=requests_per_minute,
            daily_download_limit=daily_download_limit,
        )
        await message.answer(text)

    @router.message(Command("audio"), F.chat.type == ChatType.PRIVATE)
    async def audio_handler(message: Message, bot: Bot) -> None:
        await message.answer("Instagram havolasini yuboring, keyin video ostidagi 🎧 Video audiosi tugmasini bosing. Alohida audio rejimi kerak emas.")

    @router.callback_query(F.data == "audio:stop")
    async def audio_stop_handler(callback: CallbackQuery, bot: Bot) -> None:
        message = callback.message
        if (not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE
                or message.chat.id != callback.from_user.id):
            await answer_callback(callback)
            return
        try:
            session = await stop_audio_session(
                pool, message.chat.id, callback.from_user.id, message.message_id,
            )
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError):
            await answer_callback(callback, await get_text(pool, "server_busy"), show_alert=True)
            return
        # Acknowledge promptly; cleanup must still run after an expired callback.
        with suppress(TelegramAPIError):
            await answer_callback(callback)
        if session is not None:
            await delete_audio_messages(bot, message.chat.id, session)

    @router.message(F.text)
    async def link_handler(message: Message, bot: Bot) -> None:
        if message.from_user is None or message.text is None:
            return

        user_id = message.from_user.id
        source_urls = extract_urls(message.text)
        if not source_urls:
            await message.answer(await get_text(pool, "invalid_link"))
            return

        valid_urls: list[str] = []
        rejected: list[str] = []
        for raw_url in source_urls:
            try:
                # Public provider mode is open to everyone. Cookie sessions
                # remain limited to admins and are rechecked by the worker.
                validated = validate_instagram_url(
                    raw_url,
                    allow_stories=is_admin(settings, user_id) or settings.public_stories_enabled,
                )
                if is_story_url(validated) and not settings.public_stories_enabled:
                    if not settings.instagram_story_cookies_enabled:
                        raise AuthenticationRequired("Public story olish xizmati yoqilmagan.")
                    await asyncio.to_thread(require_story_session, settings.instagram_cookies_file)
                valid_urls.append(validated)
            except (InvalidInstagramUrl, AuthenticationRequired) as validation_error:
                # A message with several links where only some are valid
                # Instagram URLs still processes the valid ones; the
                # rejection message is shown once, keyed to whichever URL
                # failed first, so the user knows something was skipped
                # without a wall of repeated errors for a 10-link message.
                if len(source_urls) == 1:
                    await message.answer(
                        str(validation_error) or await get_text(pool, "invalid_instagram_url")
                    )
                    return
                rejected.append(str(validation_error))

        if rejected:
            await message.answer(f"⚠️ {len(rejected)} ta havola qabul qilinmadi: {rejected[0]}")

        if not valid_urls:
            if not rejected:
                await message.answer(await get_text(pool, "invalid_instagram_url"))
            return

        checks_started = perf_counter()
        try:
            rate_decision, queued_text = await asyncio.gather(
                limiter.allow_download(user_id, count=len(valid_urls)) if len(valid_urls) > 1
                else limiter.allow_download(user_id),
                get_text(pool, "queued"),
            )
            allowed_per_minute, allowed_per_day = rate_decision
            if not allowed_per_minute:
                await message.answer(await get_text(pool, "rate_limited"))
                return
            if not allowed_per_day:
                await message.answer(await get_text(pool, "daily_limit_reached"))
                return
            audio_only = False
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError):
            logger.exception("download_checks_failed")
            await message.answer(await get_text(pool, "server_busy"))
            return
        checks_ms = (perf_counter() - checks_started) * 1000

        await asyncio.gather(
            *(
                _process_single_link(
                    message, bot, pool, queue, limiter, settings, activity_tracker, downloader, source_url,
                    audio_only,
                    len(valid_urls) + len(rejected),
                    queued_text,
                    checks_ms,
                )
                for source_url in valid_urls
            )
        )

    async def _process_single_link(
        message: Message,
        bot: Bot,
        pool: asyncpg.Pool,
        queue: DownloadQueue,
        limiter: RateLimiter,
        settings: Settings,
        activity_tracker: WorkerActivityTracker | None,
        downloader: InstagramDownloader | None,
        source_url: str,
        audio_only: bool = False,
        source_link_count: int = 1,
        queued_text: str = "",
        checks_ms: float = 0,
    ) -> None:
        if message.from_user is None:
            return
        user_id = message.from_user.id

        status_started = perf_counter()
        status_message = await message.answer(queued_text)
        status_ms = (perf_counter() - status_started) * 1000
        job = DownloadJob.create(
            user_id=user_id,
            chat_id=message.chat.id,
            status_message_id=status_message.message_id,
            source_url=source_url,
            audio_only=audio_only,
            source_message_id=message.message_id,
            source_link_count=source_link_count,
        )

        try:
            admission_started = perf_counter()
            has_slot = await (scheduler.submit(job) if scheduler is not None else queue.enqueue_with_slot(job))
            logger.info("job_admission_completed job_id=%s accepted=%s checks_ms=%.0f status_ms=%.0f admission_ms=%.0f",
                        job.job_id, has_slot, checks_ms, status_ms,
                        (perf_counter() - admission_started) * 1000)
            if not has_slot:
                await status_message.edit_text(await get_text(pool, "too_many_active"))
                return

            # The durable queue row is also the slot and is committed before wakeup.
            if scheduler is None and activity_tracker is not None:
                activity_tracker.notify_queued()
        except QueueFull:
            await status_message.edit_text(await get_text(pool, "queue_full"))
        except (asyncpg.PostgresConnectionError, asyncpg.InterfaceError, OSError) as error:
            # OSError includes ConnectionError/TimeoutError. The database may
            # have committed before its response was lost, so keep its slot
            # and job intact and avoid prompting an immediate duplicate request.
            logger.warning("enqueue_outcome_uncertain job_id=%s error=%s", job.job_id, type(error).__name__)
            try:
                uncertain_text = await get_text(pool, "enqueue_uncertain")
            except Exception:
                # A cache refresh can fail during the same database outage.
                # Still explain uncertainty instead of escalating to a retry prompt.
                uncertain_text = TEXT_DEFS_BY_KEY["enqueue_uncertain"].default
            # A worker can finish and delete progress before this edit runs.
            # That must not turn a delivered video into a failed webhook update.
            with suppress(TelegramAPIError):
                await status_message.edit_text(uncertain_text)
        except asyncpg.PostgresError:
            # A definite database error rolls back both admission writes.
            logger.exception("enqueue_db_error job_id=%s", job.job_id)
            await status_message.edit_text(await get_text(pool, "server_busy_enqueue"))
        except Exception:
            logger.exception("enqueue_error job_id=%s", job.job_id)
            await status_message.edit_text(await get_text(pool, "unexpected_error"))

    dispatcher.include_router(router)
    return dispatcher


async def main() -> None:
    raise SystemExit("Polling is disabled. Run python -m app.webhook instead (see DEPLOY_ALWAYSDATA.md).")


if __name__ == "__main__":
    asyncio.run(main())
