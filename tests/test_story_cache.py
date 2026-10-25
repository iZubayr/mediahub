import asyncio
from dataclasses import replace
from time import time
from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendPhoto
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web
import httpx
import pytest

from app import worker
from app.config import Settings
from app.downloader import InstagramDownloader, MediaItem, ResolveResult
from app.errors import AuthenticationRequired, UnsupportedMedia
from app.media_cache import CachedTelegramMedia, source_cache_key, store_cached_media
from app.models import DownloadJob
from app.media_transport import MediaTransport
from app.public_stories import PublicStories


URL = "https://instagram.com/stories/person/123/"


def photo(identifier="123", **kwargs):
    return MediaItem(f"https://cdn.test/{identifier}.jpg", "story.jpg", "photo",
        source_url=f"https://www.instagram.com/stories/person/{identifier}/",
        expires_at=time() + 60, **kwargs)


def test_story_keys_require_exact_id_and_isolate_visibility_bot_and_audio():
    key = source_cache_key(URL, story_scope="public:bot1")
    assert key is not None
    assert key == source_cache_key("http://www.instagr.am/stories/Person/123/?igsh=tracking", story_scope="public:bot1")
    assert len({key, source_cache_key(URL, story_scope="session:bot1"),
        source_cache_key(URL, story_scope="public:bot2"),
        source_cache_key(URL, story_scope="public:bot1", variant="audio:cover"),
        source_cache_key(URL.replace("123", "124"), story_scope="public:bot1")}) == 5
    assert source_cache_key(URL) is None
    assert source_cache_key("https://instagram.com/stories/person/", story_scope="public:bot1") is None
    assert source_cache_key("https://evil.test/stories/person/123/", story_scope="public:bot1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("expiry", [None, 0, float("inf"), float("nan")])
async def test_story_without_valid_live_expiry_is_never_stored(expiry):
    pool = MagicMock()
    assert not await store_cached_media(pool, URL,
        CachedTelegramMedia("file", "photo", expiry), 86400, story_scope="public:bot1")
    pool.acquire.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_cache_shares_story_lookup_and_returns_independent_items():
    downloader = InstagramDownloader(Settings(INSTAGRAM_STORY_COOKIES_ENABLED=True, INSTAGRAM_COOKIES_FILE="test-owner-session"))
    downloader._resolve_uncached = AsyncMock(return_value=ResolveResult([photo()]))
    results = await asyncio.gather(*(downloader.resolve(URL) for _ in range(10)))
    downloader._resolve_uncached.assert_awaited_once()
    results[0].items[0].headers["mutated"] = "yes"
    assert all("mutated" not in result.items[0].headers for result in results[1:])
    # Cached owner results must not bypass authorization on the next call.
    with pytest.raises(AuthenticationRequired):
        await downloader.resolve(URL, allow_story_session=False)
    await downloader.close()


@pytest.mark.asyncio
async def test_expired_story_and_partial_results_are_resolved_again():
    downloader = InstagramDownloader(Settings(INSTAGRAM_STORY_COOKIES_ENABLED=True, INSTAGRAM_COOKIES_FILE="test-owner-session"))
    expired = replace(photo(), expires_at=time() - 1)
    downloader._resolve_uncached = AsyncMock(side_effect=[
        ResolveResult([expired]), ResolveResult([photo()], partial=True), ResolveResult([photo()]),
    ])
    for _ in range(3):
        await downloader.resolve(URL)
    assert downloader._resolve_uncached.await_count == 3
    await downloader.close()


@pytest.mark.asyncio
async def test_public_story_cache_also_skips_repeated_media_audio_probes():
    downloader = InstagramDownloader(Settings(STORY_ANONYMOUS_PROVIDER="storysaver"))
    downloader.public_stories.resolve = AsyncMock(return_value={"id": "123"})
    downloader._resolve_result = AsyncMock(return_value=ResolveResult([photo()]))
    await downloader.resolve(URL, allow_story_session=False)
    await downloader.resolve(URL, allow_story_session=False)
    downloader._resolve_result.assert_awaited_once()
    await downloader.close()


@pytest.mark.asyncio
async def test_downloader_close_cancels_shared_story_lookup():
    downloader = InstagramDownloader(Settings(INSTAGRAM_STORY_COOKIES_ENABLED=True, INSTAGRAM_COOKIES_FILE="test-owner-session"))
    started = asyncio.Event()

    async def blocked(_url):
        started.set()
        await asyncio.Event().wait()

    downloader._resolve_uncached = AsyncMock(side_effect=blocked)
    caller = asyncio.create_task(downloader.resolve(URL))
    await started.wait()
    await downloader.close()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert not downloader._resolve_inflight


@pytest.mark.asyncio
async def test_new_story_id_refreshes_cached_profile_and_shares_lookup():
    calls = []

    async def response(request):
        calls.append(request)
        identifiers = ["123"] if len(calls) == 1 else ["123", "124"]
        return httpx.Response(200, json={"user_info": {"username": "person", "is_private": False},
            "stories": [{"id": key, "media_type": "image", "source": "https://cdn.storysaver.org/file",
                "taken_at_raw": str(int(time()))} for key in identifiers]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        resolver = PublicStories(MagicMock(client=client))
        await resolver.resolve(URL)
        results = await asyncio.gather(*(resolver.resolve(URL.replace("123", "124")) for _ in range(10)))
        assert len(calls) == 2
        assert all(result["id"] == "124" for result in results)
        await resolver.close()


@pytest.fixture
def delivery(monkeypatch):
    settings = Settings(STORY_ANONYMOUS_PROVIDER="storysaver", TELEGRAM_BOT_TOKEN="test-bot")
    job = DownloadJob.create(user_id=7, chat_id=7, status_message_id=1, source_url=URL)
    bot = MagicMock(delete_message=AsyncMock(), edit_message_text=AsyncMock())
    pool = MagicMock()
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock(), interrupt=AsyncMock())
    downloader = MagicMock(resolve=AsyncMock(return_value=ResolveResult([photo()])), cleanup=AsyncMock())
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    monkeypatch.setattr(worker, "get_text", AsyncMock(return_value="text"))
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="caption"))
    monkeypatch.setattr(worker, "record_download_if_watched", AsyncMock())
    monkeypatch.setattr(worker, "load_cached_media", AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "store_cached_media", AsyncMock(return_value=True))
    monkeypatch.setattr(worker, "send_item", AsyncMock(return_value=CachedTelegramMedia("fresh", "photo")))
    monkeypatch.setattr(worker, "send_cached_item", AsyncMock())
    return bot, pool, queue, MagicMock(), downloader, settings, job


