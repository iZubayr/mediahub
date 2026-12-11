import asyncio
import hashlib
import shutil
import struct
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendVideo
from aiohttp import web

from app.config import STREAM_CHUNK_SIZE, Settings
from app.downloader import InstagramDownloader, MediaItem
from app.errors import MediaTooLarge, UnsupportedMedia
from app.models import DownloadJob
from app.streaming import StreamingInputFile
from app.worker import send_item


class SourceStream(httpx.AsyncByteStream):
    def __init__(self, body=b"video", *, repeat=1):
        self.body = body
        self.repeat = repeat
        self.produced = 0
        self.closed = False

    async def __aiter__(self):
        for _ in range(self.repeat):
            self.produced += 1
            yield self.body

    async def aclose(self):
        self.closed = True


def make_item(media_type="video"):
    return MediaItem("https://cdn.test/video.mp4?signature=secret", "video.mp4", media_type,
                     headers={"Referer": "https://instagram.com/"}, width=720, height=1280, duration=39)


def make_job():
    return DownloadJob.create(user_id=1, chat_id=1, status_message_id=1, source_url="https://instagram.com/p/x/")


@pytest.mark.asyncio
async def test_stream_starts_before_source_finishes_and_preserves_bytes():
    source = SourceStream(bytes(range(256)) * 64, repeat=200)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, stream=source)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        file = StreamingInputFile(make_item(), Settings(), client)
        reader = file.read(MagicMock())
        first = await anext(reader)
        assert len(first) == STREAM_CHUNK_SIZE
        assert source.produced == 4 < source.repeat
        # No background prefetch while the Telegram consumer is idle.
        await asyncio.sleep(0.01)
        assert source.produced == 4
        checksum = hashlib.sha256(first)
        async for chunk in reader:
            assert len(chunk) <= STREAM_CHUNK_SIZE
            checksum.update(chunk)
    expected = hashlib.sha256()
    for _ in range(source.repeat):
        expected.update(source.body)
    assert checksum.digest() == expected.digest()
    assert file.bytes_sent == len(source.body) * source.repeat
    assert source.closed and len(requests) == 1
    assert requests[0].headers["referer"] == "https://instagram.com/"
    assert requests[0].headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("header_name", ["accept-encoding", "ACCEPT-ENCODING", "Accept-Encoding"])
@pytest.mark.asyncio
async def test_source_identity_encoding_overrides_extractor_headers_case_insensitively(header_name):
    source = SourceStream()
    item = make_item()
    item.headers[header_name] = "gzip, deflate"

    def respond(request):
        assert request.headers.get_list("accept-encoding") == ["identity"]
        return httpx.Response(200, stream=source)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        file = StreamingInputFile(item, Settings(), client)
        assert b"".join([chunk async for chunk in file.read(MagicMock())]) == b"video"
    assert item.headers[header_name] == "gzip, deflate"


