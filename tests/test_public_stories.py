import asyncio
import json
from time import time
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.downloader import InstagramDownloader, ResolveResult, MediaItem
from app.errors import MediaNotFound, PrivateMedia, UnsupportedMedia
from app.media_transport import MediaTransport
from app.public_stories import PublicStories, story_entries


def profile(username="person"):
    return {"user_info": {"username": username, "is_private": False}, "stories": [
        {"id": "111_55", "media_type": "image", "source": "https://cdn.storysaver.org/photo", "taken_at_raw": str(int(time()))},
        {"id": "222_55", "media_type": "video", "source": "https://cdn.storysaver.org/video", "taken_at_raw": str(int(time())),
         "thumbnail": "https://cdn.storysaver.org/video-cover.jpg"},
    ]}


@pytest_asyncio.fixture
async def provider():
    transport = MediaTransport(Settings())
    await transport.client.aclose()
    requests = []

    async def handle(request):
        requests.append(request)
        body = json.loads(request.content)
        return httpx.Response(200, json=profile(body["username"]))

    transport.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    resolver = PublicStories(transport)
    try:
        yield resolver, requests
    finally:
        await resolver.close()
        await transport.close()


@pytest.mark.asyncio
async def test_exact_photo_and_video_selection_without_login_or_other_stories(provider):
    resolver, requests = provider
    photo = await resolver.resolve("https://instagram.com/stories/person/111/")
    video = await resolver.resolve("https://instagram.com/stories/person/222/")
    assert photo["ext"] == "jpg" and video["ext"] == "mp4"
    assert video['thumbnail'] == 'https://cdn.storysaver.org/video-cover.jpg'
    assert (await resolver.resolve('https://instagram.com/stories/person/222/'))['thumbnail'] == video['thumbnail']
    assert photo["id"] == "111" and video["id"] == "222"
    assert len(requests) == 1
    assert "authorization" not in requests[0].headers and "cookie" not in requests[0].headers
    body = json.loads(requests[0].content)
    assert body["user_stories"] and not body["user_posts"] and not body["user_highlights"]
    with pytest.raises(MediaNotFound):
        await resolver.resolve("https://instagram.com/stories/person/333/")
    all_stories = await resolver.resolve("https://instagram.com/stories/person/")
    assert [entry["id"] for entry in all_stories["entries"]] == ["111", "222"]


@pytest.mark.asyncio
async def test_concurrent_links_share_one_profile_lookup_and_cancel_isolated(provider):
    resolver, requests = provider
    original = resolver._profile
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(username):
        entered.set()
        await release.wait()
        return await original(username)

    resolver._profile = delayed
    tasks = [asyncio.create_task(resolver.resolve("https://instagram.com/stories/person/111/")) for _ in range(10)]
    await entered.wait()
    tasks[0].cancel()
    release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert all(result["id"] == "111" for result in results[1:])
    assert len(requests) == 1


@pytest.mark.parametrize("change,error", [
    (lambda data: data["user_info"].update(is_private=True), PrivateMedia),
    (lambda data: data["user_info"].update(username="other"), UnsupportedMedia),
    (lambda data: data["stories"][0].update(source="http://127.0.0.1/private"), UnsupportedMedia),
    (lambda data: data["stories"][0].update(source="https://cdn.storysaver.org.evil.test/file"), UnsupportedMedia),
    (lambda data: data["stories"][0].update(source="https://secret@cdn.storysaver.org/file"), UnsupportedMedia),
    (lambda data: data["stories"][0].update(media_type="unknown"), UnsupportedMedia),
    (lambda data: data["stories"][0].update(taken_at_raw="bad"), UnsupportedMedia),
])
def test_untrusted_or_private_metadata_cannot_be_delivered(change, error):
    data = profile()
    change(data)
    with pytest.raises(error):
        story_entries(data, "person", None)


def test_expired_requested_story_never_selects_another_live_story():
    data = profile()
    data["stories"][0]["taken_at_raw"] = str(int(time()) - 86401)
    with pytest.raises(MediaNotFound):
        story_entries(data, "person", "111")
    assert [entry["id"] for entry in story_entries(data, "person", None)["entries"]] == ["222"]


