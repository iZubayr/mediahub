import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.config import Settings
from app.downloader import InstagramDownloader, MediaItem, ResolveResult


def _result(url: str = "https://cdn.test/media.mp4") -> ResolveResult:
    return ResolveResult(
        items=[MediaItem(url=url, filename="media.mp4", media_type="video")]
    )


@pytest.mark.asyncio
async def test_short_lived_resolve_cache_avoids_duplicate_extraction() -> None:
    downloader = InstagramDownloader(
        Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30)
    )
    downloader._resolve_uncached = AsyncMock(return_value=_result())
    url = "https://www.instagram.com/reel/AbC123/?utm_source=test"

    first = await downloader.resolve(url)
    second = await downloader.resolve("https://instagram.com/reels/AbC123/")

    downloader._resolve_uncached.assert_awaited_once()
    assert first.items[0].url == second.items[0].url
    assert first is not second and first.items[0] is not second.items[0]
    first.items[0].headers["X-Test"] = "caller mutation"
    assert "X-Test" not in second.items[0].headers


@pytest.mark.asyncio
async def test_expired_resolve_cache_is_refreshed() -> None:
    downloader = InstagramDownloader(
        Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30)
    )
    downloader._resolve_uncached = AsyncMock(
        side_effect=[_result("https://cdn.test/old.mp4"), _result("https://cdn.test/new.mp4")]
    )
    url = "https://www.instagram.com/reel/Expires/"

    # Each miss reads monotonic once before resolving and once when storing.
    with patch("app.downloader.monotonic", side_effect=[0.0, 0.0, 31.0, 31.0]):
        assert (await downloader.resolve(url)).items[0].url.endswith("old.mp4")
        assert (await downloader.resolve(url)).items[0].url.endswith("new.mp4")
    assert downloader._resolve_uncached.await_count == 2


@pytest.mark.asyncio
async def test_concurrent_identical_resolves_share_one_inflight_request() -> None:
    downloader = InstagramDownloader(
        Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30)
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_resolve(_source_url: str) -> ResolveResult:
        started.set()
        await release.wait()
        return _result()

    downloader._resolve_uncached = AsyncMock(side_effect=slow_resolve)
    url = "https://www.instagram.com/p/CaseSensitive/"
    first = asyncio.create_task(downloader.resolve(url))
    await started.wait()
    second = asyncio.create_task(downloader.resolve(url))
    await asyncio.sleep(0)
    release.set()

    results = await asyncio.gather(first, second)
    downloader._resolve_uncached.assert_awaited_once()
    assert results[0] is not results[1]


@pytest.mark.asyncio
async def test_story_cache_can_be_disabled_independently_of_post_cache() -> None:
    story_downloader = InstagramDownloader(
        Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30, STORY_CACHE_TTL_SECONDS=0,
            INSTAGRAM_STORY_COOKIES_ENABLED=True, INSTAGRAM_COOKIES_FILE="test-owner-session")
    )
    story_downloader._resolve_uncached = AsyncMock(return_value=_result())
    story_url = "https://www.instagram.com/stories/person/123/"
    await story_downloader.resolve(story_url)
    await story_downloader.resolve(story_url)
    assert story_downloader._resolve_uncached.await_count == 2

    disabled = InstagramDownloader(Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=0))
    disabled._resolve_uncached = AsyncMock(return_value=_result())
    post_url = "https://www.instagram.com/reel/AbC123/"
    await disabled.resolve(post_url)
    await disabled.resolve(post_url)
    assert disabled._resolve_uncached.await_count == 2


@pytest.mark.asyncio
async def test_failed_resolve_is_not_cached() -> None:
    downloader = InstagramDownloader(
        Settings(INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30)
    )
    downloader._resolve_uncached = AsyncMock(
        side_effect=[RuntimeError("temporary"), _result()]
    )
    url = "https://www.instagram.com/reel/RetryMe/"

    with pytest.raises(RuntimeError, match="temporary"):
        await downloader.resolve(url)
    assert (await downloader.resolve(url)).items
    assert downloader._resolve_uncached.await_count == 2