@pytest.mark.parametrize("body,headers,status,error", [
    (b"", {}, 200, UnsupportedMedia),
    (b"<html>login</html>", {"content-type": "text/html"}, 200, UnsupportedMedia),
    (b"<html>login</html>", {}, 200, UnsupportedMedia),
    (b'{"error":true}', {"content-type": "application/json"}, 200, UnsupportedMedia),
    (b"partial", {"content-range": "bytes 0-6/100"}, 200, UnsupportedMedia),
    (b"partial", {}, 206, UnsupportedMedia),
    (b"truncated", {"content-length": "500"}, 200, UnsupportedMedia),
    (b"too long", {"content-length": "3"}, 200, UnsupportedMedia),
    (b"invalid", {"content-length": "unknown"}, 200, UnsupportedMedia),
    (b"x", {"content-length": str(1024 * 1024 + 1)}, 200, MediaTooLarge),
    (b"x" * (1024 * 1024 + 1), {}, 200, MediaTooLarge),
    (b"compressed", {"content-encoding": "gzip"}, 200, UnsupportedMedia),
    (b"expired", {}, 403, UnsupportedMedia),
    (b"preview", {"content-type": "image/jpeg"}, 200, UnsupportedMedia),
    (b"\xff\xd8\xffpreview", {"content-type": "video/mp4"}, 200, UnsupportedMedia),
    (b"RIFF\x00\x00\x00\x00WEBPpreview", {"content-type": "application/octet-stream"}, 200, UnsupportedMedia),
], ids=["empty", "html-type", "html-body", "json", "range", "partial-status", "truncated", "extra-bytes", "bad-length", "large-header", "large-body", "compressed", "expired", "image-mime", "jpeg-as-video", "webp-as-video"])
@pytest.mark.asyncio
async def test_invalid_source_aborts_stream(body, headers, status, error):
    source = SourceStream(body)
    transport = httpx.MockTransport(lambda request: httpx.Response(status, stream=source, headers=headers))
    async with httpx.AsyncClient(transport=transport) as client:
        file = StreamingInputFile(make_item(), Settings(MAX_MEDIA_SIZE_MB=1), client)
        with pytest.raises(error) as caught:
            async for _ in file.read(MagicMock()):
                pass
        assert file.source_error is caught.value
        assert file.bytes_sent <= 1024 * 1024
        assert "secret" not in str(caught.value)
        if headers.get("content-length") == str(1024 * 1024 + 1) or headers.get("content-type") == "image/jpeg":
            assert source.produced == 0
        if b"preview" in body:
            assert file.bytes_sent == 0
    assert source.closed


