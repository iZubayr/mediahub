"""Conservative Telegram ``file_id`` cache for complete single-item posts.

The worker integration intentionally caches only successful, non-partial
single-item deliveries (normally Reels). Carousel caching needs recovery for a
partially sent album and is therefore left out of this fast path.
"""

from dataclasses import dataclass
import hashlib
import re
from urllib.parse import urlparse

import asyncpg

from .validation import ALLOWED_HOSTS, is_story_url


_PUBLIC_MEDIA_PATH = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?")
_MEDIA_TYPES = {"video", "photo", "document", "audio"}
# Previous entries can reference videos sent before audio validation was added.
_CACHE_KEY_NAMESPACE = "instagram:v2"


@dataclass(frozen=True, slots=True)
class CachedTelegramMedia:
    file_id: str
    media_type: str


def source_cache_key(source_url: str, *, variant: str = "media") -> str | None:
    """Hash the public shortcode so raw user URLs are not persisted.

    Query strings are deliberately ignored and stories are never eligible.
    Instagram shortcodes are case-sensitive, so their original case is part of
    the digest. The versioned namespace prevents reuse of older deliveries that
    were cached without audio validation.
    """
    parsed = urlparse(source_url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or host not in ALLOWED_HOSTS:
        return None
    if is_story_url(source_url):
        return None
    match = _PUBLIC_MEDIA_PATH.fullmatch(parsed.path)
    if match is None:
        return None
    namespace = _CACHE_KEY_NAMESPACE if variant == "media" else f"{_CACHE_KEY_NAMESPACE}:{variant}"
    return hashlib.sha256(f"{namespace}:{match.group(1)}".encode()).hexdigest()


async def load_cached_media(
    pool: asyncpg.Pool,
    source_url: str,
    max_age_seconds: int,
    *, variant: str = "media",
) -> CachedTelegramMedia | None:
    key = source_cache_key(source_url, variant=variant)
    if key is None or max_age_seconds <= 0:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT file_id, media_type
            FROM mediahub_telegram_file_cache
            WHERE source_key = $1
              AND updated_at >= now() - $2 * interval '1 second'
            """,
            key,
            max_age_seconds,
        )
    if row is None:
        return None
    file_id, media_type = row["file_id"], row["media_type"]
    if not isinstance(file_id, str) or not file_id or media_type not in _MEDIA_TYPES:
        return None
    if (media_type == "audio") != variant.startswith("audio:"):
        return None
    return CachedTelegramMedia(file_id=file_id, media_type=media_type)


async def store_cached_media(
    pool: asyncpg.Pool,
    source_url: str,
    media: CachedTelegramMedia,
    retention_seconds: int,
    *, variant: str = "media",
) -> bool:
    """Upsert one verified file_id and prune old entries in one round trip."""
    key = source_cache_key(source_url, variant=variant)
    if (
        key is None
        or retention_seconds <= 0
        or media.media_type not in _MEDIA_TYPES
        or not isinstance(media.file_id, str)
        or not media.file_id
        or ((media.media_type == "audio") != variant.startswith("audio:"))
    ):
        return False
    async with pool.acquire() as conn:
        stored = await conn.fetchval(
            """
            WITH pruned AS (
                DELETE FROM mediahub_telegram_file_cache
                WHERE updated_at < now() - $4 * interval '1 second'
                  -- A data-modifying CTE must not also delete the row
                  -- that its sibling upsert is refreshing.
                  AND source_key <> $1
            ), upserted AS (
                INSERT INTO mediahub_telegram_file_cache
                    (source_key, file_id, media_type, updated_at)
                VALUES ($1, $2, $3, now())
                ON CONFLICT (source_key) DO UPDATE
                SET file_id = EXCLUDED.file_id,
                    media_type = EXCLUDED.media_type,
                    updated_at = now()
                RETURNING 1
            )
            SELECT count(*) FROM upserted
            """,
            key,
            media.file_id,
            media.media_type,
            retention_seconds,
        )
    return bool(stored)


async def invalidate_cached_media(pool: asyncpg.Pool, source_url: str, *, variant: str = "media") -> None:
    key = source_cache_key(source_url, variant=variant)
    if key is None:
        return
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM mediahub_telegram_file_cache WHERE source_key = $1",
            key,
        )


def cached_media_from_message(message: object, media_type: str) -> CachedTelegramMedia | None:
    """Extract the reusable file_id from aiogram's successful send result."""
    telegram_file = None
    if media_type == "video":
        telegram_file = getattr(message, "video", None)
    elif media_type == "audio":
        telegram_file = getattr(message, "audio", None)
    elif media_type == "document":
        telegram_file = getattr(message, "document", None)
    elif media_type == "photo":
        photos = getattr(message, "photo", None)
        if isinstance(photos, (list, tuple)) and photos:
            telegram_file = photos[-1]
    file_id = getattr(telegram_file, "file_id", None)
    if not isinstance(file_id, str) or not file_id:
        return None
    return CachedTelegramMedia(file_id=file_id, media_type=media_type)
