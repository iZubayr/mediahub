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
from app.downloader import InstagramDownloader, MediaItem, ResolveResult
from app.errors import AudioUnavailable, AuthenticationRequired, PrivateMedia, UnsupportedMedia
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
    monkeypatch.setattr(service.downloader, 'warm_session', MagicMock(return_value=True))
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
    assert len({result.id for result in results}) == 2
    assert all(len(result.id) <= 64 for result in results)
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
    assert stream.closed and ticket.remaining == inline.FETCH_BUDGET-1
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


@pytest.mark.asyncio
async def test_real_video_preview_survives_restart_and_is_cached_without_using_fetch_budget(service, relay):
    body = b'\xff\xd8'+b'actual-instagram-video-cover'
    requests = []

    async def origin(request):
        requests.append(request)
        return httpx.Response(200, stream=Source(body))

    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin))
    token, _ = service.ticket(replace(item(), thumbnail_url='https://cdn.storysaver.org/video-cover.jpg'), story=False)
    service.tickets.clear()
    ticket = service.get_ticket(token)
    assert ticket.item.thumbnail_url.endswith('/video-cover.jpg')
    root = f'/inline/media/{token}/thumbnail.jpg'
    head = await relay.head(root)
    assert head.status_code == 200 and 'content-length' not in head.headers and not requests
    responses = await asyncio.gather(*(relay.get(root) for _ in range(6)))
    assert all(response.status_code == 200 and response.content == body for response in responses)
    assert len(requests) == 1 and requests[0].url.path == '/video-cover.jpg'
    assert ticket.remaining == inline.FETCH_BUDGET
    assert service.preview_bytes == len(body)


@pytest.mark.asyncio
@pytest.mark.parametrize('preview', ['http://127.0.0.1/secret', 'https://evil.test/cover.jpg'])
async def test_thumbnail_never_fetches_unapproved_origin(service, relay, preview):
    token, _ = service.ticket(replace(item(), thumbnail_url=preview), story=False)
    service.transport.client.stream = MagicMock(side_effect=AssertionError('Must not fetch'))
    response = await relay.get(f'/inline/media/{token}/thumbnail.jpg')
    assert response.status_code == 200
    service.transport.client.stream.assert_not_called()


@pytest.mark.asyncio
async def test_thumbnail_rejects_oversize_body_and_redirect_without_following(service, monkeypatch):
    requests = []

    async def origin(request):
        requests.append(request)
        if request.url.path == '/redirect':
            return httpx.Response(302, headers={'Location':'http://127.0.0.1/secret'})
        return httpx.Response(200, stream=Source(b'\xff\xd8'+b'x'*100))

    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin), follow_redirects=True)
    monkeypatch.setattr(inline, 'MAX_PREVIEW_BYTES', 50)
    for path in ('large', 'redirect'):
        _, ticket = service.ticket(replace(item(), thumbnail_url='https://cdn.storysaver.org/'+path), story=False)
        assert await service.preview(ticket) is None
    assert len(requests) == 2 and service.preview_bytes == 0
    assert service.preview_slots._value == 2


@pytest.mark.asyncio
async def test_repeated_query_shares_pending_limit_check_and_keeps_other_links_separate(service):
    entered, release = asyncio.Event(), asyncio.Event()

    async def allow(user):
        entered.set()
        await release.wait()
        return True, True

    service.limiter.allow_download.side_effect = allow
    first = asyncio.create_task(service.allow_query(123, URL))
    await entered.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(service.allow_query(123, URL+'?igsh=tracking'))
    release.set()
    assert await second == (True, True)
    assert await service.allow_query(123, URL) == (True, True)
    assert service.limiter.allow_download.await_count == 1
    await service.allow_query(124, URL)
    await service.allow_query(123, URL.replace('InlineTest', 'Other'))
    assert service.limiter.allow_download.await_count == 3


