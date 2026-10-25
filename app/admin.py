import asyncio
import logging
import re
from enum import Enum, auto
from html import escape

import asyncpg
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .channels import add_channel, list_channels, normalize_chat_ref, remove_channel_by_id
from .config import Settings
from .force_sub import invalidate_channel_cache
from .runtime_settings import (
    RATE_LIMIT_DEFS,
    RATE_LIMIT_DEFS_BY_KEY,
    get_bool,
    get_int,
    reset_int,
    set_bool,
    set_int,
)
from .texts import TEXT_DEFS, TEXT_DEFS_BY_KEY, get_text, reset_text, set_text
from .ui_constants import ADMIN_PANEL_BUTTON_TEXT
from .users import (
    count_users,
    create_broadcast,
    finish_broadcast,
    iter_broadcast_targets,
    mark_blocked,
)
from .watchlist import (
    add_watched_user,
    get_history,
    is_watched,
    list_watched_users,
    remove_watched_user,
    search_users,
)


logger = logging.getLogger(__name__)

# Telegram allows roughly 30 messages/second in aggregate across different
# chats. Sending a sub-batch of messages concurrently (via asyncio.gather)
# then pausing briefly keeps a broadcast well under that limit while being
# far faster than sending one message at a time — 200 recipients sent
# strictly sequentially could take minutes; concurrent sub-batches cut that
# to a few seconds.
BROADCAST_CONCURRENCY = 20
BROADCAST_BATCH_PAUSE_SECONDS = 1.0


async def _send_one_broadcast_message(
    bot: Bot, pool: asyncpg.Pool, user_id: int, text: str
) -> bool:
    """Returns True if the message was sent (after at most one retry on a
    flood-control wait), False if it failed."""
    try:
        await bot.send_message(user_id, text)
        return True
    except TelegramRetryAfter as error:
        await asyncio.sleep(error.retry_after)
        try:
            await bot.send_message(user_id, text)
            return True
        except Exception:
            return False
    except TelegramForbiddenError:
        await mark_blocked(pool, user_id, True)
        return False
    except Exception:
        logger.exception("broadcast_send_failed user_id=%s", user_id)
        return False


class PendingAction(Enum):
    """What the admin's next text message should be interpreted as. Kept as
    simple in-process state (not a DB-backed FSM) since only admins use it
    and losing it on a restart just means re-opening the panel — an
    acceptable tradeoff for how rarely admin actions happen."""

    BROADCAST = auto()
    ADD_CHANNEL = auto()
    EDIT_TEXT = auto()
    EDIT_LIMIT = auto()
    SEARCH_USER = auto()


# user_id -> (action, extra) where extra carries e.g. the text_key being edited
_pending: dict[int, tuple[PendingAction, str | None]] = {}


def is_admin(settings: Settings, user_id: int) -> bool:
    return user_id in settings.admin_id_set


def _main_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Statistika", callback_data="admin:stats")],
            [InlineKeyboardButton(text="📢 Xabar yuborish", callback_data="admin:broadcast")],
            [InlineKeyboardButton(text="📡 Majburiy obuna kanallari", callback_data="admin:channels")],
            [InlineKeyboardButton(text="✏️ Matnlarni tahrirlash", callback_data="admin:texts")],
            [InlineKeyboardButton(text="⚙️ Rate limit sozlamalari", callback_data="admin:limits")],
            [InlineKeyboardButton(text="🔍 Foydalanuvchilar", callback_data="admin:users")],
        ]
    )


def _back_markup(target: str = "admin:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Orqaga", callback_data=target)]]
    )


