"""Public inline results and bounded, short-lived Telegram media relays."""

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass, replace
import logging
import hmac
import json
import math
from pathlib import Path
import secrets
from time import monotonic, time
from urllib.parse import urlparse

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (InlineQuery, InlineQueryResultCachedPhoto, InlineQueryResultCachedVideo,
    InlineQueryResultPhoto, InlineQueryResultVideo, InlineQueryResultsButton)
from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .audio_cover import bot_audio_cover
from .config import Settings
from .downloader import InstagramDownloader, MediaItem
from .media_cache import load_cached_media
from .limits import RateLimiter
from .streaming import StreamingInputFile
from .validation import extract_urls, is_story_url, validate_instagram_url

logger = logging.getLogger(__name__)
MAX_ENTRIES = 256
MAX_LOOKUPS = 2
MAX_TRANSFERS = 2
ANSWER_TIMEOUT = 5
TICKET_TTL = 120


def public_media_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        return (parsed.scheme == 'https' and not parsed.username and not parsed.password
            and parsed.port in {None, 443}
            and any(host == domain or host.endswith('.'+domain)
                for domain in ('cdninstagram.com', 'fbcdn.net', 'cdn.storysaver.org')))
    except ValueError:
        return False


@dataclass
class Ticket:
    item: MediaItem
    expires_at: float
    remaining: int = 4