@pytest.mark.asyncio
async def test_latest_inline_query_replaces_old_work_without_waiting_for_it(service, monkeypatch):
    monkeypatch.setattr(inline, 'QUERY_DEBOUNCE', 0)
    old_entered, cancelled, new_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def dispatch(bot, update):
        if update.update_id == 1:
            old_entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        else:
            new_entered.set()

    dispatcher = MagicMock(feed_update=AsyncMock(side_effect=dispatch))
    user = User(id=123, is_bot=False, first_name='Test')
    def update(identifier):
        return Update(update_id=identifier, inline_query=InlineQuery(id=str(identifier), from_user=user, query=URL, offset=''))

    assert service.submit(dispatcher, None, update(1))
    await asyncio.wait_for(old_entered.wait(), 1)
    assert service.submit(dispatcher, None, update(2))
    await asyncio.wait_for(new_entered.wait(), 1)
    await cancelled.wait()
    assert service.submit(dispatcher, None, update(1))  # A delayed retry cannot overwrite new text.
    assert dispatcher.feed_update.await_count == 2


@pytest.mark.asyncio
async def test_rapid_typing_is_debounced_and_query_tasks_are_bounded(service, monkeypatch):
    monkeypatch.setattr(inline, 'MAX_QUERY_TASKS', 1)
    dispatcher = MagicMock(feed_update=AsyncMock())
    def update(identifier, user_id=123):
        return Update(update_id=identifier, inline_query=InlineQuery(id=str(identifier),
            from_user=User(id=user_id, is_bot=False, first_name='Test'), query=URL, offset=''))
    for identifier in range(10):
        assert service.submit(dispatcher, None, update(identifier))
    assert not service.submit(dispatcher, None, update(10, 124))
    await asyncio.gather(*service.query_tasks.values())
    assert dispatcher.feed_update.await_count == 1
    assert dispatcher.feed_update.await_args.args[1].update_id == 9


@pytest.mark.asyncio
async def test_relay_waits_for_busy_slot_instead_of_dropping_a_preview_fetch(service, relay):
    async def origin(request):
        return httpx.Response(200, stream=Source(b'\xff\xd8photo'))
    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin))
    token, _ = service.ticket(item('photo'), story=False)
    for _ in range(inline.MAX_TRANSFERS):
        await service.transfers.acquire()
    request = asyncio.create_task(relay.get(f'/inline/media/{token}/photo.jpg'))
    await asyncio.sleep(0.02)
    assert not request.done()
    service.transfers.release()
    assert (await request).status_code == 200
    service.transfers.release()
    assert service.transfers._value == inline.MAX_TRANSFERS


@pytest.mark.asyncio
async def test_story_ticket_near_expiry_is_renewed_and_result_ids_follow_media(service, monkeypatch):
    token, ticket = service.ticket(item(), story=True)
    current = time()
    monkeypatch.setattr(inline, 'time', lambda: current+28)
    assert service.ticket(item(), story=True)[0] != token
    first = (await service.results(URL))[0]
    again = (await service.results(URL+'?igsh=tracking'))[0]
    other = (await service.results(URL.replace('InlineTest','Other')))[0]
    assert first.id == again.id and first.id != other.id


@pytest.mark.asyncio
async def test_group_inline_uses_known_audible_file_when_anonymous_rendition_has_no_audio(service):
    from aiogram import Dispatcher
    events = []

    async def muted_public(*args, **kwargs):
        events.append('public-metadata-resolved-audio-unavailable')
        raise AudioUnavailable('No audible public rendition')

    async def cache(*args, **kwargs):
        events.append('audio-checked-file-cache')
        return CachedTelegramMedia('known-audible-video', 'video')

    service.downloader.resolve.side_effect = muted_public
    inline.load_cached_media.side_effect = cache
    dispatcher = Dispatcher()
    dispatcher.include_router(inline.create_inline_router(service))
    bot = Bot('123456:'+'a'*35, session=AsyncMock(return_value=True))
    query = InlineQuery(id='group-query', from_user=User(id=123,is_bot=False,first_name='Test'),
        query=URL, offset='', chat_type='supergroup')
    await dispatcher.feed_update(bot, Update(update_id=1, inline_query=query))
    answer = bot.session.await_args.args[1]
    assert answer.results[0].video_file_id == 'known-audible-video'
    assert events == ['public-metadata-resolved-audio-unavailable','audio-checked-file-cache']
    assert not service.tickets  # Telegram sends its known file directly.
    assert (await service.results(URL))[0].video_file_id == 'known-audible-video'
    service.downloader.resolve.assert_awaited_once()


