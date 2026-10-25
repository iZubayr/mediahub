from unittest.mock import patch
from time import time

import pytest

from app.config import Settings
from app.downloader import InstagramDownloader
from app.story_extractor import InstagramStoryMediaIE


@pytest.mark.parametrize("story_id,expected_types", [("123/", ["photo"]), ("124/", ["video"]), ("", ["photo", "video"])])
@pytest.mark.asyncio
async def test_web_story_extractor_keeps_photos_and_selects_exact_story(tmp_path, story_id, expected_types):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\ttest-session\n")
    payload = {"reels": {"42": {"user": {"pk": "42", "username": "person"}, "items": [
        {"pk": "123", "media_type": 1, "image_versions2": {"candidates": [{"url": "https://cdn.test/photo.jpg", "width": 1080, "height": 1920}]}},
        {"pk": "124", "media_type": 2, "video_codec": "h264", "has_audio": True, "video_versions": [{"url": "https://cdn.test/video.mp4", "width": 1080, "height": 1920}]},
    ]}}}
    for item in payload["reels"]["42"]["items"]:
        item["taken_at"] = int(time())
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=str(cookies), INSTAGRAM_STORY_COOKIES_ENABLED=True))
    with patch.object(InstagramStoryMediaIE, "_download_webpage", return_value='{"user":{"pk":"42"}}'), patch.object(
        InstagramStoryMediaIE, "_download_json", return_value=payload
    ):
        result = await downloader.resolve(f"https://www.instagram.com/stories/person/{story_id}")
    assert [i.media_type for i in result.items] == expected_types
    assert result.partial is False
    assert all(item.source_url and item.expires_at > time() for item in result.items)