class InlineService:
    def __init__(self, settings: Settings, pool, transport=None):
        self.settings, self.pool, self.transport = settings, pool, transport
        # Sharing a logged-in downloader could expose owner-only media inline.
        public = settings.model_copy(update={'instagram_cookies_file': ''})
        self.downloader = InstagramDownloader(public, transport=transport)
        self.limiter = RateLimiter(pool, settings)
        self.inflight = {}
        self.tickets: OrderedDict[str, Ticket] = OrderedDict()
        self.pending: OrderedDict[str, tuple[float, int, str]] = OrderedDict()
        self.transfers = asyncio.Semaphore(MAX_TRANSFERS)
        self._signing_key = hmac.digest(settings.telegram_bot_token.encode(), b'mediahub:inline:relay:v1', 'sha256')

    def remember(self, user_id: int, source_url: str) -> str:
        token = secrets.token_urlsafe(18)
        self.pending[token] = (monotonic()+300, user_id, source_url)
        while len(self.pending) > MAX_ENTRIES:
            self.pending.popitem(last=False)
        return 'inline_'+token

    def pending_source(self, parameter: str, user_id: int) -> str | None:
        record = self.pending.get(parameter.removeprefix('inline_'))
        if record and record[0] > monotonic() and record[1] == user_id:
            return record[2]
        return None

    def ticket(self, item: MediaItem, *, story: bool) -> tuple[str, Ticket]:
        if not public_media_url(item.url):
            raise ValueError('Unsupported inline media origin')
        ttl = min(TICKET_TTL, self.settings.story_cache_ttl_seconds or 1) if story else TICKET_TTL
        expiry = min(time()+ttl, item.expires_at) if item.expires_at is not None else time()+ttl
        # Reuse URLs while valid so Telegram can reuse its fetched copy.
        for token, ticket in list(self.tickets.items()):
            if ticket.expires_at <= time():
                self.tickets.pop(token, None)
            elif ticket.item.url == item.url and ticket.remaining > 0:
                self.tickets.move_to_end(token)
                return token, ticket
        payload = json.dumps({'e': expiry, 'u': item.url, 'm': item.media_type, 's': item.size,
            'h': {key: value for key, value in item.headers.items() if key.lower() in {'user-agent','referer'}}},
            separators=(',', ':')).encode()
        encoded = base64.urlsafe_b64encode(payload).decode().rstrip('=')
        signature = hmac.digest(self._signing_key, encoded.encode(), 'sha256').hex()
        token = encoded+'.'+signature
        if len(token) > 8000:
            raise ValueError('Inline source URL too long')
        ticket = Ticket(replace(item, headers=dict(item.headers)), expiry)
        self.tickets[token] = ticket
        while len(self.tickets) > MAX_ENTRIES:
            self.tickets.popitem(last=False)
        return token, ticket

    def get_ticket(self, token: str) -> Ticket:
        ticket = self.tickets.get(token)
        if ticket is None:
            # Signed public-only metadata permits Telegram fetches after a
            # restart; it contains no cookies, bot token or other credentials.
            try:
                if len(token) > 8000:
                    raise ValueError
                encoded, signature = token.rsplit('.', 1)
                expected = hmac.digest(self._signing_key, encoded.encode(), 'sha256').hex()
                if not hmac.compare_digest(signature, expected):
                    raise ValueError
                data = json.loads(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)))
                expiry = float(data['e'])
                if not math.isfinite(expiry) or not time() < expiry <= time()+TICKET_TTL+1:
                    raise ValueError
                if data['m'] not in {'photo','video'} or not public_media_url(data['u']):
                    raise ValueError
                headers = {key: value for key,value in data.get('h',{}).items()
                    if key.lower() in {'user-agent','referer'} and isinstance(value,str)}
                size = data.get('s')
                if size is not None and (not isinstance(size,int) or size < 1 or size > self.settings.max_media_size_bytes):
                    raise ValueError
                item = MediaItem(data['u'], 'photo.jpg' if data['m'] == 'photo' else 'video.mp4',
                    data['m'], size=size, headers=headers, expires_at=expiry)
                ticket = Ticket(item, expiry)
                self.tickets[token] = ticket
                while len(self.tickets) > MAX_ENTRIES:
                    self.tickets.popitem(last=False)
            except (ValueError, TypeError, KeyError, AttributeError):
                raise HTTPException(404, 'Inline media expired') from None
        if ticket is None or ticket.expires_at <= time() or ticket.remaining <= 0:
            if ticket is not None and ticket.expires_at <= time():
                self.tickets.pop(token, None)
            raise HTTPException(404, 'Inline media expired')
        return ticket

    async def resolve(self, source_url: str):
        key = self.downloader._resolve_cache_key(source_url)
        task = self.inflight.get(key)
        if task is None:
            if len(self.inflight) >= MAX_LOOKUPS:
                raise TimeoutError
            task = asyncio.create_task(self.downloader.resolve(source_url, allow_story_session=False))
            self.inflight[key] = task

            def finished(done):
                if self.inflight.get(key) is done:
                    self.inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        # Keep a timed-out lookup in its bounded slot until it actually ends.
        # Another query for this URL can join it without another extraction.
        return await asyncio.shield(task)

    async def results(self, source_url: str):
        from .worker import build_caption, _story_cache_options
        story = is_story_url(source_url)
        result = await self.resolve(source_url)
        if result.partial:
            return []
        caption = await build_caption(self.pool, source_url)
        results = []
        base = self.settings.public_base_url.rstrip('/')
        for index, item in enumerate(result.items[:50], 1):
            if item.media_type not in {'photo', 'video'}:
                continue
            cache_source = item.source_url if story else source_url
            cached = None
            # Posts are checked anonymously above before their existing file_id
            # can be shared. Never read an owner's session-scoped story cache.
            if cache_source and (story or len(result.items) == 1):
                ttl = min(self.settings.story_cache_ttl_seconds, self.settings.telegram_file_cache_ttl_seconds) if story else self.settings.telegram_file_cache_ttl_seconds
                options = _story_cache_options(self.settings) if story else {}
                try:
                    async with asyncio.timeout(1):
                        cached = await load_cached_media(self.pool, cache_source, ttl, **options)
                except Exception as error:
                    logger.warning('inline_cache_read_failed error=%s', type(error).__name__)
            title = f'Instagram {"video" if item.media_type == "video" else "rasm"}'
            if len(result.items) > 1:
                title += f' • {index}/{len(result.items)}'
            common = {'id': str(index), 'caption': caption, 'parse_mode': 'HTML'}
            if cached is not None and cached.media_type == item.media_type:
                if cached.media_type == 'video':
                    results.append(InlineQueryResultCachedVideo(video_file_id=cached.file_id, title=title, **common))
                else:
                    results.append(InlineQueryResultCachedPhoto(photo_file_id=cached.file_id, title=title, **common))
                continue
            if not base or not public_media_url(item.url):
                continue
            if item.media_type == 'photo' and (not item.filename.lower().endswith(('.jpg','.jpeg')) or (item.size and item.size > 5*1024*1024)):
                continue
            if item.media_type == 'video' and not item.filename.lower().endswith(('.mp4','.m4v','.mov')):
                continue
            token, _ = self.ticket(item, story=story)
            root = f'{base}/inline/media/{token}'
            if item.media_type == 'video':
                results.append(InlineQueryResultVideo(video_url=root+'/video.mp4', mime_type='video/mp4',
                    thumbnail_url=root+'/thumbnail.jpg', title=title,
                    video_width=item.width, video_height=item.height, video_duration=item.duration, **common))
            else:
                results.append(InlineQueryResultPhoto(photo_url=root+'/photo.jpg', thumbnail_url=root+'/photo.jpg',
                    title=title, photo_width=item.width, photo_height=item.height, **common))
        return results

    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.downloader.close()
        self.inflight.clear()
        self.tickets.clear()
        self.pending.clear()


