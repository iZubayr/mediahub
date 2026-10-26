from unittest.mock import patch

import httpx
import pytest

from app import public_audio_recovery as recovery
from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import AudioUnavailable


SOURCE = "https://www.instagram.com/reel/Da7QuGHMIRa/"
CDN = "https://scontent.cdninstagram.com/restored.mp4?signature=private"


def page(code="Da7QuGHMIRa"):
    return (f'<meta property="og:url" content="https://instagramfix.com">'
            f'<meta property="og:video" content="/videos/{code}/1">').encode()


def run_provider(handler, source=SOURCE):
    factory = httpx.Client
    with patch.object(recovery.httpx, "Client", side_effect=lambda **kwargs:
                      factory(transport=httpx.MockTransport(handler), **kwargs)):
        return recovery.recover_video_url(source)


def test_recovers_only_matching_post_redirect_to_official_cdn():
    requests = []

    def handler(request):
        requests.append(request)
        assert not request.headers.get("cookie")
        assert not request.headers.get("authorization")
        if len(requests) == 1:
            return httpx.Response(200, content=page())
        return httpx.Response(302, headers={"Location": CDN})

    assert run_provider(handler) == CDN
    assert len(requests) == 2
    assert requests[1].headers["range"] == "bytes=0-0"


@pytest.mark.parametrize("source", ["https://instagram.com/stories/name/123/",
                                  "https://evil.example/reel/Da7QuGHMIRa/"])
def test_ineligible_source_never_contacts_provider(source):
    assert run_provider(lambda request: pytest.fail("unexpected request"), source) is None


@pytest.mark.parametrize("content", [page("other-post"), page() * 8000, b"<html>unavailable</html>",
                                     page() + b'<meta property="og:video" content="/videos/Da7QuGHMIRa/2">'],
                         ids=["wrong-post", "oversized-page", "missing-video", "multiple-slides"])
def test_rejects_wrong_post_multiple_slides_or_unbounded_page(content):
    assert run_provider(lambda request: httpx.Response(200, content=content)) is None


@pytest.mark.parametrize("location", ["http://scontent.cdninstagram.com/a.mp4", "https://127.0.0.1/a",
                                     "https://cdninstagram.com.evil.example/a", "https://example.com/a",
                                     "https://instagramfix.com/other", "https://instagramfix.com/videos/another/1"])
def test_rejects_untrusted_redirect_without_requesting_it(location):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=page()) if len(requests) == 1 else httpx.Response(
            302, headers={"Location": location})

    assert run_provider(handler) is None
    assert len(requests) == 2


def test_loop_and_network_failure_are_bounded():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=page()) if len(requests) == 1 else httpx.Response(
            302, headers={"Location": "/videos/Da7QuGHMIRa/1"})

    assert run_provider(handler) is None
    assert len(requests) == 5

    def unavailable(request):
        raise httpx.ConnectError("private response", request=request)

    assert run_provider(unavailable) is None


def muted():
    return {"url": "https://scontent.cdninstagram.com/muted.mp4", "id": "same",
            "ext": "mp4", "acodec": "none", "vcodec": "h264", "filesize": 123,
            "width": 720, "height": 1280}


def test_downloader_uses_recovery_only_after_existing_paths_fail():
    downloader = InstagramDownloader(Settings(INSTAGRAM_AUDIO_RECOVERY_PROVIDER="instagramfix"))
    with (patch("app.downloader.probe_mp4_audio", side_effect=[False, True]),
          patch.object(downloader, "_extract_audio_retry", return_value=[]),
          patch("app.downloader.recover_video_url", return_value=CDN) as provider):
        item = downloader._audio_checked_items(SOURCE, [muted()])[0]
    assert item.url == CDN and item.has_audio is True
    assert item.size is None and item.width is None
    provider.assert_called_once_with(SOURCE)


@pytest.mark.parametrize("audio", [False, None])
def test_fallback_must_have_confirmed_audio_before_delivery(audio):
    downloader = InstagramDownloader(Settings(INSTAGRAM_AUDIO_RECOVERY_PROVIDER="instagramfix"))
    with (patch("app.downloader.probe_mp4_audio", side_effect=[False, audio]),
          patch.object(downloader, "_extract_audio_retry", return_value=[]),
          patch("app.downloader.recover_video_url", return_value=CDN), pytest.raises(AudioUnavailable)):
        downloader._audio_checked_items(SOURCE, [muted()])


@pytest.mark.parametrize("enabled,entries,source,audible", [
    (False, [muted()], SOURCE, False),
    (True, [muted(), muted()], SOURCE, False),
    (True, [muted()], "https://instagram.com/stories/name/123/", False),
    (True, [muted()], SOURCE, True),
])
def test_disabled_healthy_story_and_album_paths_do_not_use_provider(enabled, entries, source, audible):
    downloader = InstagramDownloader(Settings(
        INSTAGRAM_AUDIO_RECOVERY_PROVIDER="instagramfix" if enabled else "disabled"))
    with (patch("app.downloader.probe_mp4_audio", return_value=audible),
          patch.object(downloader, "_extract_audio_retry", return_value=[]),
          patch("app.downloader.recover_video_url") as provider):
        if audible:
            downloader._audio_checked_items(source, entries)
        else:
            with pytest.raises(AudioUnavailable):
                downloader._audio_checked_items(source, entries)
    provider.assert_not_called()
