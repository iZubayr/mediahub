"""Bounded, opt-in public story lookup. No Instagram login or browser."""

import asyncio
from collections import OrderedDict
import json
from time import monotonic, time
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from .errors import MediaNotFound, PrivateMedia, UnsupportedMedia
from .media_transport import media_client
from .validation import STORY_PATH


API = "https://storysaver.org/api/v1/web/profile"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://storysaver.org/", "Origin": "https://storysaver.org"}
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_CACHE_BYTES = 2 * 1024 * 1024


def media_url(value):
    if not isinstance(value, str):
        raise UnsupportedMedia("Story xizmati media manzilini bermadi.")
    try:
        parsed = urlparse(value)
        safe = (parsed.scheme == "https" and parsed.hostname == "cdn.storysaver.org"
                and not parsed.username and not parsed.password and parsed.port in {None, 443})
    except ValueError:
        safe = False
    if not safe:
        raise UnsupportedMedia("Story xizmati kutilmagan media manzilini qaytardi.")
    return value


def story_entries(data, username, requested_id):
    profile = data.get("user_info")
    if not isinstance(profile, dict):
        raise MediaNotFound("Public story topilmadi yoki story xizmati hozir javob bermayapti.")
    if profile.get("is_private") is not False:
        raise PrivateMedia("Yopiq akkaunt storysi akkauntsiz yuklanmaydi.")
    if str(profile.get("username", "")).lower() != username.lower():
        raise UnsupportedMedia("Story xizmati boshqa akkaunt ma’lumotini qaytardi.")
    stories = data.get("stories")
    if not isinstance(stories, list) or len(stories) > 100:
        raise UnsupportedMedia("Story xizmati noto‘g‘ri javob qaytardi.")
    entries = []
    seen = set()
    for story in stories:
        if not isinstance(story, dict):
            raise UnsupportedMedia("Story ma’lumotlari to‘liq emas.")
        identifier = str(story.get("id", "")).split("_")[0]
        if not identifier.isascii() or not identifier.isdecimal():
            raise UnsupportedMedia("Story identifikatori aniqlanmadi.")
        if requested_id is not None and identifier != requested_id:
            continue
        if identifier in seen:
            continue
        seen.add(identifier)
        taken_at = str(story.get("taken_at_raw", ""))
        if not taken_at.isascii() or not taken_at.isdecimal():
            raise UnsupportedMedia("Story muddati aniqlanmadi.")
        if int(taken_at) <= time() - 86400:
            continue
        kind = story.get("media_type")
        if kind not in {"image", "video"}:
            raise UnsupportedMedia("Bu story turi qo‘llab-quvvatlanmaydi.")
        entries.append({"id": identifier, "title": f"instagram_story_{identifier}",
            "timestamp": int(taken_at),
            "url": media_url(story.get("source")), "ext": "mp4" if kind == "video" else "jpg",
            "vcodec": "h264" if kind == "video" else "none", "http_headers": HEADERS.copy()})
        if story.get("thumbnail"):
            try:
                entries[-1]["thumbnail"] = media_url(story["thumbnail"])
            except UnsupportedMedia:
                pass  # A bad optional preview must not prevent the download.
    if not entries:
        raise MediaNotFound("Story topilmadi: muddati tugagan, o‘chirilgan yoki public emas.")
    return entries[0] if requested_id is not None else {"entries": entries}


class PublicStories:
    def __init__(self, transport=None, *, cache_ttl=30):
        self.transport = transport
        self.visitor_id = str(uuid4())
        self.slots = asyncio.Semaphore(2)
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.inflight = {}
        self.blocked_until = 0.0
        self.cache_ttl = cache_ttl

    async def _profile(self, username):
        try:
            async with asyncio.timeout(15):
                async with self.slots:
                    if monotonic() < self.blocked_until:
                        raise UnsupportedMedia("Story xizmati vaqtincha band. Keyinroq urinib ko‘ring.")
                    async with media_client(self.transport, httpx.Timeout(10, connect=5)) as client:
                        async with client.stream("POST", API, headers=HEADERS,
                            timeout=httpx.Timeout(10, connect=5), json={
                                "username": username, "visitor_id": self.visitor_id,
                                "user_info": True, "user_stories": True,
                                "user_highlights": False, "user_posts": False,
                            }) as response:
                            if response.status_code in {403, 429}:
                                self.blocked_until = monotonic() + 60
                                raise UnsupportedMedia("Story xizmati so‘rovlarni vaqtincha chekladi. Keyinroq urinib ko‘ring.")
                            response.raise_for_status()
                            content = bytearray()
                            async for chunk in response.aiter_bytes(chunk_size=65536):
                                if len(content) + len(chunk) > MAX_METADATA_BYTES:
                                    raise UnsupportedMedia("Story xizmati juda katta javob qaytardi.")
                                content.extend(chunk)
                    data = json.loads(content)
                    if not isinstance(data, dict):
                        raise ValueError
                    if data.get("queue"):
                        raise UnsupportedMedia("Story xizmati hozir band. Birozdan keyin qayta yuboring.")
                    # Validate the whole public response before caching it.
                    story_entries(data, username, None)
                    # Retain only lookup fields, never biographies, comments,
                    # or arbitrary upstream data. Bound total RAM, not just keys.
                    data = {"user_info": {"username": username, "is_private": False},
                        "stories": [{key: item.get(key) for key in ("id", "source", "media_type", "taken_at_raw", "thumbnail")}
                                    for item in data["stories"]]}
                    if self.cache_ttl <= 0:
                        return data
                    size = len(json.dumps(data).encode())
                    old = self.cache.pop(username, None)
                    if old is not None:
                        self.cache_bytes -= old[2]
                    self.cache[username] = (monotonic() + self.cache_ttl, data, size)
                    self.cache_bytes += size
                    self.cache.move_to_end(username)
                    while len(self.cache) > 32 or self.cache_bytes > MAX_CACHE_BYTES:
                        _, expired = self.cache.popitem(last=False)
                        self.cache_bytes -= expired[2]
                    return data
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise UnsupportedMedia("Public storyni olish xizmati hozir ishlamadi. Keyinroq urinib ko‘ring.") from None

    async def resolve(self, source_url):
        match = STORY_PATH.fullmatch(urlparse(source_url).path)
        if match is None or match.group(1) == "highlights":
            raise UnsupportedMedia("To‘liq Instagram story havolasini yuboring.")
        username, requested_id = match.groups()
        username = username.lower()
        cached = self.cache.get(username)
        if cached is not None and cached[0] > monotonic():
            try:
                result = story_entries(cached[1], username, requested_id)
            except MediaNotFound:
                # A newly posted exact ID can be absent from a cached profile.
                # Refresh once, sharing the lookup with concurrent callers.
                pass
            else:
                self.cache.move_to_end(username)
                return result
        task = self.inflight.get(username)
        if task is None:
            task = asyncio.create_task(self._profile(username))
            self.inflight[username] = task

            def finished(done):
                if self.inflight.get(username) is done:
                    self.inflight.pop(username, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        return story_entries(await asyncio.shield(task), username, requested_id)

    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.inflight.clear()
        self.cache.clear()
        self.cache_bytes = 0