def _channels_markup(channels: list) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"🗑 {index}. {channel.title or channel.chat_ref}",
                callback_data=f"admin:rmchannelid:{channel.channel_id}",
            )
        ]
        for index, channel in enumerate(channels, start=1)
    ]
    rows.append([InlineKeyboardButton(text="➕ Kanal qo‘shish", callback_data="admin:addchannel")])
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _texts_list_markup() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=text_def.label, callback_data=f"admin:edittext:{text_def.key}")]
        for text_def in TEXT_DEFS
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _text_detail_markup(key: str, caption_link_enabled: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✏️ Tahrirlash", callback_data=f"admin:dotext:{key}")],
        [InlineKeyboardButton(text="↩️ Standartga qaytarish", callback_data=f"admin:resettext:{key}")],
    ]
    if key == "media_caption_link_text":
        toggle_label = "🔴 Havolani o‘chirish" if caption_link_enabled else "🟢 Havolani yoqish"
        rows.append([InlineKeyboardButton(text=toggle_label, callback_data="admin:togglecaptionlink")])
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:texts")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _limits_list_markup() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=limit_def.label, callback_data=f"admin:editlimit:{limit_def.key}")]
        for limit_def in RATE_LIMIT_DEFS
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _limit_detail_markup(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Tahrirlash", callback_data=f"admin:dolimit:{key}")],
            [InlineKeyboardButton(text="↩️ Standartga qaytarish", callback_data=f"admin:resetlimit:{key}")],
            [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:limits")],
        ]
    )


def _users_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔎 Qidirish", callback_data="admin:searchuser")],
            [InlineKeyboardButton(text="📋 Ro‘yxat", callback_data="admin:watchedusers")],
            [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:home")],
        ]
    )


