import asyncio
from dataclasses import replace
from time import time
from unittest.mock import AsyncMock, MagicMock

from aiogram import Bot
from aiogram.methods import AnswerInlineQuery
from aiogram.types import InlineQuery, Update, User
from fastapi import FastAPI, HTTPException
import httpx
import pytest
import pytest_asyncio

from app import inline
from app.bot import create_dispatcher
from app.config import Settings
from app.downloader import MediaItem, ResolveResult
from app.media_cache import CachedTelegramMedia
from app.media_transport import MediaTransport

URL = 'https://instagram.com/reel/InlineTest/'


def item(kind='video'):
    return MediaItem('https://scontent.cdninstagram.com/media', 'media.mp4' if kind == 'video' else 'media.jpg',
        kind, has_audio=True if kind == 'video' else None)


class Source(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body
        self.closed = False

    async def __aiter__(self):
        yield self.body

    async def aclose(self):
        self.closed = True


@pytest_asyncio.fixture
async def service(monkeypatch):
    settings = Settings(PUBLIC_BASE_URL='https://bot.example', STORY_ANONYMOUS_PROVIDER='storysaver')
    transport = MediaTransport(settings)
    service = inline.InlineService(settings, MagicMock(), transport)
    monkeypatch.setattr(service.downloader, 'resolve', AsyncMock(return_value=ResolveResult([item()])))
    monkeypatch.setattr('app.worker.build_caption', AsyncMock(return_value='<a href="source">Manba</a>'))
    monkeypatch.setattr(inline, 'load_cached_media', AsyncMock(return_value=None))
    service.limiter.allow_download = AsyncMock(return_value=(True, True))
    try:
        yield service
    finally:
        await service.close()
        await transport.close()


@pytest.mark.parametrize('url', [
    'http://scontent.cdninstagram.com/file', 'https://localhost/file', 'https://127.0.0.1/file',
    'https://cdninstagram.com.evil.test/file', 'https://secret@cdn.storysaver.org/file',
    'https://cdn.storysaver.org:8080/file', 'https://[bad/file',
])
def test_inline_relay_only_accepts_public_cdn_origins(url):
    assert not inline.public_media_url(url)


@pytest.mark.asyncio
async def test_inline_downloader_never_loads_owner_cookies(monkeypatch):
    # The source path need not exist: inline construction must clear it first.
    service = inline.InlineService(Settings(INSTAGRAM_COOKIES_FILE='nonexistent-owner-secrets'), MagicMock())
    assert service.downloader._cookie_file == ''
    assert service.settings.instagram_cookies_file == 'nonexistent-owner-secrets'
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['photo','video'])
async def test_fresh_public_results_use_expiring_relay_without_uploading(service, kind):
    service.downloader.resolve.return_value = ResolveResult([item(kind)])
    results = await service.results(URL)
    assert len(results) == 1 and results[0].type == kind
    url = results[0].photo_url if kind == 'photo' else results[0].video_url
    assert url.startswith('https://bot.example/inline/media/')
    assert 'cdninstagram' not in url and 'secret' not in url
    assert len(service.tickets) == 1
    service.downloader.resolve.assert_awaited_once_with(URL, allow_story_session=False)


@pytest.mark.asyncio
async def test_existing_file_id_is_only_read_after_public_resolution(service):
    events = []

    async def public(*args, **kwargs):
        events.append('public')
        return ResolveResult([item()])

    async def cached(*args, **kwargs):
        events.append('cache')
        return CachedTelegramMedia('saved-video', 'video')

    service.downloader.resolve.side_effect = public
    inline.load_cached_media.side_effect = cached
    results = await service.results(URL)
    assert events == ['public','cache']
    assert results[0].video_file_id == 'saved-video'
    assert not service.tickets


@pytest.mark.asyncio
async def test_private_or_partial_resolution_never_shares_existing_cache(service):
    service.downloader.resolve.side_effect = RuntimeError('Not public')
    with pytest.raises(RuntimeError):
        await service.results(URL)
    inline.load_cached_media.assert_not_awaited()
    service.downloader.resolve.side_effect = None
    service.downloader.resolve.return_value = ResolveResult([item()], partial=True)
    assert await service.results(URL) == []
    inline.load_cached_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_story_uses_public_scope_and_actual_expiry(service):
    url = 'https://instagram.com/stories/person/123/'
    media = replace(item(), source_url=url, expires_at=time()+8)
    service.downloader.resolve.return_value = ResolveResult([media])
    await service.results(url)
    assert inline.load_cached_media.await_args.kwargs['story_scope'].startswith('public:')
    assert inline.load_cached_media.await_args.args[2] == 30
    assert next(iter(service.tickets.values())).expires_at == media.expires_at


