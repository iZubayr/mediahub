from unittest.mock import MagicMock, patch

import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import UnsupportedMedia


def video(name, **extra):
    return {
        "id": "same-slide", "url": f"https://scontent.cdninstagram.com/{name}.mp4",
        "ext": "mp4", "vcodec": "h264", **extra,
    }


@pytest.mark.parametrize("parent_codec", [None, "unknown", "none"])
def test_confirmed_audio_beats_unknown_or_silent_preselected_file(parent_codec):
    entry = video("selected", acodec=parent_codec, height=1080, formats=[
        video("unknown", height=2160),
        video("audible", acodec="aac", height=720),
    ])
    item = InstagramDownloader(Settings())._to_media_item(entry, index=1)
    assert item.url.endswith("/audible.mp4")
    assert item.height == 720


def test_unknown_high_resolution_does_not_beat_confirmed_audio():
    item = InstagramDownloader(Settings())._to_media_item({"formats": [
        video("unknown", height=2160), video("audible", acodec="aac", height=720),
    ]}, index=1)
    assert item.url.endswith("/audible.mp4")


def test_actual_tracks_detect_silent_file_even_when_extractor_claims_audio():
    downloader = InstagramDownloader(Settings())
    entry = video("muted", acodec="aac", formats=[video("audible", acodec="aac")])
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True]) as probe,
        patch.object(downloader, "_extract_audio_retry") as retry,
    ):
        items = downloader._audio_checked_items("https://instagram.com/reel/example/", [entry])
    assert items[0].url.endswith("/audible.mp4") and items[0].has_audio is True
    assert probe.call_count == 2
    retry.assert_not_called()


def test_muted_unknown_progressive_is_recovered_by_fresh_extraction():
    downloader = InstagramDownloader(Settings())
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True]),
        patch.object(downloader, "_extract_audio_retry", return_value=[video("audible")]) as retry,
    ):
        items = downloader._audio_checked_items(
            "https://instagram.com/reel/example/", [video("muted")],
        )
    assert items[0].url.endswith("/audible.mp4") and items[0].has_audio is True
    retry.assert_called_once()


def test_recovery_does_not_reintroduce_parent_formats_or_stale_dimensions():
    downloader = InstagramDownloader(Settings())
    entry = video("muted", width=2160, height=3840, filesize=9000, formats=[
        video("audible", acodec="aac"),
    ])
    with patch("app.downloader.probe_mp4_audio", return_value=True):
        item = downloader._audio_checked_items("https://instagram.com/reel/example/", [entry])[0]
    assert item.url.endswith("/audible.mp4")
    assert item.width is None and item.size is None


@pytest.mark.asyncio
async def test_unrecoverable_muted_mp4_is_not_delivered_or_resolve_cached():
    downloader = InstagramDownloader(Settings())
    with (
        patch.object(downloader, "_extract_info", return_value=(video("muted"), False)),
        patch.object(downloader, "_extract_audio_retry", return_value=[]),
        patch("app.downloader.probe_mp4_audio", return_value=False),
    ):
        with pytest.raises(UnsupportedMedia, match="Ovozsiz fayl yuborilmadi"):
            await downloader.resolve("https://instagram.com/reel/example/")
    assert not downloader._resolve_cache


def test_video_tagged_none_without_advertised_audio_still_requires_recovery():
    downloader = InstagramDownloader(Settings())
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True]),
        patch.object(downloader, "_extract_audio_retry", return_value=[
            video("recovered", acodec="none"),
        ]) as retry,
    ):
        item = downloader._audio_checked_items(
            "https://instagram.com/reel/example/", [video("muted-by-instagram", acodec="none")],
        )[0]
    assert item.has_audio is True and item.url.endswith("/recovered.mp4")
    retry.assert_called_once()


@pytest.mark.asyncio
async def test_deployed_no_advertised_audio_case_never_succeeds_or_enters_resolve_cache():
    downloader = InstagramDownloader(Settings())
    with (
        patch.object(downloader, "_extract_info", return_value=(
            video("muted-by-instagram", acodec="none"), False,
        )),
        patch("app.downloader.probe_mp4_audio", return_value=False),
        patch.object(downloader, "_extract_audio_retry", return_value=[]) as retry,
        pytest.raises(UnsupportedMedia, match="Ovozsiz fayl yuborilmadi"),
    ):
        await downloader.resolve("https://instagram.com/reel/DYLJswpTdaz/")
    retry.assert_called_once()
    assert not downloader._resolve_cache


def test_alternative_with_misleading_none_codec_is_probed_before_discarding():
    downloader = InstagramDownloader(Settings())
    entry = video("muted", acodec="none", formats=[video("audible", acodec="none")])
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True]),
        patch.object(downloader, "_extract_audio_retry") as retry,
    ):
        item = downloader._audio_checked_items("https://instagram.com/reel/example/", [entry])[0]
    assert item.has_audio is True and item.url.endswith("/audible.mp4")
    retry.assert_not_called()


def test_none_codec_recovery_probes_at_most_two_distinct_video_candidates():
    downloader = InstagramDownloader(Settings())
    entry = video("already-checked", acodec="none", formats=[
        video("audio-only", vcodec="none", acodec="aac"),
        video("manifest", acodec="aac", protocol="m3u8_native"),
        video("first", acodec="none"),
        video("first", acodec="none"),
        video("second", acodec="none"),
        video("third", acodec="none"),
    ])
    with patch("app.downloader.probe_mp4_audio", side_effect=[False, None]) as probe:
        result = downloader._find_audible_item(entry, 1, {entry["url"]})
    assert result is None
    assert [call.args[0].rsplit("/", 1)[-1] for call in probe.call_args_list] == [
        "first.mp4", "second.mp4",
    ]