@pytest.mark.asyncio
async def test_cancel_closes_source_without_reading_remainder():
    waiting = asyncio.Event()

    class SlowStream(SourceStream):
        async def __aiter__(self):
            yield b"x" * STREAM_CHUNK_SIZE
            waiting.set()
            await asyncio.Event().wait()

    source = SlowStream()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=source))
    async with httpx.AsyncClient(transport=transport) as client:
        reader = StreamingInputFile(make_item(), Settings(), client).read(MagicMock())
        await anext(reader)
        task = asyncio.create_task(anext(reader))
        await asyncio.wait_for(waiting.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert source.closed


@pytest.mark.parametrize("media_type,method", [("video", "send_video"), ("photo", "send_photo"), ("document", "send_document")])
@pytest.mark.asyncio
async def test_worker_streams_all_media_with_no_disk_or_conversion(tmp_path, media_type, method):
    downloader = InstagramDownloader(Settings(TEMP_DIR=str(tmp_path / "must-not-exist")))
    bot = MagicMock(**{method: AsyncMock()})
    with patch("app.video.VideoProcessor.prepare", AsyncMock(side_effect=AssertionError("No conversion"))), \
         patch("pathlib.Path.mkdir", side_effect=AssertionError("No media directory")):
        await send_item(bot, downloader, Settings(UPLOAD_TIMEOUT_SECONDS=240), make_job(), make_item(media_type), 1, 1, "caption")
    kwargs = getattr(bot, method).call_args.kwargs
    file = kwargs[media_type]
    assert isinstance(file, StreamingInputFile) and file.client.is_closed
    assert kwargs["request_timeout"] == 240
    if media_type == "video":
        assert (kwargs["width"], kwargs["height"], kwargs["duration"]) == (720, 1280, 39)
        assert kwargs["supports_streaming"] is True
    assert not hasattr(downloader, "video_processor")
    assert not hasattr(downloader, "download_to_temp")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("exception,expected", [(TelegramNetworkError, UnsupportedMedia), (TelegramBadRequest, TelegramBadRequest), (TelegramForbiddenError, TelegramForbiddenError)])
@pytest.mark.asyncio
async def test_upload_error_has_no_retry_or_disk_fallback(exception, expected):
    error = exception(method=SendVideo(chat_id=1, video="x"), message="failed")
    bot = MagicMock(send_video=AsyncMock(side_effect=error))
    downloader = MagicMock()
    with pytest.raises(expected):
        await send_item(bot, downloader, Settings(), make_job(), make_item(), 1, 1, "caption")
    bot.send_video.assert_awaited_once()
    assert not downloader.mock_calls


@pytest.mark.asyncio
async def test_explicit_flood_rejection_can_retry_stream():
    error = TelegramRetryAfter(method=SendVideo(chat_id=1, video="x"), message="wait", retry_after=0)
    bot = MagicMock(send_video=AsyncMock(side_effect=[error, None]))
    await send_item(bot, MagicMock(), Settings(), make_job(), make_item(), 1, 1, "caption")
    assert bot.send_video.await_count == 2
    first, second = [call.kwargs["video"] for call in bot.send_video.call_args_list]
    assert first is not second and first.client.is_closed


@pytest.mark.asyncio
async def test_flood_wait_cannot_exceed_whole_upload_deadline():
    error = TelegramRetryAfter(method=SendVideo(chat_id=1, video="x"), message="wait", retry_after=60)
    bot = MagicMock(send_video=AsyncMock(side_effect=error))
    with pytest.raises(UnsupportedMedia, match="vaqt tugadi"):
        await asyncio.wait_for(send_item(bot, MagicMock(), Settings(UPLOAD_TIMEOUT_SECONDS=1), make_job(), make_item(), 1, 1, "caption"), timeout=3)
    bot.send_video.assert_awaited_once()


@pytest.mark.asyncio
async def test_source_error_survives_aiogram_wrapper():
    async def failing_upload(**kwargs):
        kwargs["video"].source_error = MediaTooLarge("source too big")
        raise TelegramNetworkError(method=SendVideo(chat_id=1, video="x"), message="upload body failed")

    bot = MagicMock(send_video=AsyncMock(side_effect=failing_upload))
    with pytest.raises(MediaTooLarge, match="source too big"):
        await send_item(bot, MagicMock(), Settings(), make_job(), make_item(), 1, 1, "caption")


@pytest.mark.parametrize("value,expected", [(38.03, 39), ("12", 12), (None, None), (0, None), (-1, None), ("bad", None), (float("nan"), None)])
def test_extractor_metadata_needs_no_ffprobe(value, expected):
    item = InstagramDownloader(Settings())._to_media_item({"url": "https://cdn.test/v.mp4", "width": 720, "height": 1280, "duration": value}, index=1)
    assert (item.width, item.height, item.duration) == (720, 1280, expected)


@pytest.mark.parametrize("manifest", [
    {"url": "https://cdn.test/v.m3u8"},
    {"url": "https://cdn.test/v.mpd"},
    {"url": "https://cdn.test/v.mp4", "protocol": "http_dash_segments"},
    {"url": "https://cdn.test/v.mp4", "fragments": [{"url": "https://cdn.test/part.mp4"}]},
])
def test_streaming_chooses_complete_file_instead_of_sending_manifest(manifest):
    downloader = InstagramDownloader(Settings())
    with pytest.raises(UnsupportedMedia):
        downloader._to_media_item(manifest, index=1)
    item = downloader._to_media_item({**manifest, "formats": [
        {"url": "https://cdn.test/complete.mp4", "ext": "mp4", "width": 1080, "height": 1920, "acodec": "aac"},
    ]}, index=1)
    assert item.url == "https://cdn.test/complete.mp4" and item.height == 1920


@pytest.mark.parametrize("failure", [False, True])
def test_instaloader_fallback_closes_http_session(failure):
    loader = MagicMock()
    post = MagicMock(typename="GraphVideo", is_video=True, video_url="https://cdn.test/video.mp4")
    with patch("app.downloader.instaloader.Instaloader", return_value=loader) as constructor, \
         patch("app.downloader.instaloader.Post.from_shortcode", side_effect=RuntimeError("failed") if failure else None, return_value=post):
        if failure:
            with pytest.raises(UnsupportedMedia):
                InstagramDownloader(Settings())._extract_via_instaloader("https://instagram.com/p/abc/")
        else:
            assert InstagramDownloader(Settings())._extract_via_instaloader("https://instagram.com/p/abc/")["url"] == post.video_url
    assert constructor.call_args.kwargs["request_timeout"] == 20
    loader.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("playable", [False, True], ids=["raw-bytes", "generated-mp4"])
async def test_real_aiogram_multipart_relays_before_download_finishes(tmp_path, playable):
    """Two loopback HTTP endpoints; never contacts Instagram or Telegram."""
    first_uploaded = asyncio.Event()
    upstream_finished = asyncio.Event()
    received_hash = hashlib.sha256()
    sample = bytes(range(256)) * (STREAM_CHUNK_SIZE // 256)
    received_video = None
    if playable:
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            pytest.skip("FFmpeg/ffprobe required")
        fixture = tmp_path / "fixture.mp4"
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24",
             "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264",
             "-threads", "1", "-c:a", "aac", "-movflags", "+faststart", str(fixture)],
            check=True, capture_output=True, timeout=15,
        )
        sample = fixture.read_bytes()
        fixture.unlink()
        received_video = bytearray()

    total_bytes = 32 * STREAM_CHUNK_SIZE
    if playable:
        free_box_size = total_bytes - len(sample)
        payload = sample + struct.pack(">I4s", free_box_size, b"free") + bytes(free_box_size - 8)
    else:
        payload = sample * 32
    expected_hash = hashlib.sha256(payload)

    async def source_handler(request):
        response = web.StreamResponse(headers={"Content-Type": "video/mp4", "Content-Length": str(total_bytes)})
        await response.prepare(request)
        for offset in range(0, total_bytes, STREAM_CHUNK_SIZE):
            await response.write(payload[offset:offset + STREAM_CHUNK_SIZE])
            if offset == 3 * STREAM_CHUNK_SIZE:
                await asyncio.wait_for(first_uploaded.wait(), timeout=5)
        upstream_finished.set()
        await response.write_eof()
        return response

    async def telegram_handler(request):
        reader = await request.multipart()
        while part := await reader.next():
            if not part.filename:
                await part.read()
                continue
            while chunk := await part.read_chunk():
                if not first_uploaded.is_set():
                    assert not upstream_finished.is_set()
                    first_uploaded.set()
                received_hash.update(chunk)
                if received_video is not None:
                    received_video.extend(chunk)
        return web.json_response({"ok": True, "result": {"message_id": 2, "date": 0, "chat": {"id": 1, "type": "private"}}})

    app = web.Application()
    app.router.add_get("/source.mp4", source_handler)
    app.router.add_post("/bot{token}/sendVideo", telegram_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    session = AiohttpSession(api=TelegramAPIServer.from_base(base))
    bot = Bot(token="123456:" + "a" * 35, session=session)
    settings = Settings(TEMP_DIR=str(tmp_path / "never-created"), FFMPEG_BINARY="missing", FFPROBE_BINARY="missing")
    try:
        item = make_item()
        item.url = base + "/source.mp4"
        await asyncio.wait_for(send_item(bot, InstagramDownloader(settings), settings, make_job(), item, 1, 1, "caption"), timeout=10)
    finally:
        await session.close()
        await runner.cleanup()
    assert first_uploaded.is_set() and upstream_finished.is_set()
    assert received_hash.digest() == expected_hash.digest()
    assert not list(tmp_path.iterdir())
    if received_video is not None:
        captured = tmp_path / "received.mp4"
        captured.write_bytes(received_video)
        probe = await asyncio.to_thread(
            subprocess.run,
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type",
             "-of", "csv=p=0", str(captured)],
            check=True, capture_output=True, text=True, timeout=10,
        )
        assert probe.stdout.splitlines() == ["h264,video", "aac,audio"]