@pytest.mark.asyncio
async def test_each_carousel_slide_is_a_separate_selectable_inline_result(service):
    service.downloader.resolve.return_value = ResolveResult([item('photo'), item('video')])
    results = await service.results(URL)
    assert [result.id for result in results] == ['1','2']
    assert [result.type for result in results] == ['photo','video']
    assert '1/2' in results[0].title and '2/2' in results[1].title
    inline.load_cached_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_jpeg_or_large_photo_falls_back_to_private_download(service):
    service.downloader.resolve.return_value = ResolveResult([
        replace(item('photo'), filename='photo.webp'), replace(item('photo'), size=6*1024*1024),
    ])
    assert await service.results(URL) == []


@pytest.mark.asyncio
async def test_ticket_lifetime_fetch_budget_and_memory_are_bounded(service, monkeypatch):
    monkeypatch.setattr(inline, 'MAX_ENTRIES', 2)
    token, ticket = service.ticket(item(), story=False)
    assert service.ticket(item(), story=False)[0] == token
    ticket.remaining = 0
    with pytest.raises(HTTPException) as error:
        service.get_ticket(token)
    assert error.value.status_code == 404
    for index in range(3):
        service.ticket(replace(item(), url=f'https://cdn.storysaver.org/{index}'), story=False)
    assert len(service.tickets) == 2
    token, ticket = next(iter(service.tickets.items()))
    ticket.expires_at = time()-1
    with pytest.raises(HTTPException):
        service.get_ticket(token)


@pytest.mark.asyncio
async def test_private_fallback_is_bound_to_requesting_user_and_expires(service):
    parameter = service.remember(123, URL)
    assert len(parameter) <= 64
    assert service.pending_source(parameter, 123) == URL
    assert service.pending_source(parameter, 124) is None
    key = parameter.removeprefix('inline_')
    service.pending[key] = (0,123,URL)
    assert service.pending_source(parameter,123) is None


@pytest.mark.asyncio
async def test_signed_relay_works_after_restart_but_rejects_tampering_and_other_bots(service):
    token, original = service.ticket(item(), story=False)
    service.tickets.clear()
    recovered = service.get_ticket(token)
    assert recovered.item.url == original.item.url
    assert recovered.expires_at == original.expires_at
    assert 'Cookie' not in recovered.item.headers
    with pytest.raises(HTTPException):
        service.get_ticket('X'+token[1:])
    other = inline.InlineService(Settings(TELEGRAM_BOT_TOKEN='different-bot'), MagicMock())
    try:
        with pytest.raises(HTTPException):
            other.get_ticket(token)
    finally:
        await other.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('query_text', ['', 'hello', 'https://evil.test/reel/abc/', URL+' '+URL.replace('InlineTest','Other')])
async def test_empty_or_invalid_inline_queries_do_not_consume_limits(service, query_text):
    from aiogram import Dispatcher
    dispatcher = Dispatcher()
    dispatcher.include_router(inline.create_inline_router(service))
    bot = Bot('123456:'+'a'*35, session=AsyncMock(return_value=True))
    query = InlineQuery(id='query', from_user=User(id=123,is_bot=False,first_name='Test'), query=query_text, offset='')
    await dispatcher.feed_update(bot, Update(update_id=1, inline_query=query))
    answer = bot.session.await_args.args[1]
    assert not answer.results
    service.limiter.allow_download.assert_not_awaited()
    service.downloader.resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_inline_limit_denial_returns_button_without_extraction(service):
    from aiogram import Dispatcher
    service.limiter.allow_download.return_value = (True, False)
    dispatcher = Dispatcher()
    dispatcher.include_router(inline.create_inline_router(service))
    bot = Bot('123456:'+'a'*35, session=AsyncMock(return_value=True))
    query = InlineQuery(id='query',from_user=User(id=123,is_bot=False,first_name='Test'),query=URL,offset='')
    await dispatcher.feed_update(bot, Update(update_id=1,inline_query=query))
    answer = bot.session.await_args.args[1]
    assert not answer.results and 'Limit' in answer.button.text
    service.downloader.resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_inline_force_sub_blocks_results_and_opens_join_flow(service, monkeypatch):
    from app.channels import ForceSubChannel
    from aiogram.types import ChatMemberLeft
    monkeypatch.setattr('app.force_sub.list_channels', AsyncMock(return_value=[
        ForceSubChannel(channel_id=1,chat_ref='@channel',invite_link='https://t.me/channel',title='Channel',added_by=1)]))
    dispatcher = create_dispatcher(service.settings, service.pool)
    bot = Bot('123456:'+'a'*35,session=AsyncMock(return_value=True))
    user = User(id=123,is_bot=False,first_name='Test')
    monkeypatch.setattr(bot,'get_chat_member',AsyncMock(return_value=ChatMemberLeft(status='left',user=user)))
    query = InlineQuery(id='query',from_user=user,query=URL,offset='')
    try:
        await dispatcher.feed_update(bot, Update(update_id=1,inline_query=query))
        answer = bot.session.await_args.args[1]
        assert not answer.results and answer.button.start_parameter == 'inline_join'
    finally:
        await dispatcher.emit_shutdown(bot=bot)


