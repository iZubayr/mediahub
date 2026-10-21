"""Small Telegram JPEG from the bot's own avatar, shared between audio jobs."""

import asyncio
from dataclasses import dataclass, field
from io import BytesIO
import logging
from time import monotonic
from weakref import WeakKeyDictionary

from aiogram import Bot
from aiogram.types import BufferedInputFile


logger = logging.getLogger(__name__)
MAX_COVER_BYTES = 200_000


@dataclass
class _CoverState:
    data: bytes | None = None
    expires_at: float = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_states: WeakKeyDictionary[Bot, _CoverState] = WeakKeyDictionary()


async def bot_audio_cover(bot: Bot) -> bytes | None:
    state = _states.setdefault(bot, _CoverState())
    if monotonic() < state.expires_at:
        return state.data
    async with state.lock:
        if monotonic() < state.expires_at:
            return state.data
        try:
            async with asyncio.timeout(3):
                photos = await bot.get_user_profile_photos(user_id=bot.id, limit=1, request_timeout=2)
                sizes = photos.photos[0] if photos.photos else []
                eligible = [p for p in sizes if 0 < p.width <= 320 and 0 < p.height <= 320
                            and (p.file_size is None or p.file_size < MAX_COVER_BYTES)]
                if not eligible:
                    state.data = None
                else:
                    photo = max(eligible, key=lambda p: p.width * p.height)
                    destination = BytesIO()
                    await bot.download(photo, destination=destination, timeout=2)
                    data = destination.getvalue()
                    if not data.startswith(b"\xff\xd8") or len(data) >= MAX_COVER_BYTES:
                        raise ValueError("Invalid Telegram audio thumbnail")
                    state.data = data
            state.expires_at = monotonic() + 600
        except Exception as error:
            # Keep a known good cover during a Telegram outage; avoid repeated
            # optional requests while the real audio upload can still work.
            state.expires_at = monotonic() + 60
            logger.warning("audio_cover_unavailable error=%s", type(error).__name__)
        return state.data


def audio_thumbnail(data: bytes | None) -> BufferedInputFile | None:
    # Telegram requires a fresh multipart upload, not a reusable file_id.
    return BufferedInputFile(data, filename="bot-avatar.jpg") if data else None
