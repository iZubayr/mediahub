import asyncio
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from html import unescape
import logging
import math
from pathlib import Path
import re
import time
from threading import Lock
from time import monotonic, perf_counter
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import instaloader
from yt_dlp import YoutubeDL
from yt_dlp.extractor.instagram import InstagramIE
from yt_dlp.utils import DownloadError

from .config import Settings
from .errors import (
    AudioUnavailable,
    AuthenticationRequired,
    MediaNotFound,
    MediaTooLarge,
    PrivateMedia,
    UnsupportedMedia,
)
from .instagram_session import require_story_session
from .mp4_audio import probe_mp4_audio
from .story_extractor import InstagramStoryMediaIE
from .public_stories import PublicStories
from .public_audio_recovery import recover_video_url
from .http_tls import http_ssl_context
from .validation import ALLOWED_HOSTS, STORY_PATH, is_story_url


logger = logging.getLogger(__name__)
VIDEO_EXTENSIONS = {"mp4", "m4v", "mov", "webm", "mkv", "avi"}
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "gif"}
SAFE_FILENAME = re.compile(r"[^a-zA-Z0-9._-]+")
META_TAG_PATTERN = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
META_PROPERTY_PATTERN = re.compile(
    r"(?:property|name)\s*=\s*([\"'])(.*?)\1",
    re.IGNORECASE | re.DOTALL,
)
META_CONTENT_PATTERN = re.compile(
    r"content\s*=\s*([\"'])(.*?)\1",
    re.IGNORECASE | re.DOTALL,
)

# yt-dlp signals "this post has no video stream" (i.e. it's an image or
# carousel post) with different message wording depending on version and
# code path. Both are observed in production logs. Any message matching one
# of these triggers the instaloader/Open Graph fallback chain instead of
# surfacing a raw yt-dlp error.
NO_VIDEO_ERROR_MARKERS = (
    "there is no video in this post",
    "no video formats found",
)

# Instagram sometimes refuses yt-dlp's specific anonymous request with an
# empty response for a post that IS genuinely public (confirmed working in
# a logged-in browser) — this is Instagram's anti-bot system being
# selective, not a real "login required" wall. Since instaloader and the
# Open Graph scrape use different request mechanisms (different endpoints,
# headers, and request shape), either can succeed where yt-dlp's request
# was refused, so this also routes into the same fallback chain rather than
# failing immediately.
EMPTY_RESPONSE_ERROR_MARKERS = (
    "instagram sent an empty media response",
)

# A media API refusal does not establish that an owner session is invalid.
# Public posts never receive that session; try independent anonymous paths.
MEDIA_API_ERROR_MARKERS = (
    "video info extraction failed: http error 400",
)

# Keeps a transient Instagram refusal from occupying an AlwaysData worker slot
# for several seconds before the independent fallbacks get a chance to run.
EMPTY_RESPONSE_RETRY_DELAY_SECONDS = 0.5
DEFAULT_RESOLVE_CACHE_TTL_SECONDS = 30.0
RESOLVE_CACHE_MAX_ENTRIES = 128


class _SafeExtractorLogger:
    """Library diagnostics may contain cookie values or signed media URLs."""

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        logger.warning("instagram_extractor_warning backend=ytdlp")

    def error(self, message: str) -> None:
        logger.warning("instagram_extractor_error backend=ytdlp")


def _instaloader_error(message: str, repeat_at_end: bool = True) -> None:
    logger.warning("instagram_extractor_warning backend=instaloader")


def _optional_thumbnail(media, attribute):
    try:
        value = getattr(media, attribute, None)
        return value if isinstance(value, str) else None
    except Exception:
        # Instaloader properties can fetch metadata lazily. A failed preview
        # must not turn an otherwise usable video into a failed download.
        return None


@dataclass(slots=True)
class MediaItem:
    url: str
    filename: str
    media_type: str
    size: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    has_audio: bool | None = None
    source_url: str | None = None
    expires_at: float | None = None
    thumbnail_url: str | None = None


@dataclass(slots=True)
class ResolveResult:
    items: list[MediaItem]
    partial: bool = False
    """True when only a single image could be recovered for a URL pattern
    that supports multiple images (carousel), meaning some images may be
    missing. False for reels/videos/single-image posts, where one item is
    the complete, expected result."""
    audio_alternatives: dict[int, list[MediaItem]] = field(default_factory=dict)