@pytest.mark.asyncio
async def test_exact_story_file_cache_skips_provider_and_stream(delivery):
    bot, pool, queue, limiter, downloader, settings, job = delivery
    cached = CachedTelegramMedia("saved", "photo", time() + 10)
    worker.load_cached_media.return_value = cached
    await worker.process_job(*delivery)
    downloader.resolve.assert_not_awaited()
    worker.send_item.assert_not_awaited()
    worker.send_cached_item.assert_awaited_once_with(bot, pool, settings, job, cached)
    assert worker.load_cached_media.await_args.args[2] == 30
    assert worker.load_cached_media.await_args.kwargs == worker._story_cache_options(settings)
    worker.store_cached_media.assert_not_awaited()  # Hits never extend lifetime.
    queue.acknowledge.assert_awaited_once_with(job)


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["photo", "video"])
async def test_new_story_delivery_persists_file_with_bounded_expiry(delivery, media_type):
    delivery[4].resolve.return_value = ResolveResult([replace(photo(), media_type=media_type, has_audio=True)])
    worker.send_item.return_value = CachedTelegramMedia("fresh", media_type)
    await worker.process_job(*delivery)
    args = worker.store_cached_media.await_args.args
    assert args[1] == URL and args[2].file_id == "fresh"
    assert time() < args[2].expires_at <= time() + 30
    assert args[3] == 86400  # Story writes must preserve older post entries.
    delivery[4].resolve.assert_awaited_once_with(URL, allow_story_session=False)


