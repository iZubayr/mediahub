from unittest.mock import MagicMock, patch

import httpx
from instaloader.exceptions import LoginRequiredException
import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import PrivateMedia


def _downloader() -> InstagramDownloader:
    settings = MagicMock()
    settings.max_media_size_bytes = 100 * 1024 * 1024
    return InstagramDownloader(settings)


async def test_no_video_formats_found_triggers_fallback() -> None:
    """Regression test: this is the exact yt-dlp error message seen in
    production logs for a carousel post. It differs from "There is no
    video in this post" and must ALSO trigger the instaloader/Open Graph
    fallback chain instead of surfacing as a raw, unhelpful error."""
    downloader = _downloader()

    fake_node = MagicMock(is_video=False, display_url="https://x/1.jpg", video_url=None)
    fake_post = MagicMock()
    fake_post.typename = "GraphSidecar"
    fake_post.get_sidecar_nodes.return_value = [fake_node]

    def fake_extract_info(self, url, download=False):
        raise DownloadError(
            "ERROR: [Instagram] FixturePost_A1: No video formats found!; "
            "please report this issue on https://github.com/yt-dlp/yt-dlp/issues"
        )

    with (
        patch("app.downloader.YoutubeDL.extract_info", fake_extract_info),
        patch("app.downloader.instaloader.Post.from_shortcode", return_value=fake_post),
    ):
        result = await downloader.resolve("https://www.instagram.com/p/FixturePost_A1/")

    assert result.partial is False
    assert [(item.media_type, item.url) for item in result.items] == [("photo", "https://x/1.jpg")]


def test_no_video_formats_found_maps_to_unsupported_media_when_all_fallbacks_fail() -> None:
    downloader = _downloader()

    error = DownloadError("ERROR: [Instagram] ABC123: No video formats found!")
    mapped = downloader._map_download_error(error)
    assert "rasm" in str(mapped) or "qo‘llab-quvvatlanmaydigan" in str(mapped)


@pytest.mark.parametrize("first_error", [None, "Instagram sent an empty media response."])
@pytest.mark.parametrize(
    ("access_error", "user_message"),
    [
        ("This content isn't available to everyone: It can't be seen by certain audiences.", "ayrim auditoriyaga"),
        ("You need to log in to access this content", "login talab qilinmoqda"),
    ],
)
async def test_post_access_restriction_does_not_fall_back_to_preview(first_error, access_error, user_message):
    url = "https://www.instagram.com/p/FixturePost_A1/"
    failures = [DownloadError(message) for message in (first_error, access_error) if message]
    downloader = InstagramDownloader(Settings())
    preview = httpx.Response(
        200, request=httpx.Request("GET", url),
        text='<meta property="og:image" content="https://cdn.test/preview.jpg">',
    )
    try:
        with (
            patch("app.downloader.YoutubeDL.extract_info", side_effect=failures),
            patch("app.downloader.time.sleep"),
            patch("app.downloader.instaloader.Post.from_shortcode", side_effect=LoginRequiredException) as instaloader,
            patch("app.downloader.httpx.Client") as open_graph,
            pytest.raises(PrivateMedia, match=user_message),
        ):
            open_graph.return_value.__enter__.return_value.get.return_value = preview
            await downloader.resolve(url)
        instaloader.assert_not_called()
        open_graph.assert_not_called()
    finally:
        await downloader.close()