@pytest.mark.asyncio
async def test_cached_audio_public_proof_is_short_and_never_renewed_by_cache_hits(service, monkeypatch):
    service.downloader.resolve.side_effect = AudioUnavailable('No audio')
    inline.load_cached_media.return_value = CachedTelegramMedia('audible-video', 'video')
    clock = [100.0]
    monkeypatch.setattr(inline, 'monotonic', lambda: clock[0])
    await service.results(URL)
    key = service.downloader._resolve_cache_key(URL)
    expiry = service.audio_proofs[key]
    clock[0] += 20
    await service.results(URL)
    assert service.audio_proofs[key] == expiry
    assert service.downloader.resolve.await_count == 1
    clock[0] += 11
    await service.results(URL)
    assert service.downloader.resolve.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('cached', [None, CachedTelegramMedia('unrelated-photo', 'photo')])
async def test_muted_rendition_cannot_be_shared_without_known_audible_video(service, cached):
    service.downloader.resolve.side_effect = AudioUnavailable('No audio')
    inline.load_cached_media.return_value = cached
    with pytest.raises(AudioUnavailable):
        await service.results(URL)


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [AuthenticationRequired('Login'), PrivateMedia('Private'), UnsupportedMedia('Provider failed')])
async def test_only_audio_failure_can_reuse_unscoped_post_cache(service, error):
    service.downloader.resolve.side_effect = error
    inline.load_cached_media.return_value = CachedTelegramMedia('owner-only-video', 'video')
    with pytest.raises(type(error)):
        await service.results(URL)
    inline.load_cached_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_public_story_file_cache_works_during_provider_failure(service):
    service.downloader.resolve.side_effect = UnsupportedMedia('Provider temporarily unavailable')
    inline.load_cached_media.return_value = CachedTelegramMedia('public-story-video', 'video', expires_at=time()+10)
    results = await service.results('https://instagram.com/stories/person/123/')
    assert results[0].video_file_id == 'public-story-video'
    assert inline.load_cached_media.await_args.kwargs['story_scope'].startswith('public:')
    assert inline.load_cached_media.await_args.args[2] == 30
    service.downloader.resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_profile_story_link_still_refreshes_its_current_list(service):
    service.downloader.resolve.side_effect = UnsupportedMedia('Provider unavailable')
    inline.load_cached_media.return_value = CachedTelegramMedia('stale-story', 'video')
    with pytest.raises(UnsupportedMedia):
        await service.results('https://instagram.com/stories/person/')
    inline.load_cached_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_switching_from_private_to_inline_shares_public_story_metadata_only(service):
    normal = InstagramDownloader(service.settings, transport=service.transport)
    normal._cookie_file = 'owner-session-must-not-be-copied'
    profile = {
        'user_info':{'username':'person','is_private':False},
        'stories':[{'id':'123','media_type':'image','source':'https://cdn.storysaver.org/photo.jpg',
                    'taken_at_raw':str(int(time()))}],
    }
    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200,json=profile)))
    normal.public_stories._profile = AsyncMock(wraps=normal.public_stories._profile)
    candidate = inline.InlineService(service.settings, service.pool, service.transport, downloader=normal)
    url = 'https://instagram.com/stories/person/123/'
    try:
        await normal.resolve(url)
        results = await candidate.results(url)
        assert results[0].type == 'photo'
        assert candidate.downloader._cookie_file == ''
        assert candidate.downloader.public_stories is normal.public_stories
        await candidate.close()
        assert (await normal.resolve(url)).items[0].media_type == 'photo'
        assert normal.public_stories._profile.await_count == 1
    finally:
        await candidate.close()
        await normal.close()


