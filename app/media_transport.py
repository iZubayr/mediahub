"""Shared bounded network connections; separate slots for CPU/disk audio work."""

from contextlib import asynccontextmanager

import httpx

from .audio_resources import AudioSlots
from .http_tls import http_ssl_context


class MediaTransport:
    def __init__(self, settings):
        self.client = httpx.AsyncClient(
            verify=http_ssl_context(),
            follow_redirects=True,
            timeout=httpx.Timeout(connect=15, read=settings.download_timeout_seconds, write=30, pool=15),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=20, keepalive_expiry=30),
        )
        # Recognition, extraction and full-song preparation share one heavy
        # slot. Ordinary bounded video relays do not consume it.
        self.audio_slots = AudioSlots(settings.audio_concurrency)

    async def close(self):
        await self.client.aclose()


def transport_for(downloader) -> MediaTransport | None:
    value = getattr(downloader, "transport", None)
    return value if isinstance(value, MediaTransport) else None


@asynccontextmanager
async def media_client(transport: MediaTransport | None, timeout):
    if transport is not None:
        yield transport.client
    else:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, verify=http_ssl_context()) as client:
            yield client
