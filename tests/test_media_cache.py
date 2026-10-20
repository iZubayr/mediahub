import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.media_cache import (
    CachedTelegramMedia,
    cached_media_from_message,
    invalidate_cached_media,
    load_cached_media,
    source_cache_key,
    store_cached_media,
)


def _pool(*, row=None, stored=1):
    conn = MagicMock(
        fetchrow=AsyncMock(return_value=row),
        fetchval=AsyncMock(return_value=stored),
        execute=AsyncMock(),
    )
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool, conn


def test_source_cache_key_normalizes_hosts_paths_and_ignores_tracking() -> None:
    first = source_cache_key("https://www.instagram.com/reel/AbC123/?utm_source=x")
    second = source_cache_key("http://instagram.com/reels/AbC123/")
    assert first == second
    assert first != source_cache_key("https://instagram.com/reel/abc123/")
    assert source_cache_key("https://instagram.com/stories/person/123/") is None
    assert source_cache_key("https://example.com/reel/AbC123/") is None


@pytest.mark.asyncio
async def test_load_cache_obeys_ttl_and_validates_row() -> None:
    pool, conn = _pool(row={"file_id": "telegram-id", "media_type": "video"})
    cached = await load_cached_media(
        pool, "https://instagram.com/reel/AbC123/", 60
    )
    assert cached == CachedTelegramMedia("telegram-id", "video")
    assert conn.fetchrow.call_args.args[-1] == 60

    disabled_pool, disabled_conn = _pool(row={"file_id": "ignored", "media_type": "video"})
    assert await load_cached_media(
        disabled_pool, "https://instagram.com/reel/AbC123/", 0
    ) is None
    disabled_conn.fetchrow.assert_not_awaited()


@pytest.mark.asyncio
async def test_load_cache_ignores_deliveries_from_before_audio_validation() -> None:
    source_url = "https://instagram.com/reel/AbC123/"
    legacy_key = hashlib.sha256(b"instagram:AbC123").hexdigest()
    rows = {legacy_key: {"file_id": "old-silent-video", "media_type": "video"}}
    pool, conn = _pool()
    conn.fetchrow.side_effect = lambda _query, key, _max_age: rows.get(key)

    assert await load_cached_media(pool, source_url, 60) is None
    current_key = source_cache_key(source_url)
    assert current_key is not None and current_key != legacy_key
    assert conn.fetchrow.call_args.args[1] == current_key

    rows[current_key] = {"file_id": "audio-validated-video", "media_type": "video"}
    assert await load_cached_media(pool, source_url, 60) == CachedTelegramMedia(
        "audio-validated-video", "video"
    )


@pytest.mark.asyncio
async def test_store_and_invalidate_use_hashed_key_not_raw_url() -> None:
    source_url = "https://instagram.com/reel/AbC123/?secret=tracking"
    pool, conn = _pool()
    assert await store_cached_media(
        pool,
        source_url,
        CachedTelegramMedia("telegram-id", "video"),
        86400,
    )
    arguments = conn.fetchval.call_args.args
    assert source_url not in arguments
    assert arguments[1] == source_cache_key(source_url)

    await invalidate_cached_media(pool, source_url)
    assert conn.execute.call_args.args[1] == source_cache_key(source_url)


@pytest.mark.parametrize(
    ("media_type", "message"),
    [
        ("video", MagicMock(video=MagicMock(file_id="v"))),
        ("photo", MagicMock(photo=[MagicMock(file_id="small"), MagicMock(file_id="large")])),
        ("document", MagicMock(document=MagicMock(file_id="d"))),
    ],
)
def test_file_id_is_extracted_from_successful_send_result(media_type, message) -> None:
    cached = cached_media_from_message(message, media_type)
    assert cached is not None
    assert cached.file_id == {"video": "v", "photo": "large", "document": "d"}[media_type]


def test_file_id_extraction_ignores_mock_or_missing_values() -> None:
    assert cached_media_from_message(MagicMock(video=MagicMock(file_id=MagicMock())), "video") is None
    assert cached_media_from_message(object(), "photo") is None