@pytest.mark.asyncio
async def test_story_audio_cache_preserves_visibility_and_audio_variant(delivery, monkeypatch):
    bot, pool, queue, limiter, downloader, settings, job = delivery
    job.audio_only = True
    monkeypatch.setattr(worker, "bot_audio_cover", AsyncMock(return_value=b"cover"))
    worker.load_cached_media.return_value = CachedTelegramMedia("saved-audio", "audio")
    await worker.process_job(*delivery)
    options = worker.load_cached_media.await_args.kwargs
    assert options["story_scope"] == worker._story_cache_options(settings)["story_scope"]
    assert options["variant"].startswith("audio:m4a-copy-mp3-v2:")
    downloader.resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_removed_admin_cannot_access_cached_session_story(delivery):
    bot, pool, queue, limiter, downloader, _, job = delivery
    await worker.process_job(bot, pool, queue, limiter, downloader, Settings(ADMIN_IDS="9"), job)
    worker.load_cached_media.assert_not_awaited()
    worker.send_cached_item.assert_not_awaited()
    downloader.resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_cached_story_network_failure_is_not_replayed(delivery):
    worker.load_cached_media.return_value = CachedTelegramMedia("saved", "photo")
    worker.send_cached_item.side_effect = TelegramNetworkError(method=SendPhoto(chat_id=7, photo="saved"), message="uncertain")
    await worker.process_job(*delivery)
    delivery[4].resolve.assert_not_awaited()
    worker.send_item.assert_not_awaited()
    worker.store_cached_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_username_story_link_reuses_each_current_id_without_streaming(delivery):
    bot, pool, _, _, downloader, settings, job = delivery
    job.source_url = "https://instagram.com/stories/person/"
    worker.load_cached_media.return_value = CachedTelegramMedia("saved", "photo")
    await worker.send_items(bot, pool, downloader, settings, job, [photo("123"), photo("124")], 2)
    worker.send_item.assert_not_awaited()
    assert worker.send_cached_item.await_count == 2
    assert {call.args[1] for call in worker.load_cached_media.await_args_list} == {photo("123").source_url, photo("124").source_url}
    assert {call.kwargs["caption"] for call in worker.send_cached_item.await_args_list} == {"caption • 1/2", "caption • 2/2"}


@pytest.mark.asyncio
async def test_rejected_second_story_falls_back_only_for_that_item(delivery, monkeypatch):
    bot, pool, _, _, downloader, settings, job = delivery
    job.source_url = "https://instagram.com/stories/person/"
    worker.load_cached_media.return_value = CachedTelegramMedia("saved", "photo")
    worker.send_cached_item.side_effect = [None, TelegramBadRequest(method=SendPhoto(chat_id=7, photo="saved"), message="wrong file identifier")]
    invalidate = AsyncMock()
    monkeypatch.setattr(worker, "invalidate_cached_media", invalidate)
    items = [photo("123"), photo("124")]
    await worker.send_items(bot, pool, downloader, settings, job, items, 2)
    worker.send_item.assert_awaited_once()
    assert worker.send_item.await_args.args[4].source_url == items[1].source_url
    assert invalidate.await_args.args[1] == items[1].source_url
    assert worker.store_cached_media.await_args.args[1] == items[1].source_url


@pytest.mark.asyncio
async def test_story_cache_database_failure_does_not_fail_delivery(delivery):
    worker.load_cached_media.side_effect = RuntimeError("unavailable")
    worker.store_cached_media.side_effect = RuntimeError("unavailable")
    await worker.process_job(*delivery)
    worker.send_item.assert_awaited_once()
    delivery[2].acknowledge.assert_awaited_once_with(delivery[-1])


@pytest.mark.asyncio
async def test_story_ttl_zero_disables_resolve_and_file_reuse(delivery):
    bot, pool, queue, limiter, downloader, settings, job = delivery
    settings.story_cache_ttl_seconds = 0
    await worker.process_job(*delivery)
    assert worker.load_cached_media.await_args.args[2] == 0
    worker.store_cached_media.assert_not_awaited()
    worker.send_item.assert_awaited_once()


