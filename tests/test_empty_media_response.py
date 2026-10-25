from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import EMPTY_RESPONSE_RETRY_DELAY_SECONDS, InstagramDownloader
from app.errors import AuthenticationRequired, MediaHubError, MediaNotFound, UnsupportedMedia


def _downloader() -> InstagramDownloader:
    settings = MagicMock()
    settings.max_media_size_bytes = 100 * 1024 * 1024
    return InstagramDownloader(settings)


def test_empty_media_response_retries_and_succeeds() -> None:
    """Regression test for the exact production bug: yt-dlp's first attempt
    raises "Instagram sent an empty media response", but a retry a few
    seconds later succeeds (this has been observed to be intermittent).
    The retry must be attempted before falling through to instaloader."""
    downloader = _downloader()

    call_count = {"n": 0}

    def fake_extract_info(self, url, download=False):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise DownloadError(
                "ERROR: [Instagram] DbyKmUPoLA0: Instagram sent an empty media response. "
                "Check if this post is accessible in your browser without being logged-in."
            )
        return {"id": "x", "url": "https://x/video.mp4", "ext": "mp4", "vcodec": "h264"}

    with (
        patch("app.downloader.YoutubeDL.extract_info", fake_extract_info),
        patch("app.downloader.time.sleep") as sleep_mock,  # skip the real delay in tests
    ):
        info, partial = downloader._extract_info("https://www.instagram.com/reel/DbyKmUPoLA0/")

    assert call_count["n"] == 2
    sleep_mock.assert_called_once_with(EMPTY_RESPONSE_RETRY_DELAY_SECONDS)
    assert EMPTY_RESPONSE_RETRY_DELAY_SECONDS < 1
    assert info["url"] == "https://x/video.mp4"
    assert partial is False


def test_empty_media_response_falls_through_to_instaloader_when_retry_fails(caplog) -> None:
    """If the retry ALSO fails, the fallback chain (instaloader, then Open
    Graph) must still be tried, exactly as it is for the "no video
    formats" error."""
    caplog.set_level("INFO", logger="app.downloader")
    downloader = _downloader()

    def always_fails(self, url, download=False):
        raise DownloadError(
            "ERROR: [Instagram] ABC123: Instagram sent an empty media response."
        )

    fake_post = MagicMock()
    fake_post.typename = "GraphImage"
    fake_post.is_video = False
    fake_post.url = "https://x/recovered.jpg"

    with (
        patch("app.downloader.YoutubeDL.extract_info", always_fails),
        patch("app.downloader.time.sleep"),
        patch("app.downloader.instaloader.Post.from_shortcode", return_value=fake_post),
    ):
        info, partial = downloader._extract_info("https://www.instagram.com/p/ABC123/")

    assert info["url"] == "https://x/recovered.jpg"
    messages = [record.getMessage() for record in caplog.records]
    assert any("stage=ytdlp outcome=failed" in message for message in messages)
    assert any("stage=ytdlp_retry outcome=failed" in message for message in messages)
    assert any("stage=instaloader outcome=success" in message for message in messages)
    assert all("elapsed_ms=" in message for message in messages if "instagram_extract_stage" in message)


def test_empty_media_response_maps_to_unavailable_media_when_all_fallbacks_fail() -> None:
    downloader = _downloader()
    error = DownloadError("ERROR: [Instagram] ABC123: Instagram sent an empty media response.")
    mapped = downloader._map_download_error(error)
    message = str(mapped)
    assert isinstance(mapped, MediaNotFound)
    assert "topilmadi" in message
    assert "o‘chirilgan" in message
    assert "Bir necha daqiqadan" not in message


def _story_cookie_settings(tmp_path: Path, *, enabled: bool = True) -> Settings:
    cookie_file = tmp_path / "instagram-cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\towner-story-session\n",
        encoding="utf-8",
    )
    return Settings(
        INSTAGRAM_COOKIES_FILE=str(cookie_file),
        INSTAGRAM_STORY_COOKIES_ENABLED=enabled,
    )


@pytest.mark.parametrize("path", ["reel", "p"])
@pytest.mark.parametrize("metadata_only", [False, True])
@pytest.mark.parametrize("story_cookies_enabled", [False, True])
@pytest.mark.asyncio
async def test_public_media_first_request_never_uses_configured_story_cookie(
    tmp_path: Path, path: str, metadata_only: bool, story_cookies_enabled: bool,
) -> None:
    settings = _story_cookie_settings(tmp_path, enabled=story_cookies_enabled)
    cookie_file = Path(settings.instagram_cookies_file)
    original = cookie_file.read_bytes()
    downloader = InstagramDownloader(settings, metadata_only=metadata_only)
    assert downloader._cookie_file == (str(cookie_file) if story_cookies_enabled else "")
    observed = []

    def extract(client, url, download=False):
        assert not any(cookie.name == "sessionid" for cookie in client.cookiejar)
        assert not client.params.get("cookiefile")
        assert not client.params.get("cookiesfrombrowser")
        assert "cookie" not in {key.lower() for key in client.params.get("http_headers", {})}
        observed.append(url)
        return {"id": "ABC123", "url": "https://cdn.test/video.mp4", "ext": "mp4"}

    try:
        with patch("app.downloader.YoutubeDL.extract_info", autospec=True, side_effect=extract):
            info, partial = downloader._extract_info(f"https://www.instagram.com/{path}/ABC123/")
        assert observed == [f"https://www.instagram.com/{path}/ABC123/"]
        assert info["url"] == "https://cdn.test/video.mp4"
        assert partial is False
        assert cookie_file.read_bytes() == original
    finally:
        await downloader.close()