def _search_results_markup(results: list, back_target: str = "admin:users") -> InlineKeyboardMarkup:
    rows = []
    for result in results:
        label = result.first_name or (f"@{result.username}" if result.username else str(result.user_id))
        marker = "⭐ " if result.is_watched else ""
        rows.append(
            [InlineKeyboardButton(text=f"{marker}{label}", callback_data=f"admin:viewuser:{result.user_id}")]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data=back_target)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _user_detail_markup(user_id: int, is_watched: bool) -> InlineKeyboardMarkup:
    toggle = (
        InlineKeyboardButton(text="🗑 Ro‘yxatdan olib tashlash", callback_data=f"admin:unwatchuser:{user_id}")
        if is_watched
        else InlineKeyboardButton(text="⭐ Ro‘yxatga qo‘shish", callback_data=f"admin:watchuser:{user_id}")
    )
    rows = [[toggle]]
    if is_watched:
        rows.append(
            [InlineKeyboardButton(text="🗂 Tarixni ko‘rish", callback_data=f"admin:userhistory:{user_id}")]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin:users")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def create_admin_router(settings: Settings, pool: asyncpg.Pool, *, on_limits_changed=None) -> Router:
    router = Router()

    # ---- Entry point -----------------------------------------------------

    def _is_admin_user(message: Message) -> bool:
        return (
            message.chat.type == "private"
            and message.from_user is not None
            and is_admin(settings, message.from_user.id)
        )

    # An old cached shortcut opens the clean panel and clears pending input;
    # it must not fall through into a pending broadcast or text edit.
    @router.message(Command("story"), _is_admin_user)
    @router.message(Command("admin"), _is_admin_user)
    @router.message(F.text == ADMIN_PANEL_BUTTON_TEXT, _is_admin_user)
    async def admin_panel(message: Message) -> None:
        if message.from_user is None:
            return
        _pending.pop(message.from_user.id, None)
        await message.answer("🛠 Admin panel", reply_markup=_main_menu_markup())

    # Keep the old text commands working too, as shortcuts.
    @router.message(Command("stats"))
    async def stats_command(message: Message) -> None:
        if not _is_admin_user(message):
            return
        _pending.pop(message.from_user.id, None)
        await message.answer(await _stats_text(pool))

    @router.message(Command("channels"))
    async def channels_command(message: Message) -> None:
        if not _is_admin_user(message):
            return
        _pending.pop(message.from_user.id, None)
        channels = await list_channels(pool)
        await message.answer(await _channels_text(channels), reply_markup=_channels_markup(channels))

    # ---- Callback router (all panel navigation edits the SAME message) ---

    @router.callback_query(F.data.startswith("admin:"))
    async def admin_callback(callback: CallbackQuery, bot: Bot) -> None:
        if (
            callback.from_user is None
            or not is_admin(settings, callback.from_user.id)
            or not isinstance(callback.message, Message)
            or callback.message.chat.type != "private"
            or callback.data is None
        ):
            await callback.answer()
            return

        action = callback.data.removeprefix("admin:")
        admin_id = callback.from_user.id

        operation, _, argument = action.partition(":")
        if operation in {"edittext", "dotext", "resettext"}:
            valid_argument = argument in TEXT_DEFS_BY_KEY
        elif operation in {"editlimit", "dolimit", "resetlimit"}:
            valid_argument = argument in RATE_LIMIT_DEFS_BY_KEY
        elif operation in {"rmchannel", "rmchannelid", "viewuser", "watchuser", "unwatchuser", "userhistory"}:
            valid_argument = (
                re.fullmatch(r"[0-9]{1,19}", argument) is not None
                and 0 < int(argument) < 2**63
            )
        else:
            valid_argument = action in {
                "home", "story", "stats", "channels", "addchannel", "broadcast", "texts",
                "togglecaptionlink", "limits", "users", "searchuser", "watchedusers",
            }
        if not valid_argument:
            await callback.answer("Bu tugma eskirgan. /admin orqali panelni qayta oching.")
            return

        # Navigating away, including a detail view's Back button, cancels
        # the old prompt. Input actions below explicitly start a new one.
        _pending.pop(admin_id, None)

        # Old inline buttons may remain in chat history after deployment.
        # Refresh that message with the current menu instead of old help.
        if action in {"home", "story"}:
            _pending.pop(admin_id, None)
            await callback.message.edit_text("🛠 Admin panel", reply_markup=_main_menu_markup())

        elif action == "stats":
            await callback.message.edit_text(await _stats_text(pool), reply_markup=_back_markup())

        elif action == "channels":
            channels = await list_channels(pool)
            await callback.message.edit_text(
                await _channels_text(channels), reply_markup=_channels_markup(channels)
            )

        elif action == "addchannel":
            _pending[admin_id] = (PendingAction.ADD_CHANNEL, None)
            await callback.message.edit_text(
                "Kanal username’ini (@kanal) yoki ID’sini (-100...) yuboring.\n"
                "Bekor qilish uchun /cancel.",
                reply_markup=_back_markup("admin:channels"),
            )

        elif action.startswith(("rmchannelid:", "rmchannel:")):
            # Legacy buttons store a list position, which may now name a
            # different channel. Refresh them without deleting anything.
            removed = None
            if operation == "rmchannelid":
                removed = await remove_channel_by_id(pool, int(argument))
            if removed is not None:
                invalidate_channel_cache()
            channels = await list_channels(pool)
            prefix = f"🗑 O‘chirildi: {escape(removed.title or removed.chat_ref)}\n\n" if removed else ""
            await callback.message.edit_text(
                prefix + await _channels_text(channels), reply_markup=_channels_markup(channels)
            )

        elif action == "broadcast":
            _pending[admin_id] = (PendingAction.BROADCAST, None)
            await callback.message.edit_text(
                "Barcha foydalanuvchilarga yuboriladigan xabar matnini yuboring.\n"
                "Bekor qilish uchun /cancel.",
                reply_markup=_back_markup(),
            )

        elif action == "texts":
            _pending.pop(admin_id, None)
            await callback.message.edit_text(
                "Tahrirlamoqchi bo‘lgan matnni tanlang:", reply_markup=_texts_list_markup()
            )

        elif action.startswith("edittext:"):
            key = action.split(":", 1)[1]
            caption_link_enabled = await get_bool(pool, "caption_link_enabled", True)
            await callback.message.edit_text(
                await _text_detail_text(pool, key, settings),
                reply_markup=_text_detail_markup(key, caption_link_enabled),
            )

        elif action.startswith("dotext:"):
            key = action.split(":", 1)[1]
            _pending[admin_id] = (PendingAction.EDIT_TEXT, key)
            text_def = TEXT_DEFS_BY_KEY[key]
            current = await get_text(pool, key, include_public_story_help=settings.public_stories_enabled)
            prompt = (f"«{text_def.label}» uchun yangi matn yuboring.\n{text_def.help}\n\n"
                f"Joriy matn:\n<pre>{escape(current)}</pre>\n\nBekor qilish uchun /cancel.")
            await callback.message.edit_text(
                prompt if len(prompt) <= 4096 else (
                    f"«{text_def.label}» uchun yangi matn yuboring.\n{text_def.help}\n\n"
                    "Joriy matn pastdagi xabarlarda. Bekor qilish uchun /cancel."),
                reply_markup=_back_markup(f"admin:edittext:{key}"),
            )
            if len(prompt) > 4096:
                for offset in range(0, len(current), 4000):
                    await callback.message.answer(current[offset:offset + 4000], parse_mode=None)

        elif action.startswith("resettext:"):
            key = action.split(":", 1)[1]
            await reset_text(pool, key)
            caption_link_enabled = await get_bool(pool, "caption_link_enabled", True)
            await callback.message.edit_text(
                await _text_detail_text(pool, key, settings),
                reply_markup=_text_detail_markup(key, caption_link_enabled),
            )

        elif action == "togglecaptionlink":
            current = await get_bool(pool, "caption_link_enabled", True)
            await set_bool(pool, "caption_link_enabled", not current, updated_by=admin_id)
            await callback.message.edit_text(
                await _text_detail_text(pool, "media_caption_link_text"),
                reply_markup=_text_detail_markup("media_caption_link_text", not current),
            )

        elif action == "limits":
            _pending.pop(admin_id, None)
            await callback.message.edit_text(
                "Tahrirlamoqchi bo‘lgan limitni tanlang:", reply_markup=_limits_list_markup()
            )

        elif action.startswith("editlimit:"):
            key = action.split(":", 1)[1]
            await callback.message.edit_text(
                await _limit_detail_text(pool, key, settings), reply_markup=_limit_detail_markup(key)
            )

        elif action.startswith("dolimit:"):
            key = action.split(":", 1)[1]
            _pending[admin_id] = (PendingAction.EDIT_LIMIT, key)
            limit_def = RATE_LIMIT_DEFS_BY_KEY[key]
            await callback.message.edit_text(
                f"«{limit_def.label}» uchun yangi qiymat yuboring ({limit_def.min_value}"
                f"–{limit_def.max_value} oralig‘ida butun son).\n"
                f"{limit_def.help}\n\n"
                "Bekor qilish uchun /cancel.",
                reply_markup=_back_markup(f"admin:editlimit:{key}"),
            )

        elif action.startswith("resetlimit:"):
            key = action.split(":", 1)[1]
            await reset_int(pool, key)
            if on_limits_changed is not None:
                await on_limits_changed()
            await callback.message.edit_text(
                await _limit_detail_text(pool, key, settings), reply_markup=_limit_detail_markup(key)
            )

        elif action == "users":
            _pending.pop(admin_id, None)
            await callback.message.edit_text(
                "Foydalanuvchilar bilan ishlash:", reply_markup=_users_menu_markup()
            )

        elif action == "searchuser":
            _pending[admin_id] = (PendingAction.SEARCH_USER, None)
            await callback.message.edit_text(
                "Qidiruv uchun ID, @username yoki ismni yuboring.\n"
                "Bekor qilish uchun /cancel.",
                reply_markup=_back_markup("admin:users"),
            )

        elif action == "watchedusers":
            watched = await list_watched_users(pool)
            if not watched:
                await callback.message.edit_text(
                    "Ro‘yxat bo‘sh. Qidiruv orqali foydalanuvchi qo‘shishingiz mumkin.",
                    reply_markup=_users_menu_markup(),
                )
            else:
                await callback.message.edit_text(
                    "Kuzatilayotgan foydalanuvchilar:",
                    reply_markup=_search_results_markup(watched, back_target="admin:users"),
                )

        elif action.startswith("viewuser:"):
            user_id = int(action.split(":", 1)[1])
            await callback.message.edit_text(
                await _user_detail_text(pool, user_id),
                reply_markup=_user_detail_markup(user_id, await is_watched(pool, user_id)),
            )

        elif action.startswith("watchuser:"):
            user_id = int(action.split(":", 1)[1])
            await add_watched_user(pool, user_id, added_by=admin_id)
            await callback.message.edit_text(
                await _user_detail_text(pool, user_id),
                reply_markup=_user_detail_markup(user_id, True),
            )

        elif action.startswith("unwatchuser:"):
            user_id = int(action.split(":", 1)[1])
            await remove_watched_user(pool, user_id)
            await callback.message.edit_text(
                await _user_detail_text(pool, user_id),
                reply_markup=_user_detail_markup(user_id, False),
            )

        elif action.startswith("userhistory:"):
            user_id = int(action.split(":", 1)[1])
            await callback.message.edit_text(
                await _user_history_text(pool, user_id),
                reply_markup=_back_markup(f"admin:viewuser:{user_id}"),
            )

        await callback.answer()

    # ---- /cancel -----------------------------------------------------------

    @router.message(Command("cancel"))
    async def cancel_command(message: Message) -> None:
        if not _is_admin_user(message):
            return
        if _pending.pop(message.from_user.id, None) is not None:
            await message.answer("Bekor qilindi.")

    # ---- Pending text capture (broadcast / add channel / edit text) -------

    def _has_pending(message: Message) -> bool:
        if not _is_admin_user(message):
            return False
        if message.text and message.text.startswith("/"):
            # /start and /help are handled in the next router. They must
            # never become broadcast content or overwrite an editable text.
            _pending.pop(message.from_user.id, None)
            return False
        return message.from_user.id in _pending

    @router.message(F.text, _has_pending)
    async def pending_text_capture(message: Message, bot: Bot) -> None:
        if message.from_user is None or message.text is None:
            return
        admin_id = message.from_user.id
        action, extra = _pending.pop(admin_id, (None, None))

        if action is PendingAction.BROADCAST:
            await run_broadcast(bot, pool, admin_id=admin_id, text=message.text)

        elif action is PendingAction.ADD_CHANNEL:
            await _handle_add_channel(message, bot, pool, admin_id)

        elif action is PendingAction.EDIT_TEXT and extra is not None:
            await set_text(pool, extra, message.text, updated_by=admin_id)
            await message.answer(f"✅ Yangilandi.\n\n{await _text_detail_text(pool, extra, settings)}")

        elif action is PendingAction.EDIT_LIMIT and extra is not None:
            limit_def = RATE_LIMIT_DEFS_BY_KEY[extra]
            raw = message.text.strip()
            if re.fullmatch(r"-?[0-9]{1,19}", raw) is None:
                _pending[admin_id] = (action, extra)
                await message.answer(f"Faqat butun son yuboring, masalan: {min(20, limit_def.max_value)}")
                return
            value = int(raw)
            if not (limit_def.min_value <= value <= limit_def.max_value):
                _pending[admin_id] = (action, extra)
                await message.answer(
                    f"Qiymat {limit_def.min_value}–{limit_def.max_value} oralig‘ida bo‘lishi kerak."
                )
                return
            await set_int(pool, extra, value, updated_by=admin_id)
            if on_limits_changed is not None:
                await on_limits_changed()
            await message.answer(f"✅ Yangilandi.\n\n{await _limit_detail_text(pool, extra, settings)}")

        elif action is PendingAction.SEARCH_USER:
            results = await search_users(pool, message.text)
            if not results:
                await message.answer(
                    "Hech kim topilmadi. Foydalanuvchi botga hech bo‘lmasa bir marta "
                    "yozgan bo‘lishi kerak.",
                    reply_markup=_back_markup("admin:users"),
                )
            else:
                await message.answer(
                    f"Topildi: {len(results)} ta natija.",
                    reply_markup=_search_results_markup(results),
                )

    return router


# ---- Helpers: rendered text blocks -----------------------------------------


async def _stats_text(pool: asyncpg.Pool) -> str:
    counts = await count_users(pool)
    return (
        "📊 Statistika:\n"
        f"Jami foydalanuvchi: {counts['total']}\n"
        f"Faol (bloklamagan): {counts['active']}\n"
        f"So‘nggi 24 soatda faol: {counts['today']}"
    )


async def _channels_text(channels: list) -> str:
    if not channels:
        return "Majburiy obuna kanallari yo‘q — hozircha bot cheklovsiz ishlaydi."
    lines = [
        f"{index}. {escape(channel.title or channel.chat_ref)} ({escape(channel.chat_ref)})"
        for index, channel in enumerate(channels, start=1)
    ]
    return "Majburiy obuna kanallari:\n\n" + "\n".join(lines)


async def _text_detail_text(pool: asyncpg.Pool, key: str, settings: Settings | None = None) -> str:
    from .texts import TEXT_DEFS_BY_KEY, get_customized_keys

    text_def = TEXT_DEFS_BY_KEY[key]
    current = await get_text(pool, key,
        include_public_story_help=bool(settings is not None and settings.public_stories_enabled))
    customized = key in await get_customized_keys(pool)
    status = "✏️ tahrirlangan" if customized else "standart"
    text = f"«{text_def.label}» ({status}):\n\n{escape(current)}"
    if key == "media_caption_link_text":
        link_enabled = await get_bool(pool, "caption_link_enabled", True)
        state = "🟢 Yoqilgan" if link_enabled else "🔴 O‘chirilgan"
        text += f"\n\nHolati: {state}"
    return text


async def _limit_detail_text(pool: asyncpg.Pool, key: str, settings: Settings) -> str:
    from .runtime_settings import get_customized_keys

    limit_def = RATE_LIMIT_DEFS_BY_KEY[key]
    current = await get_int(pool, key, settings)
    customized = key in await get_customized_keys(pool)
    status = "✏️ tahrirlangan" if customized else "standart (.env)"
    return f"«{limit_def.label}» ({status}): {current}\n\n{limit_def.help}"


async def _user_detail_text(pool: asyncpg.Pool, user_id: int) -> str:
    results = await search_users(pool, str(user_id), limit=1)
    if not results:
        return f"Foydalanuvchi topilmadi (ID: {user_id})."
    user = results[0]
    name_line = user.first_name or "(ism ko‘rsatilmagan)"
    username_line = f"@{user.username}" if user.username else "(username yo‘q)"
    watched_line = "⭐ Ro‘yxatda" if user.is_watched else "Ro‘yxatda emas"
    return (
        f"👤 {escape(name_line)}\n"
        f"{escape(username_line)}\n"
        f"ID: {user.user_id}\n\n"
        f"{watched_line}"
    )


async def _user_history_text(pool: asyncpg.Pool, user_id: int) -> str:
    entries = await get_history(pool, user_id)
    if not entries:
        return "Bu foydalanuvchi uchun hali yuklash tarixi yo‘q."
    lines = ["🗂 So‘nggi yuklashlar:\n"]
    status_icons = {"completed": "✅", "partial": "⚠️", "failed": "❌"}
    for entry in entries:
        icon = status_icons.get(entry.status, "•")
        date_part = entry.created_at.split("T")[0]
        lines.append(f"{icon} {escape(date_part)} — {escape(entry.source_url)}")
    return "\n".join(lines)


async def _handle_add_channel(message: Message, bot: Bot, pool: asyncpg.Pool, admin_id: int) -> None:
    if message.text is None:
        return
    chat_ref = normalize_chat_ref(message.text)
    if chat_ref is None:
        await message.answer(
            "Noto‘g‘ri format. @kanal_username yoki -100 bilan boshlanuvchi ID yuboring."
        )
        return

    # Confirm the bot can actually see this channel and is an admin in it
    # before saving — otherwise force-sub would silently no-op for this
    # channel later (see ForceSubscribeMiddleware's fail-open log).
    try:
        chat = await bot.get_chat(chat_ref)
        bot_member = await bot.get_chat_member(chat_id=chat_ref, user_id=bot.id)
    except (TelegramBadRequest, TelegramForbiddenError) as error:
        await message.answer(
            f"❌ Botga bu kanalni topib bo‘lmadi: {escape(error.message)}\n"
            "Botni kanalga admin qilib qo‘shganingizni tekshiring."
        )
        return

    if bot_member.status not in {"administrator", "creator"}:
        await message.answer(
            "❌ Bot bu kanalda admin emas. Avval botni kanalga admin qilib qo‘shing, "
            "so‘ng qaytadan urinib ko‘ring."
        )
        return

    invite_link = chat.invite_link
    username = getattr(chat, "username", None)
    if not invite_link and isinstance(username, str) and username:
        # Numeric references can still identify public channels, whose public
        # link requires no permission to create private invitation links.
        invite_link = f"https://t.me/{username}"
    if invite_link is None and not chat_ref.startswith("@"):
        try:
            created = await bot.create_chat_invite_link(chat_id=chat_ref)
            invite_link = created.invite_link
        except (TelegramBadRequest, TelegramForbiddenError) as error:
            logger.warning(
                "invite_link_creation_failed channel=%s error=%s", chat_ref, error.message
            )

    if not invite_link and not chat_ref.startswith("@"):
        await message.answer(
            "❌ Yopiq kanal uchun taklif havolasi yaratilmadi. Botga foydalanuvchilarni "
            "taklif qilish huquqini bering, so‘ng qaytadan urinib ko‘ring."
        )
        return

    added = await add_channel(
        pool,
        chat_ref=chat_ref,
        title=chat.title,
        invite_link=invite_link,
        added_by=admin_id,
    )
    if added is None:
        await message.answer("Bu kanal ro‘yxatda allaqachon bor.")
        return

    invalidate_channel_cache()
    channels = await list_channels(pool)
    await message.answer(
        f"✅ Qo‘shildi: {escape(chat.title or chat_ref)} ({escape(chat_ref)})\n\n" + await _channels_text(channels),
        reply_markup=_channels_markup(channels),
    )


async def run_broadcast(bot: Bot, pool: asyncpg.Pool, admin_id: int, text: str) -> None:
    counts = await count_users(pool)
    broadcast_id = await create_broadcast(pool, admin_id, text, total=counts["active"])
    await bot.send_message(admin_id, f"⏳ Yuborish boshlandi: {counts['active']} foydalanuvchiga...")

    sent = 0
    failed = 0
    async for batch in iter_broadcast_targets(pool):
        for i in range(0, len(batch), BROADCAST_CONCURRENCY):
            sub_batch = batch[i : i + BROADCAST_CONCURRENCY]
            results = await asyncio.gather(
                *(_send_one_broadcast_message(bot, pool, user_id, text) for user_id in sub_batch)
            )
            sent += sum(results)
            failed += len(results) - sum(results)
            await asyncio.sleep(BROADCAST_BATCH_PAUSE_SECONDS)

    await finish_broadcast(pool, broadcast_id, sent, failed)
    await bot.send_message(admin_id, f"✅ Yuborish tugadi.\nYuborildi: {sent}\nXato: {failed}")