def test_public_story_video_audio_probe_uses_validated_provider_cdn(monkeypatch):
    probe = MagicMock(return_value=True)
    monkeypatch.setattr("app.downloader.probe_mp4_audio", probe)
    item = MediaItem("https://cdn.storysaver.org/video", "story.mp4", "video")
    assert InstagramDownloader._probe_item_audio(item) is True
    probe.assert_called_once_with(item.url, item.headers)


@pytest.mark.asyncio
async def test_slow_cache_times_out_and_delivery_continues(delivery, monkeypatch):
    monkeypatch.setattr(worker, "CACHE_TIMEOUT_SECONDS", .01)

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    worker.load_cached_media.side_effect = stalled
    await asyncio.wait_for(worker.process_job(*delivery), timeout=1)
    worker.send_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_aiogram_story_upload_then_cached_file_id_reuses_no_source(monkeypatch, tmp_path):
    """Real aiogram/loopback HTTP delivery; isolated fake upstream and DB."""
    body = b"\xff\xd8\xff" + bytes(range(256)) * 500
    upstream = {"metadata": 0, "media": 0}
    uploads = []
    rows = {}

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield body

    async def origin(request):
        if request.method == "POST":
            upstream["metadata"] += 1
            return httpx.Response(200, json={"user_info": {"username": "person", "is_private": False},
                "stories": [{"id": "123", "media_type": "image", "taken_at_raw": str(int(time())),
                    "source": "https://cdn.storysaver.org/image"}]})
        upstream["media"] += 1
        return httpx.Response(200, stream=Source(), headers={"content-type": "image/jpeg", "content-length": str(len(body))})

    async def telegram(request):
        if request.match_info["method"] == "deleteMessage":
            return web.json_response({"ok": True, "result": True})
        fields = await request.post()
        files = [field for field in fields.values() if isinstance(field, web.FileField)]
        if files:
            assert files[0].file.read() == body
            uploads.append("multipart")
        else:
            assert fields["photo"] == "saved-photo"
            uploads.append("file_id")
        return web.json_response({"ok": True, "result": {"message_id": len(uploads)+2, "date": 0,
            "chat": {"id": 7, "type": "private"}, "photo": [
                {"file_id": "saved-photo", "file_unique_id": "unique-photo", "width": 1080, "height": 1920}]}})

    async def load(_query, key, _ttl):
        return rows.get(key)

    async def store(_query, key, file_id, media_type, _retention, expires_at):
        rows[key] = {"file_id": file_id, "media_type": media_type, "expires_at": expires_at}
        return 1

    conn = MagicMock(fetchrow=AsyncMock(side_effect=load), fetchval=AsyncMock(side_effect=store))
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    queue = MagicMock(touch=AsyncMock(), acknowledge=AsyncMock())
    settings = Settings(STORY_ANONYMOUS_PROVIDER="storysaver", TELEGRAM_BOT_TOKEN="123456:" + "a"*35,
        TEMP_DIR=str(tmp_path / "unused"))
    transport = MediaTransport(settings)
    await transport.client.aclose()
    transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin))
    downloader = InstagramDownloader(settings, transport=transport)
    monkeypatch.setattr(worker, "build_caption", AsyncMock(return_value="caption"))
    monkeypatch.setattr(worker, "notify_status_text", MagicMock())
    monkeypatch.setattr(worker, "record_download_if_watched", AsyncMock())
    app = web.Application()
    app.router.add_post("/bot{token}/{method}", telegram)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    session = AiohttpSession(api=TelegramAPIServer.from_base(f"http://127.0.0.1:{runner.addresses[0][1]}"))
    bot = Bot(settings.telegram_bot_token, session=session)
    try:
        for _ in range(2):
            job = DownloadJob.create(user_id=7, chat_id=7, status_message_id=1, source_url=URL)
            await asyncio.wait_for(worker.process_job(bot, pool, queue, MagicMock(), downloader, settings, job), timeout=5)
    finally:
        await session.close()
        await downloader.close()
        await transport.close()
        await runner.cleanup()
    assert uploads == ["multipart", "file_id"]
    assert upstream == {"metadata": 1, "media": 1}
    assert conn.fetchval.await_count == 1
    assert queue.acknowledge.await_count == 2
    assert not list(tmp_path.iterdir())
