from unittest.mock import AsyncMock, MagicMock, patch

from instaloader.exceptions import LoginRequiredException
import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import AuthenticationRequired, InvalidInstagramUrl, MediaNotFound
from app.instagram_session import require_story_session
from app.models import DownloadJob
from app.validation import validate_instagram_url


@pytest.fixture(autouse=True)
def _force_instaloader_fallback(monkeypatch):
    monkeypatch.setattr(InstagramDownloader, "_extract_story_ytdlp", MagicMock(side_effect=DownloadError("web client failed")))


@pytest.fixture
def cookies(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\ttest-session\n")
    return path


@pytest.mark.parametrize("is_video", [False, True])
@pytest.mark.asyncio
async def test_specific_story_returns_only_requested_photo_or_video(cookies, is_video):
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True))
    wanted = MagicMock(mediaid=123, is_video=is_video, url="https://cdn.test/story.jpg", video_url="https://cdn.test/story.mp4")
    other = MagicMock(mediaid=456, is_video=True, video_url="https://cdn.test/other.mp4")
    story = MagicMock()
    story.get_items.return_value = [other, wanted]
    loader = MagicMock()
    loader.get_stories.return_value = [story]
    original = cookies.read_bytes()
    with patch("app.downloader.instaloader.Instaloader", return_value=loader), patch(
        "app.downloader.instaloader.Profile.from_username", return_value=MagicMock(userid=42)
    ):
        result = await downloader.resolve("https://www.instagram.com/stories/person/123/")
    assert len(result.items) == 1
    assert result.items[0].media_type == ("video" if is_video else "photo")
    assert result.items[0].url == (wanted.video_url if is_video else wanted.url)
    assert "cookie" not in {k.lower() for k in result.items[0].headers}
    loader.get_stories.assert_called_once_with(userids=[42])
    loader.close.assert_called_once()
    assert cookies.read_bytes() == original


def test_missing_story_does_not_download_other_stories(cookies):
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True))
    story = MagicMock()
    story.get_items.return_value = [MagicMock(mediaid=456)]
    loader = MagicMock()
    loader.get_stories.return_value = [story]
    with patch("app.downloader.instaloader.Instaloader", return_value=loader), patch(
        "app.downloader.instaloader.Profile.from_username", return_value=MagicMock(userid=42)
    ), pytest.raises(MediaNotFound):
        downloader._extract_story("https://www.instagram.com/stories/person/123/")


async def test_username_story_link_returns_all_active_media(cookies):
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True))
    story = MagicMock()
    story.get_items.return_value = [
        MagicMock(mediaid=1, is_video=False, url="https://cdn.test/1.jpg"),
        MagicMock(mediaid=2, is_video=True, video_url="https://cdn.test/2.mp4"),
    ]
    loader = MagicMock()
    loader.get_stories.return_value = [story]
    with patch("app.downloader.instaloader.Instaloader", return_value=loader), patch(
        "app.downloader.instaloader.Profile.from_username", return_value=MagicMock(userid=42)
    ):
        result = await downloader.resolve("https://www.instagram.com/stories/fixture_profile/")
    assert [item.media_type for item in result.items] == ["photo", "video"]


async def test_username_story_with_rejected_session_requires_login(cookies):
    settings = Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True)
    downloader = InstagramDownloader(settings)
    with (
        patch("app.downloader.instaloader.Profile.from_username", side_effect=LoginRequiredException()),
        pytest.raises(AuthenticationRequired, match="Instagram sessiyasi ishlamayapti"),
    ):
        await downloader.resolve("https://www.instagram.com/stories/fixture_profile/")


@pytest.mark.parametrize("kind", ["missing", "expired", "empty", "wrong-domain", "malformed"])
def test_cookie_errors_are_safe_and_actionable(tmp_path, kind):
    path = tmp_path / "cookies.txt"
    if kind != "missing":
        domain = ".example.com" if kind == "wrong-domain" else ".instagram.com"
        expiry = 1 if kind == "expired" else 2147483647
        value = "" if kind == "empty" else "SECRET-NEVER-LOG"
        path.write_text(f"# Netscape HTTP Cookie File\n{domain}\tTRUE\t/\tTRUE\t{expiry}\tsessionid\t{value}\n" if kind != "malformed" else "SECRET-NEVER-LOG")
    with pytest.raises(AuthenticationRequired) as error:
        require_story_session(str(path))
    assert "SECRET-NEVER-LOG" not in str(error.value)


def test_session_cookie_with_zero_expiry_is_supported(cookies):
    cookies.write_text(cookies.read_text().replace("2147483647", "0"))
    assert any(c.name == "sessionid" for c in require_story_session(str(cookies)))


def test_real_instaloader_loads_minimal_cookie_session(cookies):
    import instaloader

    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True))
    with patch("app.downloader.instaloader.Profile.from_username", return_value=MagicMock(userid=42)), patch.object(
        instaloader.Instaloader, "get_stories", return_value=[]
    ), pytest.raises(MediaNotFound):
        downloader._extract_story("https://instagram.com/stories/person/123/")


@pytest.mark.asyncio
async def test_cookie_story_path_is_disabled_by_default(cookies):
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies)))
    with patch.object(downloader, "_extract_info") as extraction, pytest.raises(
        AuthenticationRequired, match="Public story",
    ):
        await downloader.resolve("https://instagram.com/stories/person/123/")
    assert downloader._cookie_file == ""
    extraction.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_admin_story_cannot_reuse_cached_session_media(monkeypatch):
    from app import worker

    cached = AsyncMock()
    monkeypatch.setattr(worker, "load_cached_media", cached)
    downloader = MagicMock(resolve=AsyncMock(), cleanup=AsyncMock())
    queue = MagicMock(acknowledge=AsyncMock(), touch=AsyncMock())
    job = DownloadJob.create(user_id=5, chat_id=5, status_message_id=1,
        source_url="https://instagram.com/stories/person/123/")
    with patch("app.worker.update_status", AsyncMock()) as status:
        await worker.process_job(MagicMock(), MagicMock(), queue,
            MagicMock(release_job_slot=AsyncMock()), downloader, Settings(ADMIN_IDS="5"), job)
    cached.assert_not_awaited()
    downloader.resolve.assert_not_awaited()
    assert "Public story" in status.call_args.args[-1]


@pytest.mark.parametrize("url", [
    "https://www.instagram.com/stories/", "https://www.instagram.com/stories/user/no-id/",
    "https://www.instagram.com/stories/user/123/more", "https://instagram.com:8080/stories/user/123/",
    "https://secret@instagram.com/stories/user/123/", "https://instagram.com/p/",
])
def test_malformed_story_and_post_urls_rejected(url):
    with pytest.raises(InvalidInstagramUrl):
        validate_instagram_url(url, allow_stories=True)


@pytest.mark.asyncio
async def test_worker_rechecks_admin_permission_before_resolving_story():
    from app.worker import process_job

    downloader = MagicMock(resolve=AsyncMock(), cleanup=AsyncMock())
    queue = MagicMock(acknowledge=AsyncMock())
    limiter = MagicMock(release_job_slot=AsyncMock())
    job = DownloadJob.create(user_id=7, chat_id=7, status_message_id=1, source_url="https://instagram.com/stories/person/123/")
    with patch("app.worker.update_status", AsyncMock()) as status:
        await process_job(MagicMock(), MagicMock(), queue, limiter, downloader, Settings(ADMIN_IDS="5"), job)
    downloader.resolve.assert_not_awaited()
    assert "admin" in status.call_args.args[-1].lower()
    limiter.release_job_slot.assert_not_awaited()
