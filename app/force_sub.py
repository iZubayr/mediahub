import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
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
from .texts import get_text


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

@dataclass(slots=True)
class _CacheState:
    channels: list[ForceSubChannel] = field(default_factory=list)
    expires_at: float = 0.0
    generation: int = 0
    refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    membership: OrderedDict[tuple[int, int, str], _MembershipCacheEntry] = field(default_factory=OrderedDict)


_cache_states: OrderedDict[asyncpg.Pool, _CacheState] = OrderedDict()
_MAX_CACHED_POOLS = 8


def _state_for(pool: asyncpg.Pool) -> _CacheState:
    state = _cache_states.get(pool)
    if state is None:
        state = _CacheState()
        _cache_states[pool] = state
        if len(_cache_states) > _MAX_CACHED_POOLS:
            _cache_states.popitem(last=False)
    else:
        _cache_states.move_to_end(pool)
    return state


def invalidate_channel_cache() -> None:
    """Forces the next _get_channels() call to hit the DB. Call this after
    any add_channel/remove_channel so an admin's edit is visible on their
    very next message, instead of waiting out CHANNEL_CACHE_TTL_SECONDS."""
    # A removed/replaced channel must not leave a membership shortcut behind.
    # Admin edits are rare, so clearing this bounded cache is cheaper and less
    # error-prone than trying to invalidate individual channel keys.
    for state in _cache_states.values():
        state.generation += 1
        state.expires_at = 0.0
        state.membership.clear()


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
        while True:
            state = _state_for(self.pool)
            if time.monotonic() < state.expires_at:
                return state.channels
            async with state.refresh_lock:
                if _cache_states.get(self.pool) is not state:
                    continue
                if time.monotonic() < state.expires_at:
                    return state.channels
                generation = state.generation
                channels = await list_channels(self.pool)
                if generation != state.generation or _cache_states.get(self.pool) is not state:
                    continue
                state.channels = channels
                state.expires_at = time.monotonic() + CHANNEL_CACHE_TTL_SECONDS
                return state.channels

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        if user.id in self.settings.admin_id_set:
            return await handler(event, data)
        if isinstance(event, CallbackQuery) and event.data == "audio:stop":
            # Turning off a mode and deleting its controls must also work
            # after the user leaves a required channel. The handler checks
            # ownership and the exact current session before mutation.
            return await handler(event, data)

        channels = await self._get_channels()
        if not channels:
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
        state = _state_for(self.pool)
        membership_cache = state.membership
        generation = state.generation
        cache_key = (bot.id, user_id, channel.chat_ref)
        now = time.monotonic()
        cached = membership_cache.get(cache_key)
        if cached is not None:
            if cached.expires_at <= now:
                membership_cache.pop(cache_key, None)
            elif not (refresh_missing and cached.is_missing):
                membership_cache.move_to_end(cache_key)
                return cached.is_missing

        try:
            member = await bot.get_chat_member(chat_id=channel.chat_ref, user_id=user_id)
        except (TelegramBadRequest, TelegramForbiddenError) as error:
            # Most common cause: the bot itself isn't an admin in this
            # channel, so Telegram refuses the lookup for anyone. Log it
            # loudly but don't lock every user out for a config mistake.
            logger.error(
                "force_sub_check_failed channel=%s error=%s",
                channel.chat_ref,
                error.message,
            )
            return False
        is_missing = member.status in NOT_SUBSCRIBED_STATUSES or (
            member.status == ChatMemberStatus.RESTRICTED and not member.is_member
        )
        ttl = (
            MISSING_MEMBERSHIP_CACHE_TTL_SECONDS
            if is_missing
            else MEMBERSHIP_CACHE_TTL_SECONDS
        )
        if generation != state.generation or _cache_states.get(self.pool) is not state:
            return is_missing
        membership_cache[cache_key] = _MembershipCacheEntry(
            is_missing=is_missing,
            # Start the TTL after Telegram answered. A slow membership lookup
            # must not create an entry that is already expired on arrival.
            expires_at=time.monotonic() + ttl,
        )
        membership_cache.move_to_end(cache_key)
        while len(membership_cache) > MEMBERSHIP_CACHE_MAX_ENTRIES:
            membership_cache.popitem(last=False)
        return is_missing

    async def _prompt_join(self, event: TelegramObject, missing: list[ForceSubChannel]) -> None:
        from aiogram.types import InlineQuery, InlineQueryResultsButton
        if isinstance(event, InlineQuery):
            await event.answer([], cache_time=0, is_personal=True,
                button=InlineQueryResultsButton(text="Obunani tekshirish uchun botni oching", start_parameter="inline_join"))
            return
        buttons: list[list[InlineKeyboardButton]] = []
        for index, channel in enumerate(missing, start=1):
            link = channel.invite_link or self._public_link(channel.chat_ref)
            if link:
                label = channel.title or f"Kanal {index}"
                buttons.append([InlineKeyboardButton(text=f"➡️ {label}", url=link)])
        buttons.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="force_sub_check")])

        text = await get_text(self.pool, "force_sub_prompt")
        markup = InlineKeyboardMarkup(inline_keyboard=buttons)

        try:
            if isinstance(event, CallbackQuery):
                if isinstance(event.message, Message):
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
