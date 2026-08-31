from pathlib import Path
from unittest.mock import MagicMock, patch

from yt_dlp.utils import DownloadError

from app.downloader import EMPTY_RESPONSE_RETRY_DELAY_SECONDS, InstagramDownloader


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


def test_empty_media_response_maps_to_actionable_error_when_all_fallbacks_fail() -> None:
    downloader = _downloader()
    error = DownloadError("ERROR: [Instagram] ABC123: Instagram sent an empty media response.")
    mapped = downloader._map_download_error(error)
    message = str(mapped)
    assert "vaqtincha" in message or "qayta urinib" in message


def test_cookie_file_is_loaded_in_memory_without_writing_original(tmp_path: Path) -> None:
    cookie_file = tmp_path / "instagram-cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\ttest-session\n", encoding="utf-8")
    original = cookie_file.read_bytes()
    settings = MagicMock()
    settings.max_media_size_bytes = 100 * 1024 * 1024
    settings.instagram_cookies_file = str(cookie_file)
    downloader = InstagramDownloader(settings)
    captured_options = {}

    class FakeYoutubeDL:
        def __init__(self, options):
            captured_options.update(options)
            from http.cookiejar import CookieJar
            self.cookiejar = CookieJar()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            assert any(c.name == "sessionid" for c in self.cookiejar)
            return {"id": "x", "url": "https://x/video.mp4", "ext": "mp4"}

    with patch("app.downloader.YoutubeDL", FakeYoutubeDL):
        downloader._extract_info("https://www.instagram.com/reel/ABC123/")

    assert "cookiefile" not in captured_options
    assert cookie_file.read_bytes() == original