@pytest.mark.asyncio
async def test_fresh_public_video_can_recover_audible_rendition_using_regular_download_path(service):
    normal = InstagramDownloader(service.settings, transport=service.transport)
    normal.resolve = AsyncMock(return_value=ResolveResult([item()]))
    service.audio_downloader = normal
    service.downloader.resolve.side_effect = AudioUnavailable('Public metadata available, muted rendition')
    try:
        results = await service.results(URL)
        assert results[0].video_url.endswith('/video.mp4')
        assert service.downloader._cookie_file == ''
        normal.resolve.assert_awaited_once_with(URL, allow_story_session=False)
    finally:
        await normal.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [PrivateMedia('Private'), AuthenticationRequired('Login required'), UnsupportedMedia('Unknown failure')])
async def test_regular_audio_path_cannot_bypass_failed_public_validation(service, error):
    normal = InstagramDownloader(service.settings, transport=service.transport)
    normal.resolve = AsyncMock(return_value=ResolveResult([item()]))
    service.audio_downloader = normal
    service.downloader.resolve.side_effect = error
    try:
        with pytest.raises(type(error)):
            await service.results(URL)
        normal.resolve.assert_not_awaited()
        assert not service.audio_proofs
        with pytest.raises(ValueError, match='Public metadata proof'):
            await service.resolve(URL, public_audio=True)
        normal.resolve.assert_not_awaited()
    finally:
        await normal.close()


@pytest.mark.asyncio
async def test_public_metadata_reads_cached_video_before_any_cdn_audio_probe(service, monkeypatch):
    # Real metadata conversion, with the exact muted rendition that used to
    # block an otherwise valid cached group inline video.
    service.downloader.resolve = InstagramDownloader.resolve.__get__(service.downloader)
    monkeypatch.setattr(service.downloader, '_extract_info', MagicMock(return_value=({
        'id':'public-video','url':'https://scontent.cdninstagram.com/muted.mp4',
        'ext':'mp4','vcodec':'h264','acodec':'none',
    }, False)))
    probe = MagicMock(side_effect=AssertionError('A cached video must not need a CDN audio probe'))
    monkeypatch.setattr(service.downloader, '_probe_item_audio', probe)
    inline.load_cached_media.return_value = CachedTelegramMedia('known-audible-video', 'video')
    results = await service.results(URL)
    assert results[0].video_file_id == 'known-audible-video'
    assert not service.tickets
    probe.assert_not_called()
    assert service.downloader._cookie_file == ''


@pytest.mark.asyncio
async def test_uncached_metadata_only_video_still_requires_regular_audio_validation(service, monkeypatch):
    normal = InstagramDownloader(service.settings, transport=service.transport)
    normal.resolve = AsyncMock(return_value=ResolveResult([item()]))
    service.audio_downloader = normal
    service.downloader.resolve.return_value = ResolveResult([replace(item(), has_audio=False)])
    monkeypatch.setattr(service.downloader, '_probe_item_audio', MagicMock(return_value=False))
    try:
        results = await service.results(URL)
        assert results[0].video_url.endswith('/video.mp4')
        normal.resolve.assert_awaited_once_with(URL, allow_story_session=False)
    finally:
        await normal.close()


@pytest.mark.asyncio
async def test_fresh_audible_video_does_not_fetch_instagram_metadata_twice(service, monkeypatch):
    metadata_item = replace(item(), has_audio=None)
    service.downloader.resolve.return_value = ResolveResult([metadata_item])
    probe = MagicMock(return_value=True)
    monkeypatch.setattr(service.downloader, '_probe_item_audio', probe)
    normal = InstagramDownloader(service.settings, transport=service.transport)
    normal.resolve = AsyncMock(side_effect=AssertionError('Must not repeat metadata lookup'))
    service.audio_downloader = normal
    try:
        assert (await service.results(URL))[0].video_url.endswith('/video.mp4')
        assert (await service.results(URL))[0].video_url.endswith('/video.mp4')
        service.downloader.resolve.assert_awaited_once()
        normal.resolve.assert_not_awaited()
        probe.assert_called_once()
        assert metadata_item.has_audio is None  # Do not mutate shared metadata.
    finally:
        await normal.close()


@pytest.mark.asyncio
async def test_complete_pasted_link_skips_typing_delay(service, monkeypatch):
    monkeypatch.setattr(inline, 'QUERY_DEBOUNCE', 30)
    called = asyncio.Event()
    dispatcher = MagicMock(feed_update=AsyncMock(side_effect=lambda *args: called.set()))
    update = Update(update_id=1,inline_query=InlineQuery(id='paste',
        from_user=User(id=123,is_bot=False,first_name='Test'),query=URL,offset=''))
    assert service.submit(dispatcher,None,update)
    await asyncio.wait_for(called.wait(), 1)


