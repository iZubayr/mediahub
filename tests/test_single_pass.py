import asyncio
from types import SimpleNamespace
import pytest
import httpx
from app.streaming import Relay
from app.config import STREAM_CHUNK_SIZE
from app.mp4_audio import audible_prefix
from app.downloader import MediaItem
from app.errors import UnsupportedMedia


def box(tag, payload):
    return (len(payload)+8).to_bytes(4, "big") + tag + payload


def movie(tracks):
    def track(kind):
        return box(b"trak", box(b"mdia", box(b"hdlr", bytes(8)+kind+bytes(12))))
    return box(b"ftyp", b"isom0000") + box(b"moov", b"".join(map(track, tracks)))


def test_prefix_requires_both_handlers_and_intact_boxes():
    valid = movie([b'vide', b'soun'])
    assert audible_prefix(valid)
    for b in [valid[:-1], b'bad', movie([b'vide']), movie([b'soun']), movie([b'vide',b'vide',b'soun'])]:
        assert not audible_prefix(b)


class Chunks(httpx.AsyncByteStream):
    closed = False

    async def __aiter__(self):
        yield movie([b'vide',b'soun']) + bytes(130000)

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("action", ["send", "cancel", "abort", "partial", "other-host"])
async def test_stream_lifetime(action):
    data = movie([b'vide',b'soun']) + bytes(130000)
    stream = Chunks()
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(206 if action == "partial" else 200, stream=stream, headers={
            "Content-Type":"video/mp4", "Content-Length":str(len(data) + (action=="abort"))})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        owner = Relay(SimpleNamespace(max_media_size_bytes=200000),client)
        item = MediaItem("https://fixture.cdninstagram.com/v.mp4", "video.mp4","video")
        try:
            if action == "other-host":
                item.url="https://fixture.cdninstagram.com.evil/v.mp4"
                assert not await owner.prepare(item)
                assert not calls
                return
            if action=="partial":
                with pytest.raises(UnsupportedMedia):
                    await owner.prepare(item)
                return
            assert await owner.prepare(item)
            if action=="send":
                file = owner.take(item)
                assert owner.take(item) is None
                assert b"".join([b async for b in file.read(None)]) == data
            if action=="abort":
                with pytest.raises(UnsupportedMedia):
                    _ = [b async for b in owner.take(item).read(None)]
        finally:
            await owner.close()
        assert calls == [1] and stream.closed


async def test_trailing_metadata_does_not_reopen_body():
    payload = box(b'ftyp', b'isom0000') + box(b'mdat', bytes(500000)) + movie([b'vide',b'soun'])[16:]
    class Tail(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield payload[:STREAM_CHUNK_SIZE]
            assert allow_rest, "read video samples before asking for trailing metadata"
            yield payload[STREAM_CHUNK_SIZE:]

    allow_rest = False
    calls = []
    def fetch(req):
        calls.append(1)
        return httpx.Response(200, stream=Tail(), headers={'Content-Type':'video/mp4','Content-Length':str(len(payload))})
    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        owner = Relay(SimpleNamespace(max_media_size_bytes=1000000),client)
        item = MediaItem("https://fixture.cdninstagram.com/v.mp4","v.mp4","video")
        assert not await owner.prepare(item)
        seed = owner.probe_seed(item)
        assert seed.prefix == payload[:STREAM_CHUNK_SIZE] and seed.total == len(payload)
        allow_rest = True
        assert owner.take(MediaItem("https://fixture.cdninstagram.com/v2.mp4","v.mp4","video")) is None
        assert b"".join([part async for part in owner.take(item).read(None)]) == payload
        assert calls == [1]
        await owner.close()


async def test_initial_read_deadline_closes_source_without_retry():
    class Slow(Chunks):
        async def __aiter__(self):
            await asyncio.sleep(5)
            yield b"short"
    stream = Slow()
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(200, stream=stream, headers={
            "Content-Type": "video/mp4", "Content-Length": "5"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        owner = Relay(SimpleNamespace(max_media_size_bytes=200000,
                                      download_timeout_seconds=0.05), client)
        item = MediaItem("https://fixture.cdninstagram.com/v.mp4", "v.mp4", "video")
        with pytest.raises(TimeoutError):
            await owner.prepare(item)
        assert stream.closed and owner.take(item) is None and len(calls) == 1


def test_unverified_seeded_probe_cannot_authorize_a_send(monkeypatch):
    from app.downloader import InstagramDownloader
    from app.streaming import active_relay
    item = MediaItem("https://fixture.cdninstagram.com/v.mp4", "v.mp4", "video")
    token = active_relay.set(SimpleNamespace(probe_seed=lambda _: object()))
    monkeypatch.setattr("app.downloader.probe_mp4_audio", lambda *a, **kw: None)
    try:
        with pytest.raises(UnsupportedMedia):
            InstagramDownloader._probe_item_audio(item)
    finally:
        active_relay.reset(token)