def create_inline_router(service: InlineService) -> Router:
    router = Router(name='public-inline')

    @router.inline_query()
    async def inline_query(query: InlineQuery):
        source_url = None
        parameter = 'inline_help'
        text = 'Instagram havolasini yozing'
        results = []
        try:
            urls = extract_urls(query.query)
            if len(urls) == 1 and not query.offset:
                source_url = validate_instagram_url(urls[0], allow_stories=service.settings.public_stories_enabled)
                parameter = service.remember(query.from_user.id, source_url)
                text = 'Botda yuklash'
                async with asyncio.timeout(ANSWER_TIMEOUT):
                    minute, daily = await service.limiter.allow_download(query.from_user.id)
                    if minute and daily:
                        results = await service.results(source_url)
                    else:
                        text = 'Limitga yetdingiz — botni ochish'
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.info('inline_lookup_unavailable error=%s', type(error).__name__)
        try:
            await query.answer(results, cache_time=0, is_personal=True,
                button=InlineQueryResultsButton(text=text, start_parameter=parameter), request_timeout=3)
        except TelegramAPIError as error:
            # Queries can expire while the user is typing or changing chats.
            logger.info('inline_answer_unavailable error=%s', type(error).__name__)

    return router


def add_inline_routes(app):
    @app.api_route('/inline/media/{token}/{filename}', methods=['GET','HEAD'])
    async def media(request: Request, token: str, filename: str):
        if not getattr(app.state, 'ready', False):
            raise HTTPException(503, 'Starting')
        service: InlineService = app.state.inline_service
        ticket = service.get_ticket(token)
        headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
        if filename == 'thumbnail.jpg':
            cover = await bot_audio_cover(app.state.bot)
            content = cover or Path(__file__).with_name('assets').joinpath('inline-preview.jpg').read_bytes()
            return Response(content=content, media_type='image/jpeg', headers=headers)
        expected = 'photo.jpg' if ticket.item.media_type == 'photo' else 'video.mp4'
        if filename != expected:
            raise HTTPException(404)
        content_type = 'image/jpeg' if ticket.item.media_type == 'photo' else 'video/mp4'
        if request.method == 'HEAD':
            response = Response(media_type=content_type, headers=headers)
            if ticket.item.size:
                response.headers['Content-Length'] = str(ticket.item.size)
            else:
                del response.headers['Content-Length']
            return response
        if service.transfers.locked():
            raise HTTPException(503, 'Inline transfers busy')
        await service.transfers.acquire()
        ticket.remaining -= 1
        limits = service.settings.model_copy(update={'max_media_size_mb': 5}) if ticket.item.media_type == 'photo' else service.settings
        # The shared transport is owned by the webhook lifespan. Redirects are
        # disabled here so a public relay cannot follow a CDN into another host.
        source = StreamingInputFile(ticket.item, limits, service.transport.client, follow_redirects=False)
        reader = source.read(app.state.bot)
        closed = False

        async def close_transfer():
            nonlocal closed
            if not closed:
                closed = True
                try:
                    await reader.aclose()
                finally:
                    service.transfers.release()

        try:
            async with asyncio.timeout(15):
                first = await anext(reader)
            if ticket.item.media_type == 'photo' and not first.startswith(b'\xff\xd8'):
                raise ValueError('Not a JPEG')
        except BaseException as error:
            await close_transfer()
            if isinstance(error, asyncio.CancelledError):
                raise
            raise HTTPException(502, 'Inline media unavailable') from None

        async def relay():
            try:
                async with asyncio.timeout(service.settings.upload_timeout_seconds):
                    yield first
                    async for chunk in reader:
                        yield chunk
            finally:
                await close_transfer()

        return StreamingResponse(relay(), media_type=content_type, headers=headers,
            background=BackgroundTask(close_transfer))