def test_duplicate_metadata_does_not_deliver_the_same_story_twice():
    data = profile()
    data["stories"].append(data["stories"][0].copy())
    assert len(story_entries(data, "person", None)["entries"]) == 2


@pytest.mark.asyncio
async def test_provider_queue_response_is_reported_without_sleeping_or_polling(provider):
    resolver, _ = provider
    requests = []

    async def queued(request):
        requests.append(request)
        return httpx.Response(200, json={"queue": int(time()) + 900})

    resolver.transport.client._transport = httpx.MockTransport(queued)
    with pytest.raises(UnsupportedMedia, match="band"):
        await asyncio.wait_for(resolver.resolve("https://instagram.com/stories/person/"), timeout=1)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_provider_limit_fails_fast_without_rotating_identity_or_retrying(provider):
    resolver, _ = provider
    client = resolver.transport.client
    calls = []

    async def limited(request):
        calls.append(request)
        return httpx.Response(429, text="SECRET-UPSTREAM-DETAIL")

    client._transport = httpx.MockTransport(limited)
    for username in ["person", "other"]:
        with pytest.raises(UnsupportedMedia) as error:
            await resolver.resolve(f"https://instagram.com/stories/{username}/")
        assert "SECRET" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_metadata_and_cache_have_total_memory_bounds(provider, monkeypatch):
    from app import public_stories as module
    resolver, _ = provider
    monkeypatch.setattr(module, "MAX_CACHE_BYTES", 500)
    for username in ["person", "other", "third"]:
        await resolver.resolve(f"https://instagram.com/stories/{username}/")
    assert resolver.cache_bytes <= 500 and len(resolver.cache) <= 1
    monkeypatch.setattr(module, "MAX_METADATA_BYTES", 10)
    with pytest.raises(UnsupportedMedia, match="katta"):
        await resolver.resolve("https://instagram.com/stories/fourth/")


@pytest.mark.asyncio
@pytest.mark.parametrize("story_cookies_enabled", [False, True])
async def test_public_resolution_cannot_borrow_an_owner_cookie_session(provider, tmp_path, monkeypatch, story_cookies_enabled):
    resolver, requests = provider
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\tOWNER_SECRET\n")
    downloader = InstagramDownloader(Settings(STORY_ANONYMOUS_PROVIDER="storysaver", INSTAGRAM_COOKIES_FILE=str(cookies),
        INSTAGRAM_STORY_COOKIES_ENABLED=story_cookies_enabled))
    downloader.public_stories = resolver
    legacy = MagicMock(side_effect=AssertionError("Owner session must not be used"))
    monkeypatch.setattr(downloader, "_extract_info", legacy)
    monkeypatch.setattr(downloader, "_probe_item_audio", lambda item: True)
    result = await downloader.resolve("https://instagram.com/stories/person/222/", allow_story_session=False)
    assert result.items[0].media_type == "video"
    legacy.assert_not_called()
    assert "OWNER_SECRET" not in str(requests[0].headers)


@pytest.mark.asyncio
async def test_regular_users_story_worker_explicitly_disables_owner_session(monkeypatch):
    from app import worker
    from app.models import DownloadJob
    request = DownloadJob.create(user_id=7, chat_id=7, status_message_id=1,
        source_url="https://instagram.com/stories/person/111/")
    downloader = MagicMock(resolve=AsyncMock(return_value=ResolveResult([MediaItem("url", "story.jpg", "photo")])), cleanup=AsyncMock())
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock())
    bot = MagicMock(delete_message=AsyncMock())
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "_send_items_with_heartbeat", AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    monkeypatch.setattr(worker, "record_download_if_watched", AsyncMock())
    await worker.process_job(bot, MagicMock(), queue, MagicMock(), downloader,
        Settings(ADMIN_IDS="5", STORY_ANONYMOUS_PROVIDER="storysaver"), request)
    downloader.resolve.assert_awaited_once_with(request.source_url, allow_story_session=False)