class InstagramDownloader:
    def __init__(self, settings: Settings, *, transport=None, metadata_only=False) -> None:
        self.settings = settings
        self.metadata_only = metadata_only
        self.transport = transport
        self.public_stories = PublicStories(transport, cache_ttl=settings.story_cache_ttl_seconds) if settings.public_stories_enabled else None
        configured_cookie_file = getattr(settings, "instagram_cookies_file", "")
        self._cookie_file = (
            configured_cookie_file.strip()
            if (getattr(settings, "instagram_story_cookies_enabled", False) is True
                and isinstance(configured_cookie_file, str))
            else ""
        )
        if self._cookie_file:
            # Validate only when an explicitly enabled admin story uses it.
            # Missing or expired story credentials must not block public media.
            self._cookie_file = str(Path(self._cookie_file).expanduser())
            logger.warning("instagram_story_cookie_auth_enabled")

        # Instagram CDN URLs are signed and eventually expire, so this is a
        # deliberately short, process-local cache rather than durable state.
        # It mainly helps when the same public Reel is submitted repeatedly
        # within a burst. Concurrent identical requests also share one live
        # extraction (single-flight), which avoids multiplying Instagram
        # requests while all media workers are busy with the same URL.
        configured_ttl = getattr(
            settings,
            "instagram_resolve_cache_ttl_seconds",
            DEFAULT_RESOLVE_CACHE_TTL_SECONDS,
        )
        self._resolve_cache_ttl = (
            float(configured_ttl)
            if isinstance(configured_ttl, (int, float))
            else DEFAULT_RESOLVE_CACHE_TTL_SECONDS
        )
        self._resolve_cache: OrderedDict[str, tuple[float, ResolveResult]] = OrderedDict()
        self._resolve_inflight: dict[str, asyncio.Task[ResolveResult]] = {}
        self._metadata_sessions = []
        self._metadata_session_lock = Lock()
        self._metadata_sessions_closed = False

    async def resolve(self, source_url: str, *, allow_story_session: bool = True) -> ResolveResult:
        story = is_story_url(source_url)
        if story and self.public_stories is None and not allow_story_session:
            raise AuthenticationRequired("Public story uchun akkauntsiz olish xizmati yoqilmagan.")
        if story and self.public_stories is None and not self._cookie_file:
            raise AuthenticationRequired("Public story olish xizmati yoqilmagan.")
        ttl = min(self._resolve_cache_ttl, self.settings.story_cache_ttl_seconds) if story else self._resolve_cache_ttl
        cache_key = self._resolve_cache_key(source_url)
        if cache_key is None or ttl <= 0:
            return await self._resolve_source(source_url)

        now = monotonic()
        cached = self._resolve_cache.get(cache_key)
        if cached is not None:
            cached_at, result = cached
            age = now - cached_at
            if age < ttl and not any(item.expires_at is not None and item.expires_at <= time.time() for item in result.items):
                self._resolve_cache.move_to_end(cache_key)
                logger.info(
                    "media_resolve_cache_hit age_ms=%.0f",
                    age * 1000,
                )
                return self._clone_result(result)
            self._resolve_cache.pop(cache_key, None)

        task = self._resolve_inflight.get(cache_key)
        if task is None:
            task = asyncio.create_task(self._resolve_and_cache(cache_key, source_url))
            self._resolve_inflight[cache_key] = task

            def _finished(completed: asyncio.Task[ResolveResult]) -> None:
                if self._resolve_inflight.get(cache_key) is completed:
                    self._resolve_inflight.pop(cache_key, None)
                # Retrieve an exception even if every waiter was cancelled,
                # avoiding an unhandled-task warning. Awaiting callers still
                # receive the same exception normally.
                if not completed.cancelled():
                    completed.exception()

            task.add_done_callback(_finished)
        else:
            logger.info("media_resolve_singleflight_join")

        # A cancelled webhook/job must not cancel the shared extraction for
        # another waiter. The underlying asyncio.to_thread call cannot be
        # force-stopped safely anyway; each network stage has its own bound.
        result = await asyncio.shield(task)
        return self._clone_result(result)

    async def _resolve_and_cache(self, cache_key: str, source_url: str) -> ResolveResult:
        result = await self._resolve_source(source_url)
        # Capture the completion time in the shared task. A delayed waiter must
        # never extend the lifetime of an old result/CDN URL when it resumes.
        if not result.partial:
            self._resolve_cache[cache_key] = (monotonic(), self._clone_result(result))
            self._resolve_cache.move_to_end(cache_key)
            while len(self._resolve_cache) > RESOLVE_CACHE_MAX_ENTRIES:
                self._resolve_cache.popitem(last=False)
        return result

    async def _resolve_source(self, source_url: str) -> ResolveResult:
        if is_story_url(source_url) and self.public_stories is not None:
            info = await self.public_stories.resolve(source_url)
            result = await self._resolve_result(source_url, info, False)
        else:
            result = await self._resolve_uncached(source_url)
        return result

    async def _resolve_uncached(self, source_url: str) -> ResolveResult:
        try:
            info, partial = await asyncio.to_thread(self._extract_info, source_url)
        except DownloadError as exc:
            raise self._map_download_error(exc) from None

        return await self._resolve_result(source_url, info, partial)

    async def _resolve_result(self, source_url: str, info: dict[str, Any], partial: bool) -> ResolveResult:

        if not isinstance(info, dict):
            raise MediaNotFound("Media ma’lumotlari topilmadi.")

        if "entries" in info:
            entries = list(info.get("entries") or [])
            raw_entries = [entry for entry in entries if entry]
            # yt-dlp can retain unavailable slides as None. Dropping them
            # would mark an incomplete album successful, cache it, and allow
            # deletion of the user's input despite missing media.
            if raw_entries and any(not isinstance(entry, dict) or not entry for entry in entries):
                raise UnsupportedMedia(
                    "Postdagi ayrim media ma’lumotlari olinmadi. To‘liq yuklash uchun keyinroq qayta urinib ko‘ring."
                )
        else:
            raw_entries = [info]

        recovered = 0
        for entry in raw_entries:
            if entry and not entry.get("formats") and not entry.get("url"):
                thumbnails = entry.get("thumbnails") or []
                if thumbnails:
                    # yt-dlp orders thumbnails smallest-to-largest for this
                    # extractor (see _extract_product_media's
                    # `reversed(...)` call); the last one is highest-res.
                    entry["url"] = thumbnails[-1]["url"]
                    entry["ext"] = "jpg"
                    entry["vcodec"] = "none"
                    recovered += 1
        if recovered:
            logger.info(
                "media_recovered_from_thumbnails count=%s", recovered
            )

        from .streaming import active_relay
        relay = active_relay.get()
        prepared = None
        if (relay and not self.metadata_only and not partial and len(raw_entries) == 1
                and not is_story_url(source_url)):
            candidate = self._to_media_item(raw_entries[0], index=1)
            if await relay.prepare(candidate):
                candidate.has_audio = True
                prepared = candidate
        if prepared is not None:
            items = [prepared]
        elif self.metadata_only:
            # Inline verifies public visibility before reading a known good
            # Telegram file_id. CDN audio probes must not block that lookup.
            items = [self._to_media_item(entry, index=index) for index, entry in enumerate(raw_entries, 1)]
        else:
            items = await asyncio.to_thread(self._audio_checked_items, source_url, raw_entries)
        if is_story_url(source_url):
            match = STORY_PATH.fullmatch(urlparse(source_url).path)
            for entry, item in zip(raw_entries, items):
                identifier = str(entry.get("story_id") or entry.get("id", "")).split("_")[0]
                if match and identifier.isascii() and identifier.isdecimal():
                    item.source_url = f"https://www.instagram.com/stories/{match.group(1).lower()}/{identifier}/"
                timestamp = entry.get("timestamp")
                if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool) and math.isfinite(timestamp):
                    item.expires_at = timestamp + 86400
                    if item.expires_at <= time.time():
                        raise MediaNotFound("Story muddati tugagan. Yangi story havolasini yuboring.")
        for item in items:
            if item.size is not None and item.size > self.settings.max_media_size_bytes:
                size_mb = item.size / (1024 * 1024)
                limit_mb = self.settings.max_media_size_mb
                raise MediaTooLarge(
                    f"Media fayl {size_mb:.0f} MB, ruxsat etilgan limit {limit_mb} MB. "
                    "Telegram bot orqali fayl yuborishning eng yuqori chegarasi shu — "
                    "undan katta faylni bot texnik jihatdan yubora olmaydi."
                )
        if not items:
            raise MediaNotFound("Media topilmadi.")
        alternatives = {}
        if self.metadata_only:
            budget = 32
            for index, (entry, item) in enumerate(zip(raw_entries, items), 1):
                if item.media_type != 'video' or budget <= 0:
                    continue
                seen = {item.url}
                for candidate in sorted([entry, *(entry.get('formats') or [])], key=self._format_rank, reverse=True):
                    if (not self._is_direct_media(candidate) or candidate.get('vcodec') == 'none'
                            or candidate['url'] in seen):
                        continue
                    seen.add(candidate['url'])
                    alternate = self._to_media_item(self._with_format(entry, candidate), index=index)
                    if alternate.size and alternate.size > self.settings.max_media_size_bytes:
                        continue
                    alternatives.setdefault(index, []).append(replace(alternate,
                        source_url=item.source_url, expires_at=item.expires_at))
                    budget -= 1
                    if len(alternatives[index]) >= 2 or budget <= 0:
                        break
        return ResolveResult(
            items=items,
            partial=partial and len(items) == 1 and urlparse(source_url).path.startswith("/p/"),
            audio_alternatives=alternatives,
        )

    async def close(self):
        tasks = list(self._resolve_inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._resolve_inflight.clear()
        self._resolve_cache.clear()
        with self._metadata_session_lock:
            self._metadata_sessions_closed = True
            sessions, self._metadata_sessions = self._metadata_sessions, []
        for _, client in sessions:
            client.close()
        if self.public_stories is not None:
            await self.public_stories.close()

    def _audio_checked_items(
        self, source_url: str, raw_entries: list[dict[str, Any]],
    ) -> list[MediaItem]:
        items = []
        retry_entries: list[dict[str, Any]] | None = None
        for index, entry in enumerate(raw_entries, start=1):
            item = self._to_media_item(entry, index=index)
            if item.size and item.size > self.settings.max_media_size_bytes:
                items.append(item)
                continue
            item.has_audio = self._probe_item_audio(item)
            if item.media_type == "video":
                logger.info("instagram_audio_checked index=%s has_audio=%s", index, item.has_audio)
            if item.has_audio is False:
                # acodec=none describes this rendition, not the original post.
                # Instagram can strip music and omit every advertised audio
                # format for a particular account/IP. Never exempt that case.
                # Instagram sometimes labels a muted progressive file as
                # unknown/unknown. Inspect the file, not just acodec metadata.
                replacement = self._find_audible_item(entry, index, {item.url})
                if replacement is None and not is_story_url(source_url):
                    if retry_entries is None:
                        retry_entries = self._extract_audio_retry(source_url)
                    # Never substitute a different slide or an incomplete album.
                    retry_entry = None
                    if len(raw_entries) == len(retry_entries) == 1:
                        retry_entry = retry_entries[0]
                    elif entry.get("id"):
                        retry_entry = next(
                            (candidate for candidate in retry_entries
                             if candidate.get("id") == entry["id"]), None,
                        )
                    if retry_entry is not None:
                        replacement = self._find_audible_item(retry_entry, index, set())
                if (replacement is None and len(raw_entries) == 1
                        and not is_story_url(source_url)
                        and self.settings.instagram_audio_recovery_provider == "instagramfix"):
                    recovered_url = recover_video_url(source_url)
                    if recovered_url:
                        # Dimensions, byte count and codecs describe the muted
                        # rendition, not this independent complete MP4.
                        recovered = MediaItem(
                            url=recovered_url, filename=item.filename, media_type="video",
                            thumbnail_url=item.thumbnail_url,
                        )
                        recovered.has_audio = self._probe_item_audio(recovered)
                        if recovered.has_audio is True:
                            replacement = recovered
                            logger.info("instagram_audio_recovered backend=instagramfix index=%s", index)
                if replacement is not None:
                    logger.info("instagram_audio_recovered index=%s", index)
                    item = replacement
                else:
                    # Do not report a successful download of an incomplete
                    # rendition. This also keeps muted results out of both caches.
                    raise AudioUnavailable(
                        "Instagram bu videoning ovozli nusxasini bermadi. "
                        "Ovozsiz fayl yuborilmadi; birozdan keyin havolani qayta yuboring."
                    )
            items.append(item)
        return items

    @staticmethod
    def _probe_item_audio(item: MediaItem) -> bool | None:
        if item.media_type != "video":
            return None
        # These are direct Instagram CDN files, not arbitrary page/manifest URLs.
        host = (urlparse(item.url).hostname or "").lower()
        if not any(host == suffix or host.endswith("." + suffix)
                   for suffix in ("cdninstagram.com", "fbcdn.net", "cdn.storysaver.org")):
            return item.has_audio
        if not item.filename.lower().endswith((".mp4", ".m4v", ".mov")):
            return item.has_audio
        from .streaming import active_relay
        relay = active_relay.get()
        seed = relay.probe_seed(item) if relay else None
        if seed is not None:
            probed = probe_mp4_audio(item.url, item.headers, seed=seed)
            if probed is None:
                raise UnsupportedMedia("MP4 audio ma’lumotlarini tekshirib bo‘lmadi.")
        else:
            probed = probe_mp4_audio(item.url, item.headers)
        return item.has_audio if probed is None else probed

    def _find_audible_item(
        self, entry: dict[str, Any], index: int, seen: set[str],
    ) -> MediaItem | None:
        candidates = [entry, *(entry.get("formats") or [])]
        candidates.sort(key=self._format_rank, reverse=True)
        attempts = 0
        for candidate in candidates:
            if not self._is_direct_media(candidate) or candidate.get("vcodec") == "none":
                continue
            if candidate["url"] in seen or not self._format_fits(candidate):
                continue
            seen.add(candidate["url"])
            # At most two alternatives per extraction; avoid probing every
            # rendition of a large carousel or retrying identical signed URLs.
            attempts += 1
            item = self._to_media_item(self._with_format(entry, candidate), index=index)
            item.has_audio = self._probe_item_audio(item)
            if item.has_audio is True:
                return item
            if attempts >= 2:
                break
        return None

    def _extract_audio_retry(self, source_url: str) -> list[dict[str, Any]]:
        # A fresh anonymous IPv4 request can return the complete rendition
        # when the authenticated/IP-dependent response was muted (yt-dlp #16327).
        # Stories deliberately never enter this public-post recovery path.
        options = {
            "logger": _SafeExtractorLogger(), "quiet": True, "no_warnings": True,
            "skip_download": True, "cachedir": False, "noplaylist": False,
            "format": "best[ext=mp4]/best", "getcomments": False,
            "ignore_no_formats_error": True, "socket_timeout": 8,
            "extractor_retries": 0, "retries": 0, "source_address": "0.0.0.0",
        }
        try:
            with self._metadata_client(options, source_url) as ydl:
                info = ydl.extract_info(source_url, download=False)
            if not isinstance(info, dict):
                return []
            entries = (info.get("entries") or []) if "entries" in info else [info]
            return [entry for entry in entries
                    if isinstance(entry, dict)]
        except DownloadError:
            logger.warning("instagram_audio_retry_failed")
            return []

    @staticmethod
    def _resolve_cache_key(source_url: str) -> str | None:
        """Return a non-sensitive stable key for public post-like URLs.

        Stories use a separate key with a normalized username and exact ID.
        Instagram shortcodes are case-sensitive, so the
        captured value must not be lowercased.
        """
        parsed = urlparse(source_url)
        if (parsed.hostname or "").lower().rstrip(".") not in ALLOWED_HOSTS:
            return None
        if is_story_url(source_url):
            match = STORY_PATH.fullmatch(parsed.path)
            if match and match.group(1).lower() != "highlights":
                return f"story:{match.group(1).lower()}:{match.group(2) or 'all'}"
            return None
        shortcode = InstagramDownloader._extract_shortcode(source_url)
        return f"shortcode:{shortcode}" if shortcode else None

    @staticmethod
    def _clone_result(result: ResolveResult) -> ResolveResult:
        return ResolveResult(
            items=[replace(item, headers=dict(item.headers)) for item in result.items],
            partial=result.partial,
            audio_alternatives={index: [replace(item, headers=dict(item.headers)) for item in items]
                                for index, items in result.audio_alternatives.items()},
        )

    def _extract_info(self, source_url: str) -> tuple[dict[str, Any], bool]:
        if is_story_url(source_url):
            return self._extract_story(source_url), False
        if self.metadata_only and (urlparse(source_url).hostname or '').lower() in ALLOWED_HOSTS:
            source_url = urlparse(source_url)._replace(scheme='https', netloc='www.instagram.com').geturl()
        chain_started = perf_counter()
        options = self._metadata_options()
        # Public Reel/post extraction always starts anonymously. Owner cookies
        # belong exclusively to the separately enabled admin story transport.
        with self._extraction_client(options.copy(), source_url) as ydl:
            try:
                stage_started = perf_counter()
                info = ydl.extract_info(source_url, download=False)
                logger.info(
                    "instagram_extract_stage stage=ytdlp outcome=success elapsed_ms=%.0f total_ms=%.0f",
                    (perf_counter() - stage_started) * 1000,
                    (perf_counter() - chain_started) * 1000,
                )
            except DownloadError as exc:
                # A rejected anonymous session must not poison later links.
                ydl._mediahub_failed = True
                logger.info(
                    "instagram_extract_stage stage=ytdlp outcome=failed elapsed_ms=%.0f error=%s",
                    (perf_counter() - stage_started) * 1000,
                    type(exc).__name__,
                )
                message = str(exc).lower()
                # With ignore_no_formats_error=True, a single-image post
                # (no playlist at all) still raises here in some yt-dlp
                # versions since there's no other entry to fall back to.
                # The instaloader/Open Graph fallbacks cover that case.
                # Login walls, rate limits, and deleted posts should still
                # surface as their real error rather than silently retrying
                # with something that would just fail again confusingly.
                is_no_video = any(marker in message for marker in NO_VIDEO_ERROR_MARKERS)
                is_empty_response = any(marker in message for marker in EMPTY_RESPONSE_ERROR_MARKERS)
                is_media_api_error = any(
                    marker in message for marker in MEDIA_API_ERROR_MARKERS
                )
                if is_empty_response:
                    # This specific error has been observed to be
                    # intermittent — Instagram's anti-bot check on the
                    # anonymous request sometimes passes on a retry a few
                    # seconds later for a post that's genuinely public. One
                    # quick retry before falling through to the other
                    # fallback paths costs little and can recover a post
                    # that would otherwise need a completely different
                    # extraction method.
                    logger.info("empty_response_retrying")
                    time.sleep(EMPTY_RESPONSE_RETRY_DELAY_SECONDS)
                    retry_started = perf_counter()
                    try:
                        info = ydl.extract_info(source_url, download=False)
                        logger.info(
                            "instagram_extract_stage stage=ytdlp_retry outcome=success elapsed_ms=%.0f total_ms=%.0f",
                            (perf_counter() - retry_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                        )
                        return info, False
                    except DownloadError as retry_exc:
                        logger.warning(
                            "instagram_extract_stage stage=ytdlp_retry outcome=failed elapsed_ms=%.0f total_ms=%.0f error=%s",
                            (perf_counter() - retry_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                            type(retry_exc).__name__,
                        )
                        # An explicit access refusal supersedes the empty response.
                        retry_error = self._map_download_error(retry_exc)
                        if isinstance(retry_error, PrivateMedia):
                            raise retry_error from None

                if is_no_video or is_empty_response or is_media_api_error:
                    logger.info("trying_instaloader_fallback")
                    fallback_started = perf_counter()
                    try:
                        result = self._extract_via_instaloader(source_url)
                        entry_count = len(result.get("entries", [result]))
                        logger.info(
                            "instagram_extract_stage stage=instaloader outcome=success elapsed_ms=%.0f total_ms=%.0f entries=%s",
                            (perf_counter() - fallback_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                            entry_count,
                        )
                        return result, False
                    except UnsupportedMedia as fallback_error:
                        logger.warning(
                            "instagram_extract_stage stage=instaloader outcome=failed elapsed_ms=%.0f total_ms=%.0f error=%s",
                            (perf_counter() - fallback_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                            type(fallback_error).__name__,
                        )
                    logger.warning(
                        "instaloader_failed_trying_open_graph "
                        "(carousel posts will only recover 1 image via this path)",
                    )
                    fallback_started = perf_counter()
                    try:
                        result = self._extract_open_graph(source_url)
                        logger.info(
                            "instagram_extract_stage stage=open_graph outcome=success elapsed_ms=%.0f total_ms=%.0f",
                            (perf_counter() - fallback_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                        )
                        return result, True
                    except UnsupportedMedia as fallback_error:
                        logger.warning(
                            "instagram_extract_stage stage=open_graph outcome=failed elapsed_ms=%.0f total_ms=%.0f error=%s",
                            (perf_counter() - fallback_started) * 1000,
                            (perf_counter() - chain_started) * 1000,
                            type(fallback_error).__name__,
                        )
                    logger.info(
                        "all_fallbacks_exhausted total_ms=%.0f",
                        (perf_counter() - chain_started) * 1000,
                    )
                raise
        if not isinstance(info, dict):
            raise MediaNotFound("Media ma’lumotlari topilmadi.")
        return info, False

    def _metadata_options(self):
        options = {
            "logger": _SafeExtractorLogger(),
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "cachedir": False,
            "noplaylist": False,
            "format": "best[ext=mp4]/best",
            # Deliberately NOT setting a custom User-Agent here. yt-dlp's
            # Instagram extractor stopped hardcoding one in 2024 (see
            # yt-dlp/yt-dlp@079a7bc) and now relies on yt-dlp's own
            # `random_user_agent`, which is updated with every release to
            # track current browser versions. Overriding it with a fixed
            # string here (as this code previously did) means every request
            # carries an increasingly dated, easily-fingerprinted
            # User-Agent — worse for evading Instagram's growing anti-bot
            # measures than trusting yt-dlp's own current default.
            # Skip fetching comments — we never display them, and it's an
            # extra Instagram API round-trip per post that only adds
            # latency without benefit.
            "getcomments": False,
            # THE key option for carousels: yt-dlp raises "No video formats
            # found!" for any post/slide with no video stream (i.e. an
            # image), via YoutubeDL.raise_no_formats(), which checks
            # exactly this parameter:
            #   ignored = self.params.get('ignore_no_formats_error')
            # This is a DIFFERENT option from `ignoreerrors` (which only
            # affects the later download stage, not format-selection during
            # extraction — a subtlety that caused an earlier, incomplete
            # attempt at this same fix to not actually help). With this set,
            # an image slide's info dict is preserved (as a warning, not a
            # raised error) with an empty 'formats' list but its
            # 'thumbnails' populated, which we recover into a usable image
            # URL below. See yt-dlp/yt-dlp#7569 (upstream, marked wontfix)
            # for confirmation this is a known, common Instagram carousel
            # issue with no better upstream fix available.
            "ignore_no_formats_error": True,
            # Caps how long a single stalled connection can hang before
            # yt-dlp gives up and raises, instead of a slow/stuck Instagram
            # response tying up this worker (and the job slot it holds)
            # indefinitely. 15s comfortably covers normal response times
            # (observed in production logs: usually 1-3s) while still
            # failing fast enough that a stuck request doesn't block
            # capacity for other users for minutes.
            "socket_timeout": 4 if self.metadata_only else 15,
        }
        if self.metadata_only:
            # An inline answer has an eight-second deadline. Hidden network
            # retries must not occupy its bounded lookup slots for minutes.
            options.update(retries=0, extractor_retries=0)
        return options

    def warm_session(self):
        if not self.metadata_only or self._cookie_file:
            return False
        with self._extraction_client(self._metadata_options(), 'https://www.instagram.com/reel/prepare/') as client:
            client.get_info_extractor(InstagramIE.ie_key()).initialize()
        return True

    def _metadata_client(self, options, source_url):
        if InstagramIE.suitable(source_url):
            # Ordinary and inline requests both accept Instagram media only.
            # Avoid loading 1700+ unrelated extractors into the resident bot.
            client = YoutubeDL(options, auto_init=False)
            client.add_info_extractor(InstagramIE())
            return client
        return YoutubeDL(options)

    @contextmanager
    def _extraction_client(self, options, source_url):
        # Each anonymous client owns its cookie jar, initialized extractor and
        # HTTP connections. Lease it to one thread at a time; never put an
        # owner-authenticated client in this pool. Public visibility is still
        # checked for every uncached URL, using the same extractor as before.
        if self._cookie_file or not InstagramIE.suitable(source_url):
            with self._metadata_client(options, source_url) as client:
                yield client
            return
        with self._metadata_session_lock:
            idle = self._metadata_sessions.pop() if self._metadata_sessions else None
        if idle is not None and monotonic()-idle[0] >= 600:
            idle[1].close()
            idle = None
        client = idle[1] if idle else self._metadata_client(options, source_url)
        reusable = False
        try:
            yield client
            reusable = (
                not getattr(client, "_mediahub_failed", False)
                and not any(c.name == "sessionid" for c in client.cookiejar)
            )
        finally:
            with self._metadata_session_lock:
                keep = reusable and not self._metadata_sessions_closed and len(self._metadata_sessions) < 2
                if keep:
                    self._metadata_sessions.append((monotonic(), client))
            if not keep:
                client.close()

    def _extract_story(self, source_url: str) -> dict[str, Any]:
        jar = require_story_session(self._cookie_file)
        match = STORY_PATH.fullmatch(urlparse(source_url).path)
        if not match or match.group(1) == "highlights":
            raise UnsupportedMedia("To‘liq Instagram media havolasini yuboring.")
        username, story_id = match.groups()
        try:
            canonical_url = urlparse(source_url)._replace(scheme="https", netloc="www.instagram.com").geturl()
            return self._extract_story_ytdlp(canonical_url)
        except DownloadError:
            # Independent fallback when Instagram rejects the web client.
            # Never log cookies or the raw authentication response.
            logger.info("story_trying_instaloader_fallback")
        loader = instaloader.Instaloader(quiet=True, max_connection_attempts=1, request_timeout=20)
        loader.context.error = _instaloader_error
        try:
            session_data = {c.name: c.value for c in jar}
            session_data.setdefault("csrftoken", "")
            loader.load_session("cookie-session", session_data)
            profile = instaloader.Profile.from_username(loader.context, username)
            entries = []
            for story in loader.get_stories(userids=[profile.userid]):
                for story_item in story.get_items():
                    if story_id and str(story_item.mediaid) != story_id:
                        continue
                    url = story_item.video_url if story_item.is_video else story_item.url
                    if not url:
                        raise MediaNotFound("Media fayli topilmadi.")
                    entry = self._instaloader_entry(url, story_item.is_video, len(entries) + 1)
                    if story_item.is_video:
                        entry["thumbnail"] = _optional_thumbnail(story_item, "url")
                    entry["id"] = str(story_item.mediaid)
                    date = story_item.date_utc
                    if isinstance(date, datetime):
                        entry["timestamp"] = date.replace(tzinfo=timezone.utc).timestamp()
                    entries.append(entry)
                    if story_id:
                        return entries[0]
            if not entries:
                raise MediaNotFound("Kontent topilmadi: muddati tugagan, o‘chirilgan yoki bu hisobga ko‘rinmaydi.")
            return {"entries": entries}
        except instaloader.exceptions.LoginRequiredException:
            raise AuthenticationRequired("Instagram sessiyasi ishlamayapti. Cookie faylini yangilang.") from None
        except instaloader.exceptions.ConnectionException as error:
            if "429" in str(error) or "please wait" in str(error).lower():
                raise UnsupportedMedia("Instagram so‘rovlarni vaqtincha cheklamoqda. Birozdan keyin qayta urinib ko‘ring.") from None
            raise AuthenticationRequired("Instagram sessiyasi tekshirilmadi. Cookie faylini yangilang yoki keyinroq qayta urinib ko‘ring.") from None
        except instaloader.exceptions.InstaloaderException:
            raise UnsupportedMedia(
                "Kontent olinmadi. Cookie sessiyasi va akkauntga kirish ruxsatini tekshiring; keyinroq qayta urinib ko‘ring."
            ) from None
        finally:
            loader.close()

    def _extract_story_ytdlp(self, source_url: str) -> dict[str, Any]:
        options = {
            "logger": _SafeExtractorLogger(),
            "quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False,
            "noplaylist": True, "getcomments": False, "socket_timeout": 15,
        }
        with YoutubeDL(options, auto_init=False) as ydl:
            for cookie in require_story_session(self._cookie_file):
                ydl.cookiejar.set_cookie(cookie)
            ydl.add_info_extractor(InstagramStoryMediaIE())
            info = ydl.extract_info(
                source_url, download=False, process=False, ie_key=InstagramStoryMediaIE.ie_key(),
            )
        if not isinstance(info, dict) or ("entries" in info and not info["entries"]):
            raise MediaNotFound("Kontent topilmadi: muddati tugagan yoki bu hisobga ko‘rinmaydi.")
        return info

    def _extract_via_instaloader(self, source_url: str) -> dict[str, Any]:
        """Recovers ALL images/videos of a carousel (sidecar) post by
        reading Instagram's GraphQL post data directly, the same data the
        official web client uses to render the swipeable carousel. Works
        without login for public posts. This is what makes multi-image
        carousels work at all — yt-dlp only looks for a video stream, and
        the plain-HTML og:image fallback can only ever see the first slide.
        """
        shortcode = self._extract_shortcode(source_url)
        if shortcode is None:
            raise UnsupportedMedia("Post havolasidan shortcode aniqlanmadi.")

        loader = instaloader.Instaloader(
            quiet=True,
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            max_connection_attempts=1,
            request_timeout=4 if self.metadata_only else 20,
        )
        loader.context.error = _instaloader_error
        try:
            post = instaloader.Post.from_shortcode(loader.context, shortcode)
            entries: list[dict[str, Any]] = []
            if post.typename == "GraphSidecar":
                for index, node in enumerate(post.get_sidecar_nodes(), start=1):
                    media_url = node.video_url if node.is_video else node.display_url
                    if not media_url:
                        raise UnsupportedMedia("Postning ayrim media fayllari topilmadi.")
                    entries.append(self._instaloader_entry(media_url, node.is_video, index))
                    if node.is_video:
                        entries[-1]["thumbnail"] = _optional_thumbnail(node, "display_url")
            else:
                media_url = post.video_url if post.is_video else post.url
                if media_url:
                    entries.append(self._instaloader_entry(media_url, post.is_video, 1))
                    if post.is_video:
                        entries[-1]["thumbnail"] = _optional_thumbnail(post, "url")

            if not entries:
                raise UnsupportedMedia("instaloader orqali media topilmadi.")
            return entries[0] if len(entries) == 1 else {"entries": entries}
        except UnsupportedMedia:
            raise
        except Exception as exc:
            # Instaloader also fetches metadata lazily while reading properties
            # and iterating sidecars. All of these failures must reach the next
            # fallback; raw diagnostics can include signed URLs or credentials.
            logger.warning(
                "instaloader_extraction_failed shortcode=%s error=%s",
                shortcode,
                type(exc).__name__,
            )
            raise UnsupportedMedia("instaloader orqali post o‘qib bo‘lmadi.") from None
        finally:
            loader.close()

    def _instaloader_entry(self, media_url: str, is_video: bool, index: int) -> dict[str, Any]:
        return {
            "id": f"instaloader_{index}",
            "title": f"instagram_post_{index}",
            "url": media_url,
            "ext": "mp4" if is_video else "jpg",
            "vcodec": "h264" if is_video else "none",
            "http_headers": {"User-Agent": self._user_agent()},
        }

    @staticmethod
    def _extract_shortcode(source_url: str) -> str | None:
        match = re.search(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", source_url)
        return match.group(1) if match else None

    def _extract_open_graph(self, source_url: str) -> dict[str, Any]:
        """Best-effort fallback for single-image posts that yt-dlp's video
        extractor skips. Instagram's server-rendered HTML only exposes ONE
        og:image tag even for carousel posts (the rest are loaded by
        client-side JS), so this can only ever recover the first image of a
        carousel, never all of them. Callers should treat a returned entry
        count of 1 from this path as "possibly partial" for carousel URLs.
        """
        try:
            with httpx.Client(
                verify=http_ssl_context(),
                timeout=4.0 if self.metadata_only else 30.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as client:
                response = client.get(source_url)
                if response.url.path.rstrip("/") == "/accounts/login":
                    raise PrivateMedia("Bu kontentga kirish uchun Instagram login talab qilinmoqda.")
                response.raise_for_status()
        except httpx.HTTPError:
            raise UnsupportedMedia("Instagram post sahifasini ochib bo‘lmadi.") from None

        values: dict[str, list[str]] = {}
        for tag in META_TAG_PATTERN.findall(response.text):
            property_match = META_PROPERTY_PATTERN.search(tag)
            content_match = META_CONTENT_PATTERN.search(tag)
            property_name = (property_match.group(2) if property_match else "").lower()
            content = content_match.group(2) if content_match else None
            if not content:
                continue
            if property_name in {
                "og:image",
                "og:image:url",
                "og:image:secure_url",
                "og:video",
                "og:video:secure_url",
                "twitter:image",
                "twitter:image:src",
                "twitter:player:stream",
            }:
                values.setdefault(property_name, []).append(unescape(content))

        # OG/Twitter tags describe alternate representations of the same
        # media. In particular, og:image on a video is its preview, not an
        # extra carousel slide. Prefer one usable metadata group.
        unique_media: list[tuple[str, str]] = []
        for keys, media_type in (
            (("og:video:secure_url", "og:video", "twitter:player:stream"), "video"),
            (("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src"), "photo"),
        ):
            for key in keys:
                seen: set[str] = set()
                for value in values.get(key, []):
                    media_url = urljoin(str(response.url), value)
                    if self._is_direct_media({"url": media_url}) and media_url not in seen:
                        unique_media.append((media_url, media_type))
                        seen.add(media_url)
                if unique_media:
                    break
            if unique_media:
                break

        if not unique_media:
            raise UnsupportedMedia(
                "Post media’si ochiq ko‘rinmadi. Post public ekanini tekshiring."
            )

        entries = []
        for index, (media_url, media_type) in enumerate(unique_media, start=1):
            entries.append(
                {
                    "id": f"open_graph_{index}",
                    "title": f"instagram_post_{index}",
                    "url": media_url,
                    "ext": "mp4" if media_type == "video" else "jpg",
                    "vcodec": "h264" if media_type == "video" else "none",
                    "thumbnail": next((image for key in ("og:image:secure_url", "og:image", "twitter:image")
                                       for image in values.get(key, [])), None),
                    "http_headers": {"User-Agent": self._user_agent()},
                }
            )
        return entries[0] if len(entries) == 1 else {"entries": entries}

    def _to_media_item(self, entry: dict[str, Any], *, index: int) -> MediaItem:
        # Use the chosen format's complete metadata, not only its URL.
        # A high-resolution video-only DASH track must not beat a complete
        # progressive MP4, otherwise the bot can send a silent/broken file.
        media_url = entry.get("url") if self._is_direct_media(entry) else None
        formats = [
            item for item in (entry.get("formats") or [])
            if self._is_direct_media(item) and item.get("vcodec") != "none"
        ]
        if formats:
            selected = max(formats, key=lambda candidate: (self._format_fits(candidate), self._format_rank(candidate)))
            if not media_url or (self._format_fits(entry), self._audio_rank(entry)) < (
                self._format_fits(selected), self._audio_rank(selected),
            ):
                # Parent fields describe the previously selected rendition.
                # Its size/dimensions/codecs must not leak into a different
                # direct file when that file has no corresponding metadata.
                entry = self._with_format(entry, selected)
                media_url = entry["url"]
        if not media_url:
            raise UnsupportedMedia("Media uchun to‘g‘ridan-to‘g‘ri URL topilmadi.")

        ext = (entry.get("ext") or self._extension_from_url(media_url) or "bin").lower()
        if ext == "jpeg":
            ext = "jpg"
        media_type = self._media_type(entry, ext)
        title = str(entry.get("title") or entry.get("id") or f"instagram_media_{index}")
        title = SAFE_FILENAME.sub("_", title).strip("._")[:80] or f"media_{index}"
        filename = f"{title}.{ext}"
        size = self._positive_dimension(entry.get("filesize") or entry.get("filesize_approx"))
        headers = {
            str(key): str(value)
            for key, value in (entry.get("http_headers") or {}).items()
            if key.lower() in {"user-agent", "referer"}
        }
        headers.setdefault("User-Agent", self._user_agent())
        return MediaItem(
            url=str(media_url),
            filename=filename,
            media_type=media_type,
            size=size,
            headers=headers,
            width=self._positive_dimension(entry.get("width")),
            height=self._positive_dimension(entry.get("height")),
            duration=self._positive_dimension(entry.get("duration")),
            thumbnail_url=self._thumbnail_url(entry),
            has_audio=False if entry.get("acodec") == "none" and media_type == "video" else None,
        )

    def _thumbnail_url(self, entry):
        thumbnails = [thumb for thumb in entry.get('thumbnails') or []
                      if isinstance(thumb, dict) and isinstance(thumb.get('url'), str)]
        if self.metadata_only:
            sized = [(max(self._positive_dimension(thumb.get('width')) or 0,
                          self._positive_dimension(thumb.get('height')) or 0), thumb['url'])
                     for thumb in thumbnails]
            # Inline cards need a small cover, not the full-resolution image.
            # Prefer the smallest source at least 240px across; photo delivery
            # continues to use the original full-resolution media URL.
            useful = [candidate for candidate in sized if candidate[0] >= 240]
            if useful:
                return min(useful)[1]
        return entry.get('thumbnail') or next((thumb['url'] for thumb in reversed(thumbnails)), None)

    def _format_fits(self, entry: dict[str, Any]) -> bool:
        size = self._positive_dimension(entry.get("filesize") or entry.get("filesize_approx"))
        return size is None or size <= self.settings.max_media_size_bytes

    @staticmethod
    def _audio_rank(entry: dict[str, Any]) -> int:
        codec = entry.get("acodec")
        return 0 if codec == "none" else 1 if codec in (None, "", "unknown") else 2

    @classmethod
    def _format_rank(cls, entry: dict[str, Any]) -> tuple:
        return (
            cls._audio_rank(entry),
            # Instagram's MPD formats use mpd_id="dash". Some are direct
            # HTTPS MP4s but contain only video, even at higher resolution.
            # Probe progressive versions first: Instagram's has_audio=False
            # can incorrectly label these complete files as acodec=none too.
            not str(entry.get("format_id") or "").startswith("dash-"),
            entry.get("ext") == "mp4",
            cls._positive_dimension(entry.get("height")) or 0,
            cls._positive_dimension(entry.get("tbr")) or 0,
        )

    @staticmethod
    def _with_format(entry: dict[str, Any], selected: dict[str, Any]) -> dict[str, Any]:
        format_fields = {
            "url", "ext", "filesize", "filesize_approx", "width", "height",
            "vcodec", "acodec", "protocol", "fragments", "manifest_url",
            "formats", "requested_formats", "format_id",
        }
        metadata = {key: value for key, value in entry.items() if key not in format_fields}
        return {
            **metadata, **{key: value for key, value in selected.items()
                           if key not in {"formats", "requested_formats"}},
            "http_headers": {**(entry.get("http_headers") or {}),
                             **(selected.get("http_headers") or {})},
        }

    @staticmethod
    def _is_direct_media(entry: dict[str, Any]) -> bool:
        url = entry.get("url")
        if not isinstance(url, str):
            return False
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        protocol = entry.get("protocol") or ""
        return not (
            entry.get("fragments") or entry.get("manifest_url")
            or protocol.startswith(("m3u8", "http_dash", "dash"))
            or parsed.path.lower().endswith((".m3u8", ".mpd"))
        )

    @staticmethod
    def _positive_dimension(value: Any) -> int | None:
        try:
            number = float(value)
            return math.ceil(number) if math.isfinite(number) and number > 0 else None
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _media_type(entry: dict[str, Any], ext: str) -> str:
        if entry.get("vcodec") not in (None, "none") or ext in VIDEO_EXTENSIONS:
            return "video"
        if ext in IMAGE_EXTENSIONS or entry.get("acodec") in (None, "none"):
            return "photo"
        return "document"

    @staticmethod
    def _extension_from_url(url: str) -> str | None:
        path = url.split("?", 1)[0].rsplit("/", 1)[-1]
        if "." not in path:
            return None
        return path.rsplit(".", 1)[-1]

    async def cleanup(self, job_id: str) -> None:
        target_dir = Path(self.settings.temp_dir) / job_id
        if not target_dir.exists():
            return
        for path in target_dir.iterdir():
            if path.is_file():
                path.unlink(missing_ok=True)
        target_dir.rmdir()

    @staticmethod
    def _user_agent() -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
        )

    @staticmethod
    def _map_download_error(exc: DownloadError) -> Exception:
        message = str(exc).lower()
        if any(marker in message for marker in MEDIA_API_ERROR_MARKERS):
            return UnsupportedMedia(
                "Instagram bu postni hozircha ochib bermayapti. "
                "Havola ochiqligini tekshiring yoki keyinroq qayta urinib ko‘ring."
            )
        if "this content isn't available to everyone" in message:
            return PrivateMedia("Instagram bu postni faqat ayrim auditoriyaga ko‘rsatadi.")
        if any(word in message for word in ("you need to log in", "login required", "sign in")):
            return PrivateMedia("Bu kontentga kirish uchun Instagram login talab qilinmoqda.")
        if "private" in message:
            return PrivateMedia("Private kontentni yuklab bo‘lmaydi.")
        if any(
            word in message
            for word in ("not found", "does not exist", "unable to download webpage", "404")
        ):
            return MediaNotFound("Media topilmadi yoki o‘chirilgan.")
        if any(marker in message for marker in NO_VIDEO_ERROR_MARKERS):
            return UnsupportedMedia(
                "Bu postdagi media rasm yoki qo‘llab-quvvatlanmaydigan turda."
            )
        if any(marker in message for marker in EMPTY_RESPONSE_ERROR_MARKERS):
            # Instagram also returns an empty response for deleted or hidden
            # posts. It does not establish a temporary restriction.
            return MediaNotFound(
                "Media topilmadi yoki ochiq ko‘rinmayapti. "
                "Post o‘chirilgan yoki yopiq bo‘lishi mumkin."
            )
        if any(word in message for word in ("rate-limit", "rate limit", "429", "too many requests")):
            return UnsupportedMedia(
                "Instagram vaqtincha ko‘p so‘rovlarni cheklamoqda. Birozdan keyin qayta urinib ko‘ring."
            )
        if any(word in message for word in ("timed out", "timeout", "connection")):
            return UnsupportedMedia(
                "Instagram’ga ulanishda muammo yuz berdi. Qayta urinib ko‘ring."
            )
        return UnsupportedMedia("Instagram media ma’lumotlarini olishning imkoni bo‘lmadi.")
