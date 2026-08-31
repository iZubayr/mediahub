import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import asyncpg
from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
    User,
)

from .channels import ForceSubChannel, list_channels
from .config import Settings


logger = logging.getLogger(__name__)

NOT_SUBSCRIBED_STATUSES = {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}

# Channel list rarely changes (admin adds/removes it manually), so caching it
# for a while avoids a DB round-trip on every single message. This is safe
# to set fairly high because admin.py calls invalidate_channel_cache() right
# after any add/remove, so admin edits take effect immediately regardless of
# this TTL — it only governs the worst case if invalidation is somehow
# missed (e.g. a different process instance).
CHANNEL_CACHE_TTL_SECONDS = 60

# Telegram membership checks are remote API calls and used to run for every
# private message, even when the same subscribed user sent several links in a
# row.  Positive results are safe to reuse briefly; missing results use a much
# shorter TTL so joining a channel is reflected quickly.  The explicit
# "Tekshirish" callback bypasses a cached missing result altogether.
MEMBERSHIP_CACHE_TTL_SECONDS = 60
MISSING_MEMBERSHIP_CACHE_TTL_SECONDS = 5
MEMBERSHIP_CACHE_MAX_ENTRIES = 8192


@dataclass(frozen=True, slots=True)
class _MembershipCacheEntry:
    is_missing: bool
    expires_at: float

_cached_channels: list[ForceSubChannel] = []
_cache_expires_at: float = 0.0
_membership_cache: OrderedDict[tuple[int, str], _MembershipCacheEntry] = OrderedDict()


def invalidate_channel_cache() -> None:
    """Forces the next _get_channels() call to hit the DB. Call this after
    any add_channel/remove_channel so an admin's edit is visible on their
    very next message, instead of waiting out CHANNEL_CACHE_TTL_SECONDS."""
    global _cache_expires_at
    _cache_expires_at = 0.0
    # A removed/replaced channel must not leave a membership shortcut behind.
    # Admin edits are rare, so clearing this bounded cache is cheaper and less
    # error-prone than trying to invalidate individual channel keys.
    _membership_cache.clear()


class ForceSubscribeMiddleware(BaseMiddleware):
    """Blocks bot usage until the user has joined every channel the admin
    has registered via /addchannel. Requires the bot to be an admin in each
    channel — without that, get_chat_member fails for every user (not just
    the ones who haven't joined), which this middleware treats as "let the
    request through for that channel" rather than locking everyone out
    because of a misconfiguration.
    """

    def __init__(self, settings: Settings, pool: asyncpg.Pool) -> None:
        self.settings = settings
        self.pool = pool
        super().__init__()

    async def _get_channels(self) -> list[ForceSubChannel]:
        global _cached_channels, _cache_expires_at
        now = time.monotonic()
        if now >= _cache_expires_at:
            _cached_channels = await list_channels(self.pool)
            _cache_expires_at = now + CHANNEL_CACHE_TTL_SECONDS
        return _cached_channels

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        channels = await self._get_channels()
        if not channels:
            return await handler(event, data)

        user: User | None = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        if user.id in self.settings.admin_id_set:
            return await handler(event, data)

        bot: Bot = data["bot"]
        refresh_missing = isinstance(event, CallbackQuery) and event.data == "force_sub_check"
        missing = await self._missing_channels(
            bot, user.id, channels, refresh_missing=refresh_missing
        )
        if not missing:
            return await handler(event, data)

        await self._prompt_join(event, missing)
        return None

    async def _missing_channels(
        self,
        bot: Bot,
        user_id: int,
        channels: list[ForceSubChannel],
        *,
        refresh_missing: bool = False,
    ) -> list[ForceSubChannel]:
        results = await asyncio.gather(
            *(
                self._check_one_channel(
                    bot, user_id, channel, refresh_missing=refresh_missing
                )
                for channel in channels
            )
        )
        return [channel for channel, is_missing in zip(channels, results) if is_missing]

    async def _check_one_channel(
        self,
        bot: Bot,
        user_id: int,
        channel: ForceSubChannel,
        *,
        refresh_missing: bool = False,
    ) -> bool:
        cache_key = (user_id, channel.chat_ref)
        now = time.monotonic()
        cached = _membership_cache.get(cache_key)
        if cached is not None:
            if cached.expires_at <= now:
                _membership_cache.pop(cache_key, None)
            elif not (refresh_missing and cached.is_missing):
                _membership_cache.move_to_end(cache_key)
                return cached.is_missing

        try:
            member = await bot.get_chat_member(chat_id=channel.chat_ref, user_id=user_id)
        except TelegramBadRequest as error:
            # Most common cause: the bot itself isn't an admin in this
            # channel, so Telegram refuses the lookup for anyone. Log it
            # loudly but don't lock every user out for a config mistake.
            logger.error(
                "force_sub_check_failed channel=%s error=%s",
                channel.chat_ref,
                error.message,
            )
            return False
        is_missing = member.status in NOT_SUBSCRIBED_STATUSES
        ttl = (
            MISSING_MEMBERSHIP_CACHE_TTL_SECONDS
            if is_missing
            else MEMBERSHIP_CACHE_TTL_SECONDS
        )
        _membership_cache[cache_key] = _MembershipCacheEntry(
            is_missing=is_missing,
            # Start the TTL after Telegram answered. A slow membership lookup
            # must not create an entry that is already expired on arrival.
            expires_at=time.monotonic() + ttl,
        )
        _membership_cache.move_to_end(cache_key)
        while len(_membership_cache) > MEMBERSHIP_CACHE_MAX_ENTRIES:
            _membership_cache.popitem(last=False)
        return is_missing

    async def _prompt_join(self, event: TelegramObject, missing: list[ForceSubChannel]) -> None:
        buttons: list[list[InlineKeyboardButton]] = []
        for index, channel in enumerate(missing, start=1):
            link = channel.invite_link or self._public_link(channel.chat_ref)
            if link:
                label = channel.title or f"Kanal {index}"
                buttons.append([InlineKeyboardButton(text=f"➡️ {label}", url=link)])
        buttons.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="force_sub_check")])

        text = (
            "Botdan foydalanish uchun quyidagi kanal(lar)ga obuna bo‘ling, "
            "so‘ng «Tekshirish» tugmasini bosing."
        )
        markup = InlineKeyboardMarkup(inline_keyboard=buttons)

        try:
            if isinstance(event, CallbackQuery) and event.message is not None:
                await event.message.answer(text, reply_markup=markup)
                await event.answer()
            elif isinstance(event, Message):
                await event.answer(text, reply_markup=markup)
        except TelegramForbiddenError:
            # User has blocked the bot; nothing to do.
            pass

    @staticmethod
    def _public_link(chat_ref: str) -> str | None:
        if chat_ref.startswith("@"):
            return f"https://t.me/{chat_ref.lstrip('@')}"
        return None
