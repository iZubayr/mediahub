"""Compact, restart-safe music callbacks for individual Instagram videos."""

import re
from urllib.parse import urlparse

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .errors import InvalidInstagramUrl
from .validation import validate_instagram_url


MUSIC_CALLBACK_PREFIX = "music:find:"
FULL_MUSIC_CALLBACK_PREFIX = "music:audio:"
POST_AUDIO_CALLBACK_PREFIX = "audio:post:"
_SOURCE_PATH = re.compile(r"/(p|reel|reels|tv)/([A-Za-z0-9_-]+)/?")
_CALLBACK = re.compile(r"music:find:(p|reel|tv):([A-Za-z0-9_-]{1,40}):([0-9]{1,3})")


def music_markup(source_url: str, item_index: int = 0, *, music_enabled: bool = True) -> InlineKeyboardMarkup | None:
    """Keep only a validated post identifier, never CDN URLs or credentials."""
    try:
        validated = validate_instagram_url(source_url)
    except (InvalidInstagramUrl, ValueError):
        return None
    match = _SOURCE_PATH.fullmatch(urlparse(validated).path)
    if match is None or not 0 <= item_index <= 999:
        return None
    kind, code = match.groups()
    if len(code) > 40:
        return None
    kind = "reel" if kind == "reels" else kind
    data = f"{MUSIC_CALLBACK_PREFIX}{kind}:{code}:{item_index}"
    if len(data.encode()) > 64:
        return None
    buttons = [InlineKeyboardButton(text="🎵 Find music", callback_data=data)] if music_enabled else []
    buttons.append(InlineKeyboardButton(text="🎧 Video audiosi",
        callback_data=data.replace(MUSIC_CALLBACK_PREFIX, POST_AUDIO_CALLBACK_PREFIX, 1)))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def post_audio_source(data: str) -> tuple[str, int] | None:
    if not data.startswith(POST_AUDIO_CALLBACK_PREFIX):
        return None
    return music_source(data.replace(POST_AUDIO_CALLBACK_PREFIX, MUSIC_CALLBACK_PREFIX, 1))


def music_source(data: str) -> tuple[str, int] | None:
    match = _CALLBACK.fullmatch(data)
    if match is None or len(data.encode()) > 64:
        return None
    kind, code, index = match.groups()
    return f"https://www.instagram.com/{kind}/{code}/", int(index)