@pytest.mark.asyncio
async def test_unfinished_link_keeps_typing_debounce(service, monkeypatch):
    monkeypatch.setattr(inline, 'QUERY_DEBOUNCE', 30)
    dispatcher = MagicMock(feed_update=AsyncMock())
    update = Update(update_id=1,inline_query=InlineQuery(id='typing',
        from_user=User(id=123,is_bot=False,first_name='Test'),query=URL.rstrip('/'),offset=''))
    assert service.submit(dispatcher,None,update)
    await asyncio.sleep(0.01)
    dispatcher.feed_update.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_post_answer_uses_short_personal_telegram_cache(service):
    from aiogram import Dispatcher
    dispatcher = Dispatcher()
    dispatcher.include_router(inline.create_inline_router(service))
    bot = Bot('123456:'+'a'*35,session=AsyncMock(return_value=True))
    query=InlineQuery(id='personal',from_user=User(id=123,is_bot=False,first_name='Test'),query=URL,offset='')
    await dispatcher.feed_update(bot,Update(update_id=1,inline_query=query))
    answer=bot.session.await_args.args[1]
    assert 0 < answer.cache_time <= inline.PERSONAL_CACHE_SECONDS
    assert answer.is_personal
    assert service.answer_cache_time(URL, []) == 0
    assert service.answer_cache_time('https://instagram.com/stories/person/123/',answer.results) == 0


@pytest.mark.asyncio
async def test_telegram_cache_does_not_outlive_public_visibility_proof(service, monkeypatch):
    results=await service.results(URL)
    clock=100.0
    monkeypatch.setattr(inline,'monotonic',lambda:clock)
    key=service.downloader._resolve_cache_key(URL)
    service.audio_proofs[key]=clock+1.9
    assert service.answer_cache_time(URL,results)==1
    service.audio_proofs[key]=clock-1
    assert service.answer_cache_time(URL,results)==0


@pytest.mark.asyncio
async def test_checked_audio_cache_keeps_original_proof_and_story_expiry(service, monkeypatch):
    clock=[100.0]
    monkeypatch.setattr(inline,'monotonic',lambda:clock[0])
    monkeypatch.setattr(inline,'time',lambda:1000.0)
    key=service.downloader._resolve_cache_key(URL)
    service.audio_proofs[key]=130.0
    service.remember_audio(URL,ResolveResult([replace(item(),expires_at=1003.0)]))
    assert service.verified_audio[key][0]==103.0
    clock[0]=101.0
    cached=await service.resolve(URL,public_audio=True)
    cached.items[0].headers['test']='caller-mutation'
    assert 'test' not in service.verified_audio[key][1].items[0].headers
    assert service.verified_audio[key][0]==103.0


@pytest.mark.asyncio
async def test_checked_audio_cache_bounds_total_items(service,monkeypatch):
    monkeypatch.setattr(inline,'MAX_ENTRIES',3)
    for name in ('first','second'):
        url=URL.replace('InlineTest',name)
        key=service.downloader._resolve_cache_key(url)
        service.audio_proofs[key]=inline.monotonic()+30
        service.remember_audio(url,ResolveResult([item(),item()]))
    assert service.verified_audio_items==2
    assert len(service.verified_audio)==1


@pytest.mark.asyncio
async def test_preview_prefetch_overlaps_audio_and_survives_query_cancellation(service, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    requests = []
    async def origin(request):
        requests.append(request)
        started.set()
        await release.wait()
        return httpx.Response(200, content=b'\xff\xd8actual-cover')
    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin))
    media = replace(item(),has_audio=None,thumbnail_url='https://cdn.storysaver.org/cover.jpg')
    service.downloader.resolve.return_value = ResolveResult([media])
    async def audio(url, result):
        await started.wait()
        await release.wait()
        return ResolveResult([replace(media,has_audio=True)])
    monkeypatch.setattr(service,'probe_selected_audio',audio)
    query = asyncio.create_task(service.results(URL))
    await asyncio.wait_for(started.wait(),1)
    ticket = next(iter(service.tickets.values()))
    followers = [asyncio.create_task(service.preview(ticket)) for _ in range(5)]
    query.cancel()
    await asyncio.gather(query,return_exceptions=True)
    release.set()
    assert await asyncio.gather(*followers) == [b'\xff\xd8actual-cover']*5
    assert len(requests) == 1
    assert service.preview_slots._value == 2