@pytest.mark.asyncio
async def test_timed_out_inline_lookup_does_not_open_more_background_work(service):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        await release.wait()
        return ResolveResult([item()])

    service.downloader.resolve.side_effect = slow
    first = asyncio.create_task(service.resolve(URL))
    await entered.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(service.resolve(URL.replace('InlineTest', 'Other')))
    await asyncio.sleep(0)
    with pytest.raises(TimeoutError):
        await service.resolve(URL.replace('InlineTest', 'Third'))
    join = asyncio.create_task(service.resolve(URL))
    release.set()
    await asyncio.gather(second,join)
    assert service.downloader.resolve.await_count == 2


@pytest.mark.asyncio
async def test_dispatcher_answers_inline_and_keeps_existing_update_types(service):
    dispatcher = create_dispatcher(Settings(ADMIN_IDS='123'), MagicMock())
    original = dispatcher['inline_service']
    original.results = service.results
    original.limiter.allow_download = service.limiter.allow_download
    bot = Bot('123456:'+'a'*35, session=AsyncMock(return_value=True))
    query = InlineQuery(id='query-id', from_user=User(id=123,is_bot=False,first_name='Test'), query=URL, offset='')
    try:
        await dispatcher.feed_update(bot, Update(update_id=1, inline_query=query))
        answer = bot.session.await_args.args[1]
        assert isinstance(answer, AnswerInlineQuery)
        assert answer.results[0].type == 'video'
        assert answer.cache_time == 0 and answer.is_personal
        assert {'message','callback_query','inline_query'} <= set(dispatcher.resolve_used_update_types())
    finally:
        await dispatcher.emit_shutdown(bot=bot)


@pytest_asyncio.fixture
async def relay(service, monkeypatch):
    app = FastAPI()
    app.state.ready = True
    app.state.inline_service = service
    app.state.bot = MagicMock()
    inline.add_inline_routes(app)
    monkeypatch.setattr(inline, 'bot_audio_cover', AsyncMock(return_value=None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://bot.example') as client:
        yield client


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['photo','video'])
async def test_relay_preserves_source_bytes_closes_connections_and_uses_no_disk(service, relay, kind):
    body = b'\xff\xd8'+b'x'*90000 if kind == 'photo' else b'\x00\x00\x00\x18ftyp'+b'x'*90000
    stream = Source(body)
    requests = []

    async def source(request):
        requests.append(request)
        return httpx.Response(200, stream=stream, headers={'content-length':str(len(body))})

    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(source), follow_redirects=True)
    token, ticket = service.ticket(item(kind), story=False)
    url = f'/inline/media/{token}/{"photo.jpg" if kind == "photo" else "video.mp4"}'
    head = await relay.head(url)
    assert head.status_code == 200 and 'content-length' not in head.headers and not requests
    response = await relay.get(url)
    assert response.status_code == 200 and response.content == body
    assert stream.closed and ticket.remaining == 3
    assert response.headers['cache-control'] == 'private, no-store'
    assert service.transfers._value == inline.MAX_TRANSFERS


@pytest.mark.asyncio
async def test_relay_does_not_follow_cdn_redirect_or_expose_upstream_errors(service, relay):
    requests = []

    async def redirected(request):
        requests.append(request)
        return httpx.Response(302, headers={'Location':'http://127.0.0.1/PRIVATE-SECRET'})

    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(redirected), follow_redirects=True)
    token, _ = service.ticket(item(), story=False)
    response = await relay.get(f'/inline/media/{token}/video.mp4')
    assert response.status_code == 502 and len(requests) == 1
    assert 'PRIVATE-SECRET' not in response.text
    assert service.transfers._value == inline.MAX_TRANSFERS


@pytest.mark.asyncio
async def test_thumbnail_fallback_is_a_real_jpeg_and_expired_tokens_are_rejected(service, relay):
    token, ticket = service.ticket(item(), story=False)
    response = await relay.get(f'/inline/media/{token}/thumbnail.jpg')
    assert response.status_code == 200 and response.content.startswith(b'\xff\xd8')
    assert response.headers['content-type'] == 'image/jpeg'
    ticket.expires_at = 0
    assert (await relay.get(f'/inline/media/{token}/video.mp4')).status_code == 404
    assert (await relay.get('/inline/media/random/video.mp4')).status_code == 404
