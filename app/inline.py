"""Public inline results and bounded, short-lived Telegram media relays."""

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass, replace
import logging
import hmac
import hashlib
import json
import math
import re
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

from .config import Settings
from .downloader import InstagramDownloader, MediaItem
from .errors import AudioUnavailable, InvalidInstagramUrl
from .media_cache import load_cached_media
from .limits import RateLimiter
from .streaming import StreamingInputFile
from .validation import STORY_PATH, extract_urls, is_story_url, validate_instagram_url

logger = logging.getLogger(__name__)
MAX_ENTRIES = 256
MAX_LOOKUPS = 2
MAX_TRANSFERS = 2
MAX_QUERY_TASKS = 32
QUERY_DEBOUNCE = 0.15
ANSWER_TIMEOUT = 8
TICKET_TTL = 120
FETCH_BUDGET = 16
MAX_PREVIEW_BYTES = 512 * 1024
MAX_PREVIEW_CACHE_BYTES = 4 * 1024 * 1024
PERSONAL_CACHE_SECONDS = 25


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
    remaining: int = FETCH_BUDGET


class InlineService:
    def __init__(self, settings: Settings, pool, transport=None, *, downloader=None):
        self.settings, self.pool, self.transport = settings, pool, transport
        # Sharing a logged-in downloader could expose owner-only media inline.
        public = settings.model_copy(update={'instagram_cookies_file': ''})
        self.downloader = InstagramDownloader(public, transport=transport, metadata_only=True)
        # This provider never uses Instagram cookies, even on the regular
        # downloader. Share its public metadata cache instead of re-querying
        # the provider when switching between private and group chats.
        self._shared_stories = isinstance(downloader, InstagramDownloader) and downloader.public_stories is not None
        if self._shared_stories:
            self.downloader.public_stories = downloader.public_stories
        self.audio_downloader = downloader if isinstance(downloader, InstagramDownloader) else None
        self._strict_public_downloader = None
        self.preparation_task = None
        self.preparation_after = 0
        self.limiter = RateLimiter(pool, settings)
        self.inflight = {}
        self.tickets: OrderedDict[str, Ticket] = OrderedDict()
        self.pending: OrderedDict[str, tuple[float, int, str]] = OrderedDict()
        self.transfers = asyncio.Semaphore(MAX_TRANSFERS)
        self.query_tasks = {}
        self.query_ids = OrderedDict()
        self.admissions = OrderedDict()
        self.admission_tasks = set()
        self.previews = OrderedDict()
        self.preview_tasks = {}
        self.preview_warmers = set()
        self.preview_failures = OrderedDict()
        self.audio_proofs = OrderedDict()
        self.verified_audio = OrderedDict()
        self.verified_audio_items = 0
        self.preview_bytes = 0
        self.preview_slots = asyncio.Semaphore(2)
        self._signing_key = hmac.digest(settings.telegram_bot_token.encode(), b'mediahub:inline:relay:v1', 'sha256')

    def submit(self, dispatcher, bot, update) -> bool:
        """Inline queries expire quickly; only process each user's latest text.

        Ordinary messages retain their durable inbox and ordering. A slow
        previous query must not delay the result for newly pasted text.
        """
        user_id = update.inline_query.from_user.id
        if self.query_ids.get(user_id, -1) >= update.update_id:
            return True
        previous = self.query_tasks.get(user_id)
        if previous is None and len(self.query_tasks) >= MAX_QUERY_TASKS:
            return False
        self.query_ids[user_id] = update.update_id
        self.query_ids.move_to_end(user_id)
        while len(self.query_ids) > MAX_ENTRIES:
            self.query_ids.popitem(last=False)
        if previous:
            previous.cancel()

        async def dispatch():
            try:
                # A complete pasted link needs no typing delay. Keep the
                # debounce for unfinished text, and yield once for coalescing.
                urls = extract_urls(update.inline_query.query)
                complete = False
                if len(urls) == 1:
                    try:
                        url = validate_instagram_url(urls[0], allow_stories=self.settings.public_stories_enabled)
                        complete = urlparse(url).path.endswith('/')
                    except InvalidInstagramUrl:
                        pass
                await asyncio.sleep(0 if complete else QUERY_DEBOUNCE)
                await dispatcher.feed_update(bot, update)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning('inline_dispatch_failed error=%s', type(error).__name__)

        task = asyncio.create_task(dispatch(), name='inline-query')
        self.query_tasks[user_id] = task

        def finished(done):
            if self.query_tasks.get(user_id) is done:
                self.query_tasks.pop(user_id, None)

        task.add_done_callback(finished)
        return True

    async def allow_query(self, user_id, source_url):
        # Typing, switching chats and retrying one link should charge once.
        key = (user_id, self.downloader._resolve_cache_key(source_url))
        record = self.admissions.get(key)
        if record is None or (record[0] <= monotonic() and record[1].done()):
            if len(self.admission_tasks) >= MAX_QUERY_TASKS:
                raise TimeoutError
            task = asyncio.create_task(self.limiter.allow_download(user_id))
            self.admission_tasks.add(task)
            record = (monotonic()+60, task)
            self.admissions[key] = record

            def finished(done):
                self.admission_tasks.discard(done)
                if done.cancelled() or done.exception() is not None:
                    if self.admissions.get(key) is record:
                        self.admissions.pop(key, None)
                elif not all(done.result()) and self.admissions.get(key) is record:
                    self.admissions[key] = (monotonic()+3, done)

            task.add_done_callback(finished)
            while len(self.admissions) > MAX_ENTRIES:
                self.admissions.popitem(last=False)
        self.admissions.move_to_end(key)
        return await asyncio.shield(record[1])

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
            elif (ticket.item.url == item.url and ticket.item.thumbnail_url == item.thumbnail_url
                  and ticket.remaining > 0 and ticket.expires_at-time() >= min(ttl/2, 15)):
                self.tickets.move_to_end(token)
                return token, ticket
        preview = item.thumbnail_url if isinstance(item.thumbnail_url, str) and public_media_url(item.thumbnail_url) else None
        payload = json.dumps({'e': expiry, 'u': item.url, 'm': item.media_type, 's': item.size, 'p': preview,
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
                preview = data.get('p')
                if preview is not None and not public_media_url(preview):
                    raise ValueError
                headers = {key: value for key,value in data.get('h',{}).items()
                    if key.lower() in {'user-agent','referer'} and isinstance(value,str)}
                size = data.get('s')
                if size is not None and (not isinstance(size,int) or size < 1 or size > self.settings.max_media_size_bytes):
                    raise ValueError
                item = MediaItem(data['u'], 'photo.jpg' if data['m'] == 'photo' else 'video.mp4',
                    data['m'], size=size, headers=headers, expires_at=expiry, thumbnail_url=preview)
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

    async def preview(self, ticket):
        url = ticket.item.thumbnail_url
        if not isinstance(url, str) or not public_media_url(url):
            return None
        cached = self.previews.get(url)
        if cached and cached[0] > time():
            self.previews.move_to_end(url)
            return cached[1]
        if self.preview_failures.get(url, 0) > monotonic():
            return None
        task = self.preview_tasks.get(url)
        if task is None:
            if len(self.preview_tasks) >= 4:
                return None
            task = asyncio.create_task(self._fetch_preview(ticket), name='inline-preview')
            self.preview_tasks[url] = task

            def finished(done):
                if self.preview_tasks.get(url) is done:
                    self.preview_tasks.pop(url, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        # Telegram's HEAD/GET and prefetch all share one origin request. A
        # superseded query must not cancel a cover already needed by Telegram.
        return await asyncio.shield(task)

    def warm_preview(self, item, *, story):
        if (self.transport is None or not isinstance(item.thumbnail_url, str)
                or not public_media_url(item.thumbnail_url) or not public_media_url(item.url)
                or len(self.preview_warmers) >= 4):
            return
        _, ticket = self.ticket(item, story=story)
        # preview() itself owns and bounds the fetch. Track the short launcher
        # too, so shutdown cannot leave an unobserved task behind.
        task = asyncio.create_task(self.preview(ticket), name='inline-preview-warm')
        self.preview_warmers.add(task)

        def finished(done):
            self.preview_warmers.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)

    async def _fetch_preview(self, ticket):
        url = ticket.item.thumbnail_url
        started = monotonic()
        try:
            async with asyncio.timeout(4):
                async with self.preview_slots:
                    # Another Telegram request may have filled it while waiting.
                    cached = self.previews.get(url)
                    if cached and cached[0] > time():
                        return cached[1]
                    content = bytearray()
                    async with self.transport.client.stream('GET', url,
                        headers=ticket.item.headers, follow_redirects=False) as response:
                        response.raise_for_status()
                        advertised = response.headers.get('content-length', '')
                        if advertised.isascii() and advertised.isdecimal() and int(advertised) > MAX_PREVIEW_BYTES:
                            raise ValueError('Preview too large')
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if len(content)+len(chunk) > MAX_PREVIEW_BYTES:
                                raise ValueError('Preview too large')
                            content.extend(chunk)
                    if not content.startswith(b'\xff\xd8'):
                        raise ValueError('Not a JPEG preview')
                    body = bytes(content)
                    if ticket.expires_at <= time():
                        return None
                    previous = self.previews.pop(url, None)
                    if previous:
                        self.preview_bytes -= len(previous[1])
                    self.previews[url] = (ticket.expires_at, body)
                    self.preview_bytes += len(body)
                    while self.preview_bytes > MAX_PREVIEW_CACHE_BYTES or len(self.previews) > MAX_ENTRIES:
                        _, expired = self.previews.popitem(last=False)
                        self.preview_bytes -= len(expired[1])
                    logger.info('inline_preview_ready elapsed_ms=%.0f bytes=%s', (monotonic()-started)*1000, len(body))
                    return body
        except Exception as error:
            self.preview_failures[url] = monotonic()+1
            self.preview_failures.move_to_end(url)
            while len(self.preview_failures) > MAX_ENTRIES:
                self.preview_failures.popitem(last=False)
            logger.info('inline_preview_unavailable error=%s', type(error).__name__)
            return None

    def prepare(self):
        if monotonic() < self.preparation_after or (self.preparation_task and not self.preparation_task.done()):
            return

        async def warm():
            started = monotonic()
            try:
                await self.lookup('session-warmup', lambda: asyncio.to_thread(self.downloader.warm_session))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.preparation_after = monotonic()+5
                logger.info('inline_session_prepare_unavailable error=%s', type(error).__name__)
            else:
                self.preparation_after = monotonic()+300
                logger.info('inline_session_prepared elapsed_ms=%.0f', (monotonic()-started)*1000)

        self.preparation_task = asyncio.create_task(warm(), name='inline-session-prepare')

    async def resolve(self, source_url: str, *, public_audio=False):
        if not public_audio and self.preparation_task and not self.preparation_task.done():
            try:
                # An empty @bot query often arrives before the pasted URL.
                # Join its setup briefly without waiting on a stalled warmup.
                async with asyncio.timeout(0.25):
                    await asyncio.shield(self.preparation_task)
            except TimeoutError:
                pass
        key = self.downloader._resolve_cache_key(source_url)
        downloader = self.downloader
        if public_audio:
            if self.audio_proofs.get(key, 0) <= monotonic():
                raise ValueError('Public metadata proof is required for audio recovery')
            cached = self.verified_audio.get(key)
            if cached and cached[0] > monotonic():
                self.verified_audio.move_to_end(key)
                return self.downloader._clone_result(cached[1])
            if self.audio_downloader is None and self._strict_public_downloader is None:
                public = self.settings.model_copy(update={'instagram_cookies_file': ''})
                self._strict_public_downloader = InstagramDownloader(public, transport=self.transport)
                self._strict_public_downloader.public_stories = self.downloader.public_stories
            downloader = self.audio_downloader or self._strict_public_downloader
            key = 'public-audio:'+key
        result = await self.lookup(key, lambda: downloader.resolve(source_url, allow_story_session=False))
        if public_audio:
            self.remember_audio(source_url, result)
        return result

    def remember_audio(self, source_url, result):
        key = self.downloader._resolve_cache_key(source_url)
        expiry = self.audio_proofs.get(key, 0)
        story_expiries = [item.expires_at for item in result.items if item.expires_at is not None]
        if story_expiries:
            expiry = min(expiry, monotonic()+min(story_expiries)-time())
        if expiry <= monotonic() or result.partial:
            return
        previous = self.verified_audio.pop(key, None)
        if previous:
            self.verified_audio_items -= len(previous[1].items)
        result = self.downloader._clone_result(result)
        result.items = result.items[:50]
        self.verified_audio[key] = (expiry, result)
        self.verified_audio_items += len(result.items)
        while self.verified_audio_items > MAX_ENTRIES:
            _, removed = self.verified_audio.popitem(last=False)
            self.verified_audio_items -= len(removed[1].items)

    async def lookup(self, key, start):
        task = self.inflight.get(key)
        if task is None:
            if len(self.inflight) >= MAX_LOOKUPS:
                raise TimeoutError
            task = asyncio.create_task(start())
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

    async def probe_selected_audio(self, source_url, result):
        def probe():
            started = monotonic()
            items = [replace(item, headers=dict(item.headers)) for item in result.items]
            recovered = 0
            for index, item in enumerate(items, 1):
                if item.media_type == 'video' and item.has_audio is not True:
                    item.has_audio = self.downloader._probe_item_audio(item)
                    if item.has_audio is False:
                        replacement = None
                        for candidate in result.audio_alternatives.get(index, []):
                            candidate = replace(candidate, headers=dict(candidate.headers))
                            candidate.has_audio = self.downloader._probe_item_audio(candidate)
                            if candidate.has_audio is True:
                                replacement = candidate
                                break
                        if replacement is None:
                            logger.info('inline_audio_check elapsed_ms=%.0f recovered=%s needs_recovery=true',
                                (monotonic()-started)*1000, recovered)
                            return None
                        items[index-1] = replacement
                        recovered += 1
            logger.info('inline_audio_check elapsed_ms=%.0f recovered=%s needs_recovery=false',
                (monotonic()-started)*1000, recovered)
            return replace(result, items=items, audio_alternatives={})

        key = 'audio-probe:'+self.downloader._resolve_cache_key(source_url)
        checked = await self.lookup(key, lambda: asyncio.to_thread(probe))
        if checked is not None:
            self.remember_audio(source_url, checked)
        return checked

    def answer_cache_time(self, source_url, results):
        if not source_url or not results or is_story_url(source_url):
            return 0
        key = self.downloader._resolve_cache_key(source_url)
        ttl = int(min(PERSONAL_CACHE_SECONDS, self.audio_proofs.get(key, 0)-monotonic()))
        return max(0, ttl)

    @staticmethod
    def result_id(source_url, index, media_type):
        return hashlib.sha256(f'{InstagramDownloader._resolve_cache_key(source_url)}:{index}:{media_type}'.encode()).hexdigest()[:32]

    @staticmethod
    def cached_result(cached, source_url, index, caption, title):
        common = {'id': InlineService.result_id(source_url, index, cached.media_type), 'caption': caption, 'parse_mode': 'HTML'}
        if cached.media_type == 'video':
            return InlineQueryResultCachedVideo(video_file_id=cached.file_id, title=title, **common)
        if cached.media_type == 'photo':
            return InlineQueryResultCachedPhoto(photo_file_id=cached.file_id, title=title, **common)
        return None

    async def read_cache(self, source_url, story):
        from .worker import _story_cache_options
        ttl = min(self.settings.story_cache_ttl_seconds, self.settings.telegram_file_cache_ttl_seconds) if story else self.settings.telegram_file_cache_ttl_seconds
        options = _story_cache_options(self.settings) if story else {}
        try:
            async with asyncio.timeout(1):
                return await load_cached_media(self.pool, source_url, ttl, **options)
        except Exception as error:
            logger.warning('inline_cache_read_failed error=%s', type(error).__name__)
            return None

    async def results(self, source_url: str):
        from .worker import build_caption
        story = is_story_url(source_url)
        story_match = STORY_PATH.fullmatch(urlparse(source_url).path) if story else None
        # Exact public story file_ids were already anonymously resolved and
        # carry both their actual expiry and the short public scope TTL. A
        # second provider request can fail even while "Botda yuklash" works.
        # Never apply this shortcut to a session scope or a changing profile.
        checked_public_story = bool(story_match and story_match.group(2) and self.settings.public_stories_enabled)
        if checked_public_story:
            cached = await self.read_cache(source_url, True)
            if cached is not None and cached.media_type in {'photo', 'video'}:
                caption = await build_caption(self.pool, source_url)
                title = f'Instagram {"video" if cached.media_type == "video" else "rasm"}'
                logger.info('inline_public_story_cache_hit')
                return [self.cached_result(cached, source_url, 1, caption, title)]
        key = self.downloader._resolve_cache_key(source_url)
        public_audio = self.audio_proofs.get(key, 0) > monotonic()
        if public_audio:
            cached = await self.read_cache(source_url, story)
            if cached is not None and cached.media_type == 'video':
                caption = await build_caption(self.pool, source_url)
                return [self.cached_result(cached, source_url, 1, caption, 'Instagram video')]
        try:
            result = await self.resolve(source_url, public_audio=public_audio and self.audio_downloader is not None)
        except AudioUnavailable:
            # The cookie-less downloader already resolved this public post's
            # metadata. Rejecting its muted rendition must not hide a known
            # good, previously audio-checked Telegram video of the same post.
            cached = await self.read_cache(source_url, story) if not checked_public_story else None
            # Keep this public-metadata proof as briefly as ordinary resolved
            # metadata. Cache hits never extend the proof's original lifetime.
            ttl = max(0, min(30, self.downloader._resolve_cache_ttl))
            if not public_audio:
                self.audio_proofs[key] = monotonic()+ttl
                self.audio_proofs.move_to_end(key)
                while len(self.audio_proofs) > MAX_ENTRIES:
                    self.audio_proofs.popitem(last=False)
            if cached is not None and cached.media_type == 'video':
                caption = await build_caption(self.pool, source_url)
                logger.info('inline_cached_audio_recovered')
                return [self.cached_result(cached, source_url, 1, caption, 'Instagram video')]
            if self.audio_downloader is None:
                raise
            # Same public URL, same audio checks as ordinary downloads. Only
            # this typed public-metadata success may use the regular resolver;
            # login/private failures never reach this path.
            result = await self.resolve(source_url, public_audio=True)
        if result.partial:
            return []
        # Metadata resolution proves this URL is public without probing a
        # potentially muted CDN rendition. Prefer the existing audible file
        # before running any expensive audio recovery.
        if not public_audio:
            cached_metadata = self.downloader._resolve_cache.get(key)
            verified_at = cached_metadata[0] if cached_metadata else monotonic()
            ttl = max(1, min(30, self.downloader._resolve_cache_ttl))
            self.audio_proofs[key] = verified_at+ttl
            self.audio_proofs.move_to_end(key)
            while len(self.audio_proofs) > MAX_ENTRIES:
                self.audio_proofs.popitem(last=False)
        cached_items = {}
        for index, item in enumerate(result.items[:50], 1):
            cache_source = item.source_url if story else source_url
            if cache_source and (story or len(result.items) == 1):
                if not (checked_public_story and self.downloader._resolve_cache_key(cache_source) == key):
                    cached_items[index] = await self.read_cache(cache_source, story)
        for index, item in enumerate(result.items[:2], 1):
            if cached_items.get(index) is None:
                self.warm_preview(item, story=story)
        if any(item.media_type == 'video' and item.has_audio is not True
               and (cached_items.get(index) is None or cached_items[index].media_type != 'video')
               for index, item in enumerate(result.items[:50], 1)):
            # Most fresh MP4s already have sound. Probe that selected file
            # before fetching the same Instagram metadata a second time.
            result = await self.probe_selected_audio(source_url, result) or await self.resolve(source_url, public_audio=True)
            if result.partial:
                return []
        caption = await build_caption(self.pool, source_url)
        results = []
        base = self.settings.public_base_url.rstrip('/')
        for index, item in enumerate(result.items[:50], 1):
            if item.media_type not in {'photo', 'video'}:
                continue
            cached = cached_items.get(index)
            title = f'Instagram {"video" if item.media_type == "video" else "rasm"}'
            if len(result.items) > 1:
                title += f' • {index}/{len(result.items)}'
            identity = self.result_id(source_url, index, item.media_type)
            common = {'id': identity, 'caption': caption, 'parse_mode': 'HTML'}
            if cached is not None and cached.media_type == item.media_type:
                results.append(self.cached_result(cached, source_url, index, caption, title))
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
                results.append(InlineQueryResultPhoto(photo_url=root+'/photo.jpg',
                    thumbnail_url=root+('/thumbnail.jpg' if item.thumbnail_url else '/photo.jpg'),
                    title=title, photo_width=item.width, photo_height=item.height, **common))
        return results

    async def close(self):
        tasks = (list(self.query_tasks.values()) + list(self.admission_tasks) + list(self.inflight.values())
                 + list(self.preview_tasks.values()) + list(self.preview_warmers))
        if self.preparation_task:
            tasks.append(self.preparation_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._strict_public_downloader is not None:
            self._strict_public_downloader.public_stories = None
            await self._strict_public_downloader.close()
        if self._shared_stories:
            self.downloader.public_stories = None  # Its original downloader owns shutdown.
        await self.downloader.close()
        self.inflight.clear()
        self.tickets.clear()
        self.pending.clear()
        self.query_tasks.clear()
        self.query_ids.clear()
        self.admissions.clear()
        self.admission_tasks.clear()
        self.previews.clear()
        self.preview_tasks.clear()
        self.preview_warmers.clear()
        self.preview_failures.clear()
        self.audio_proofs.clear()
        self.verified_audio.clear()
        self.verified_audio_items = 0
        self.preview_bytes = 0


def create_inline_router(service: InlineService) -> Router:
    router = Router(name='public-inline')

    @router.inline_query()
    async def inline_query(query: InlineQuery):
        started = monotonic()
        source_url = None
        parameter = 'inline_help'
        text = 'Instagram havolasini yozing'
        results = []
        try:
            if not query.query.strip():
                service.prepare()
            urls = extract_urls(query.query)
            if len(urls) == 1 and not query.offset:
                source_url = validate_instagram_url(urls[0], allow_stories=service.settings.public_stories_enabled)
                parameter = service.remember(query.from_user.id, source_url)
                text = 'Botda yuklash'
                async with asyncio.timeout(ANSWER_TIMEOUT):
                    minute, daily = await service.allow_query(query.from_user.id, source_url)
                    if minute and daily:
                        results = await service.results(source_url)
                    else:
                        text = 'Limitga yetdingiz — botni ochish'
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if isinstance(error, TimeoutError):
                text = 'Hali tayyorlanmoqda — botda yuklash'
            logger.info('inline_lookup_unavailable error=%s chat_type=%s', type(error).__name__, query.chat_type)
        try:
            await query.answer(results, cache_time=service.answer_cache_time(source_url, results), is_personal=True,
                button=InlineQueryResultsButton(text=text, start_parameter=parameter), request_timeout=3)
            logger.info('inline_answered results=%s elapsed_ms=%.0f chat_type=%s', len(results), (monotonic()-started)*1000, query.chat_type)
        except TelegramAPIError as error:
            # Queries can expire while the user is typing or changing chats.
            reason = re.sub(r'https?://[^\s<>]+', '[url hidden]', error.message)[:180]
            logger.info('inline_answer_unavailable error=%s chat_type=%s reason=%r', type(error).__name__, query.chat_type, reason)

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
            if request.method == 'HEAD':
                response = Response(media_type='image/jpeg', headers=headers)
                del response.headers['Content-Length']
                return response
            cover = await service.preview(ticket)
            content = cover or Path(__file__).with_name('assets').joinpath('inline-preview.jpg').read_bytes()
            if cover:
                headers['Cache-Control'] = f'private, max-age={max(0, int(ticket.expires_at-time()))}'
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
        try:
            async with asyncio.timeout(5):
                await service.transfers.acquire()
        except TimeoutError:
            raise HTTPException(503, 'Inline transfers busy', headers={'Retry-After': '1'}) from None
        if ticket.expires_at <= time() or ticket.remaining <= 0:
            service.transfers.release()
            raise HTTPException(404, 'Inline media expired')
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