@pytest.mark.asyncio
async def test_preview_origin_failure_is_briefly_deduplicated_and_can_recover(service, monkeypatch):
    calls = []
    async def origin(request):
        calls.append(request)
        return httpx.Response(503) if len(calls)==1 else httpx.Response(200,content=b'\xff\xd8cover')
    await service.transport.client.aclose()
    service.transport.client = httpx.AsyncClient(transport=httpx.MockTransport(origin))
    _,ticket = service.ticket(replace(item(),thumbnail_url='https://cdn.storysaver.org/cover.jpg'),story=False)
    clock = [100.0]
    monkeypatch.setattr(inline,'monotonic',lambda:clock[0])
    assert await service.preview(ticket) is None
    assert await service.preview(ticket) is None
    assert len(calls)==1
    clock[0] += 1.1
    assert await service.preview(ticket) == b'\xff\xd8cover'
    assert len(calls)==2


@pytest.mark.asyncio
async def test_photo_card_uses_small_preview_but_delivers_original_photo(service):
    media = replace(item('photo'),thumbnail_url='https://cdn.storysaver.org/small.jpg')
    service.downloader.resolve.return_value=ResolveResult([media])
    result=(await service.results(URL))[0]
    assert result.thumbnail_url.endswith('/thumbnail.jpg')
    assert result.photo_url.endswith('/photo.jpg')


@pytest.mark.asyncio
async def test_muted_inline_video_recovers_existing_public_alternative_without_second_lookup(service, monkeypatch):
    muted = replace(item(),url='https://scontent.cdninstagram.com/muted.mp4',has_audio=None)
    audible = replace(item(),url='https://scontent.cdninstagram.com/audible.mp4',has_audio=None)
    service.downloader.resolve.return_value=ResolveResult([muted],audio_alternatives={1:[audible]})
    probe=MagicMock(side_effect=lambda media: media.url.endswith('/audible.mp4'))
    monkeypatch.setattr(service.downloader,'_probe_item_audio',probe)
    normal=InstagramDownloader(service.settings,transport=service.transport)
    normal.resolve=AsyncMock(side_effect=AssertionError('Public alternatives should avoid a second metadata lookup'))
    service.audio_downloader=normal
    try:
        results=await service.results(URL)
        assert results and next(iter(service.tickets.values())).item.url.endswith('/audible.mp4')
        assert probe.call_count==2
        normal.resolve.assert_not_awaited()
        service.downloader.resolve.assert_awaited_once()
        assert audible.has_audio is None
    finally:
        await normal.close()


@pytest.mark.asyncio
async def test_session_preparation_is_single_flight_and_does_not_resolve_a_post(service, monkeypatch):
    import threading
    started, release=threading.Event(), threading.Event()
    def warm():
        started.set()
        release.wait(timeout=2)
        return True
    warmup=MagicMock(side_effect=warm)
    monkeypatch.setattr(service.downloader,'warm_session',warmup)
    service.prepare()
    assert await asyncio.to_thread(started.wait,1)
    task=service.preparation_task
    service.prepare()
    assert service.preparation_task is task
    service.downloader.resolve.assert_not_awaited()
    release.set()
    await task
    service.prepare()
    assert service.preparation_task is task
    warmup.assert_called_once()


@pytest.mark.asyncio
async def test_failed_session_preparation_does_not_hide_video_results(service, monkeypatch):
    monkeypatch.setattr(service.downloader,'warm_session',MagicMock(side_effect=RuntimeError('SECRET')))
    service.prepare()
    await service.preparation_task
    assert await service.results(URL)
    assert service.preparation_after > inline.monotonic()