@pytest.mark.parametrize("path", ["reel", "p"])
@pytest.mark.parametrize("cookie_state", ["missing", "malformed", "expired"])
def test_unusable_story_cookie_does_not_block_public_media(
    tmp_path: Path, path: str, cookie_state: str,
) -> None:
    settings = _story_cookie_settings(tmp_path)
    cookie_file = Path(settings.instagram_cookies_file)
    if cookie_state == "missing":
        cookie_file.unlink()
    elif cookie_state == "malformed":
        cookie_file.write_text("not a Netscape cookie file", encoding="utf-8")
    else:
        cookie_file.write_text(cookie_file.read_text().replace("2147483647", "1"), encoding="utf-8")
    original = cookie_file.read_bytes() if cookie_file.exists() else None
    downloader = InstagramDownloader(settings)

    def extract(client, url, download=False):
        assert not any(cookie.name == "sessionid" for cookie in client.cookiejar)
        return {"id": "ABC123", "url": "https://cdn.test/video.mp4", "ext": "mp4"}

    with (
        patch("app.downloader.require_story_session", side_effect=AssertionError("public media requested story session")),
        patch("app.downloader.YoutubeDL.extract_info", autospec=True, side_effect=extract),
    ):
        info, partial = downloader._extract_info(f"https://www.instagram.com/{path}/ABC123/")
    assert info["url"] == "https://cdn.test/video.mp4"
    assert partial is False
    assert (cookie_file.read_bytes() if cookie_file.exists() else None) == original


@pytest.mark.parametrize("path", ["reel", "p"])
@pytest.mark.parametrize("recovery_stage", ["retry", "instaloader", "open_graph"])
def test_public_media_retry_and_fallbacks_never_receive_story_session(
    tmp_path: Path, path: str, recovery_stage: str,
) -> None:
    settings = _story_cookie_settings(tmp_path)
    cookie_file = Path(settings.instagram_cookies_file)
    original = cookie_file.read_bytes()
    downloader = InstagramDownloader(settings)
    stages = []

    def extract(client, url, download=False):
        assert not any(cookie.name == "sessionid" for cookie in client.cookiejar)
        assert not client.params.get("cookiefile")
        assert "cookie" not in {key.lower() for key in client.params.get("http_headers", {})}
        stages.append("ytdlp")
        if recovery_stage == "retry" and len(stages) == 2:
            return {"id": "ABC123", "url": "https://cdn.test/recovered.jpg", "ext": "jpg"}
        raise DownloadError("ERROR: [Instagram] ABC123: Instagram sent an empty media response.")

    def post_from_shortcode(context, shortcode):
        assert not context.is_logged_in
        assert not context._session.cookies.get("sessionid")
        stages.append("instaloader")
        if recovery_stage == "open_graph":
            raise RuntimeError("anonymous fallback unavailable")
        return MagicMock(typename="GraphImage", is_video=False, url="https://cdn.test/recovered.jpg")

    def open_graph_response(request):
        assert "cookie" not in request.headers
        stages.append("open_graph")
        return httpx.Response(200, text='<meta property="og:image" content="https://cdn.test/recovered.jpg">')

    httpx_client = httpx.Client

    def anonymous_http_client(**options):
        assert not options.get("cookies")
        assert "cookie" not in {key.lower() for key in options.get("headers", {})}
        return httpx_client(transport=httpx.MockTransport(open_graph_response), **options)

    with (
        patch("app.downloader.YoutubeDL.extract_info", autospec=True, side_effect=extract),
        patch("app.downloader.time.sleep"),
        patch("app.downloader.instaloader.Post.from_shortcode", side_effect=post_from_shortcode),
        patch("app.downloader.httpx.Client", side_effect=anonymous_http_client),
    ):
        info, partial = downloader._extract_info(f"https://www.instagram.com/{path}/ABC123/")
    expected_stages = ["ytdlp", "ytdlp"]
    if recovery_stage != "retry":
        expected_stages.append("instaloader")
    if recovery_stage == "open_graph":
        expected_stages.append("open_graph")
    assert stages == expected_stages
    assert info["url"] == "https://cdn.test/recovered.jpg"
    assert partial is (recovery_stage == "open_graph")
    assert cookie_file.read_bytes() == original


@pytest.mark.parametrize("path", ["reel", "p"])
@pytest.mark.parametrize("reason", ["Video info extraction failed", "Unable to download webpage"])
@pytest.mark.asyncio
async def test_public_http_400_never_asks_to_renew_story_cookie(
    tmp_path: Path, path: str, reason: str,
) -> None:
    downloader = InstagramDownloader(_story_cookie_settings(tmp_path))

    def extract(client, url, download=False):
        raise DownloadError(f"ERROR: [Instagram] ABC123: {reason}: HTTP Error 400: Bad Request")

    fallback_error = UnsupportedMedia("independent fallback failed")
    with (
        patch("app.downloader.YoutubeDL.extract_info", autospec=True, side_effect=extract),
        patch.object(downloader, "_extract_via_instaloader", side_effect=fallback_error),
        patch.object(downloader, "_extract_open_graph", side_effect=fallback_error),
        pytest.raises(MediaHubError) as caught,
    ):
        await downloader.resolve(f"https://www.instagram.com/{path}/ABC123/")
    assert not isinstance(caught.value, AuthenticationRequired)
    assert "cookie" not in str(caught.value).lower()