def test_server_vp9_dash_variants_do_not_exhaust_budget_before_audible_progressive():
    downloader = InstagramDownloader(Settings())
    entry = video("dash-selected", acodec="none", vcodec="vp9",
                  format_id="dash-highest", height=1920, formats=[
        video("dash-other", acodec="none", vcodec="vp9",
              format_id="dash-other", height=1920),
        video("dash-third", acodec="none", vcodec="vp9",
              format_id="dash-third", height=1280, tbr=2000),
        video("progressive", acodec="none", vcodec=None,
              format_id="890455660802978v-0", height=1280),
    ])
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True]) as probe,
        patch.object(downloader, "_extract_audio_retry") as retry,
    ):
        item = downloader._audio_checked_items(
            "https://instagram.com/reel/Dbog9GhMYRA/", [entry],
        )[0]
    assert item.has_audio is True and item.url.endswith("/progressive.mp4")
    assert [call.args[0].rsplit("/", 1)[-1] for call in probe.call_args_list] == [
        "dash-selected.mp4", "progressive.mp4",
    ]
    retry.assert_not_called()


def test_switching_format_does_not_inherit_parent_dash_format_id():
    entry = video("dash", format_id="dash-parent")
    selected = video("progressive")
    assert "format_id" not in InstagramDownloader._with_format(entry, selected)


@pytest.mark.parametrize("formats_key", ["formats", "requested_formats"])
def test_separate_audio_prevents_treating_video_only_track_as_silent_original(formats_key):
    downloader = InstagramDownloader(Settings())
    entry = video("video-only", acodec="none", **{formats_key: [
        video("audio-only", vcodec="none", acodec="aac", ext="m4a"),
    ]})
    with (
        patch("app.downloader.probe_mp4_audio", return_value=False),
        patch.object(downloader, "_extract_audio_retry", return_value=[]),
        pytest.raises(UnsupportedMedia),
    ):
        downloader._audio_checked_items("https://instagram.com/reel/example/", [entry])


@pytest.mark.parametrize("codec", [None, "none"])
def test_story_missing_audio_never_uses_public_anonymous_recovery(codec):
    downloader = InstagramDownloader(Settings())
    with (
        patch("app.downloader.probe_mp4_audio", return_value=False),
        patch.object(downloader, "_extract_audio_retry") as retry,
        pytest.raises(UnsupportedMedia),
    ):
        downloader._audio_checked_items(
            "https://instagram.com/stories/person/123/", [video("muted", acodec=codec)],
        )
    retry.assert_not_called()


def test_unavailable_probe_is_not_claimed_as_verified_audio():
    downloader = InstagramDownloader(Settings())
    with patch("app.downloader.probe_mp4_audio", return_value=None):
        item = downloader._audio_checked_items(
            "https://instagram.com/reel/example/", [video("unknown")],
        )[0]
    assert item.has_audio is None


def test_album_recovery_matches_slide_id_instead_of_position():
    downloader = InstagramDownloader(Settings())
    original = [video("first", id="1"), video("second", id="2")]
    recovered = [video("second-fixed", id="2"), video("first-fixed", id="1")]
    with (
        patch("app.downloader.probe_mp4_audio", side_effect=[False, True, False, True]),
        patch.object(downloader, "_extract_audio_retry", return_value=recovered) as retry,
    ):
        items = downloader._audio_checked_items("https://instagram.com/p/example/", original)
    assert [item.url.rsplit("/", 1)[-1] for item in items] == ["first-fixed.mp4", "second-fixed.mp4"]
    retry.assert_called_once()


def test_album_recovery_never_substitutes_unrelated_slide():
    downloader = InstagramDownloader(Settings())
    with (
        patch("app.downloader.probe_mp4_audio", return_value=False),
        patch.object(downloader, "_extract_audio_retry", return_value=[video("other", id="3")]),
        pytest.raises(UnsupportedMedia),
    ):
        downloader._audio_checked_items(
            "https://instagram.com/p/example/", [video("first", id="1"), video("second", id="2")],
        )


def test_audio_retry_uses_anonymous_ipv4_and_never_loads_cookie_file():
    downloader = InstagramDownloader(Settings())
    downloader._cookie_file = "must-not-be-read"
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    ydl.extract_info.return_value = video("audible")
    with (
        patch("app.downloader.YoutubeDL", return_value=ydl) as factory,
        patch("app.downloader.load_instagram_cookies") as cookies,
    ):
        assert len(downloader._extract_audio_retry("https://instagram.com/reel/example/")) == 1
    options = factory.call_args.args[0]
    assert options["source_address"] == "0.0.0.0"
    assert "cookiefile" not in options
    cookies.assert_not_called()


def test_failed_audio_retry_does_not_leak_provider_diagnostics(caplog):
    downloader = InstagramDownloader(Settings())
    with patch("app.downloader.YoutubeDL.extract_info", side_effect=DownloadError("secret-signed-url")):
        assert downloader._extract_audio_retry("https://instagram.com/reel/example/") == []
    assert "secret-signed-url" not in caplog.text
