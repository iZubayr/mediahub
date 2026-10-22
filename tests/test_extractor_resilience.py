import traceback
from unittest.mock import MagicMock, PropertyMock, patch

import httpx
import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import InstagramDownloader, _optional_thumbnail
from app.errors import MediaNotFound, UnsupportedMedia


def _open_graph(downloader, html):
    response = httpx.Response(
        200, text=html,
        request=httpx.Request("GET", "https://www.instagram.com/p/example/"),
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.return_value = response
    return patch("app.downloader.httpx.Client", return_value=client)


def test_open_graph_video_does_not_include_its_preview_or_alternate_tags():
    downloader = InstagramDownloader(Settings())
    with _open_graph(downloader, """
        <meta property="og:video" content="http://cdn.test/video.mp4">
        <meta property="og:video:secure_url" content="https://cdn.test/video.mp4">
        <meta name="twitter:player:stream" content="https://cdn.test/video-alt.mp4">
        <meta property="og:image" content="https://cdn.test/cover.jpg">
    """):
        info = downloader._extract_open_graph("https://www.instagram.com/reel/example/")
    assert info["url"] == "https://cdn.test/video.mp4"
    assert "entries" not in info
    assert downloader._to_media_item(info, index=1).thumbnail_url == 'https://cdn.test/cover.jpg'


@pytest.mark.parametrize('host', ['www.instagram.com','instagram.com','instagr.am','www.instagr.am'])
def test_inline_metadata_handles_media_aliases_without_loading_other_sites(host):
    downloader = InstagramDownloader(Settings(), metadata_only=True)
    observed=[]
    def extract(client,url,**kwargs):
        observed.append((url,set(client._ies)))
        return {'url':'https://scontent.cdninstagram.com/video.mp4','ext':'mp4'}
    with patch('app.downloader.YoutubeDL.extract_info',autospec=True,side_effect=extract):
        info,partial=downloader._extract_info(f'https://{host}/reel/Example/')
    assert info['ext']=='mp4' and not partial
    assert observed==[('https://www.instagram.com/reel/Example/',{'Instagram'})]


def test_exhausted_extractor_fallbacks_attach_actual_exception_class(caplog):
    downloader=InstagramDownloader(Settings())
    with (
        patch('app.downloader.YoutubeDL.extract_info',side_effect=DownloadError('There is no video in this post')),
        patch.object(downloader,'_extract_via_instaloader',side_effect=UnsupportedMedia('No media')),
        patch.object(downloader,'_extract_open_graph',side_effect=UnsupportedMedia('No public metadata')),
        pytest.raises(DownloadError),
    ):
        downloader._extract_info('https://instagram.com/reel/Example/')
    records=[record for record in caplog.records if record.msg.startswith('all_fallbacks_exhausted')]
    assert len(records)==1 and records[0].fault_type is DownloadError


def test_video_thumbnail_is_preserved_when_selecting_a_different_format():
    item = InstagramDownloader(Settings())._to_media_item({
        'id':'video','thumbnails':[{'url':'https://scontent.cdninstagram.com/small.jpg'},
                                  {'url':'https://scontent.cdninstagram.com/cover.jpg'}],
        'formats':[{'url':'https://scontent.cdninstagram.com/video.mp4','ext':'mp4',
                    'vcodec':'h264','acodec':'aac'}],
    }, index=1)
    assert item.media_type == 'video' and item.thumbnail_url.endswith('/cover.jpg')


def test_failed_optional_preview_does_not_block_a_video_download():
    post = MagicMock()
    type(post).url = PropertyMock(side_effect=RuntimeError('Lazy preview lookup failed'))
    assert _optional_thumbnail(post, 'url') is None


def test_open_graph_image_alias_is_not_reported_as_another_carousel_slide():
    downloader = InstagramDownloader(Settings())
    with _open_graph(downloader, """
        <meta property="og:image" content="https://cdn.test/photo.jpg">
        <meta name="twitter:image" content="https://cdn.test/photo-small.jpg">
    """):
        info = downloader._extract_open_graph("https://www.instagram.com/p/example/")
    assert info["url"] == "https://cdn.test/photo.jpg"
    assert "entries" not in info


def test_open_graph_skips_unusable_metadata_before_choosing_a_fallback():
    downloader = InstagramDownloader(Settings())
    with _open_graph(downloader, """
        <meta property="og:video:secure_url" content="javascript:unsupported">
        <meta property="og:video" content="https://cdn.test/video.mp4">
    """):
        info = downloader._extract_open_graph("https://www.instagram.com/p/example/")
    assert info["url"] == "https://cdn.test/video.mp4"


@pytest.mark.parametrize("stage", ["sidecar", "video"])
def test_instaloader_lazy_failure_reaches_open_graph_and_closes_session(stage, caplog):
    downloader = InstagramDownloader(Settings())
    loader = MagicMock()
    post = MagicMock(typename="GraphSidecar" if stage == "sidecar" else "GraphVideo")
    secret_error = RuntimeError("sensitive-signed-media-url")
    if stage == "sidecar":
        def nodes():
            yield MagicMock(is_video=False, display_url="https://cdn.test/first.jpg")
            raise secret_error
        post.get_sidecar_nodes.side_effect = nodes
    else:
        post.is_video = True
        type(post).video_url = PropertyMock(side_effect=secret_error)
    recovered = {"url": "https://cdn.test/fallback.jpg", "ext": "jpg"}
    with (
        patch("app.downloader.YoutubeDL.extract_info", side_effect=DownloadError("No video formats found")),
        patch("app.downloader.instaloader.Instaloader", return_value=loader),
        patch("app.downloader.instaloader.Post.from_shortcode", return_value=post),
        patch.object(downloader, "_extract_open_graph", return_value=recovered) as fallback,
    ):
        info, partial = downloader._extract_info("https://instagram.com/p/example/")
    assert info == recovered and partial
    fallback.assert_called_once()
    loader.close.assert_called_once()
    assert "sensitive-signed-media-url" not in caplog.text


def test_instaloader_missing_slide_does_not_claim_a_complete_album():
    downloader = InstagramDownloader(Settings())
    loader = MagicMock()
    post = MagicMock(typename="GraphSidecar")
    post.get_sidecar_nodes.return_value = [
        MagicMock(is_video=False, display_url="https://cdn.test/first.jpg"),
        MagicMock(is_video=True, video_url=None),
    ]
    with (
        patch("app.downloader.instaloader.Instaloader", return_value=loader),
        patch("app.downloader.instaloader.Post.from_shortcode", return_value=post),
        pytest.raises(UnsupportedMedia),
    ):
        downloader._extract_via_instaloader("https://instagram.com/p/example/")
    loader.close.assert_called_once()


def test_complete_file_replaces_preselected_video_only_track():
    item = InstagramDownloader(Settings())._to_media_item({
        "url": "https://cdn.test/silent.mp4", "ext": "mp4", "acodec": "none",
        "formats": [{"url": "https://cdn.test/complete.mp4", "ext": "mp4", "acodec": "aac"}],
    }, index=1)
    assert item.url == "https://cdn.test/complete.mp4"


def test_fallback_format_does_not_inherit_rejected_rendition_size_or_dimensions():
    item = InstagramDownloader(Settings())._to_media_item({
        "title": "example", "duration": 12, "url": "https://cdn.test/manifest.mpd",
        "filesize": 300_000_000, "width": 3840, "height": 2160,
        "formats": [{"url": "https://cdn.test/complete.mp4", "ext": "mp4", "acodec": "aac"}],
    }, index=1)
    assert item.size is None
    assert item.width is None and item.height is None
    assert item.duration == 12 and item.filename == "example.mp4"


@pytest.mark.asyncio
@pytest.mark.parametrize("info", [None, {"entries": []}, {"entries": [None]}])
async def test_empty_extractor_result_raises_media_not_found(info):
    downloader = InstagramDownloader(Settings())
    with patch.object(downloader, "_extract_info", return_value=(info, False)):
        with pytest.raises(MediaNotFound):
            await downloader.resolve("https://instagram.com/p/example/")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,partial", [("p", True), ("reel", False), ("tv", False)])
async def test_single_video_open_graph_warning_matches_url_kind(kind, partial):
    downloader = InstagramDownloader(Settings())
    with patch.object(downloader, "_extract_info", return_value=(
        {"url": "https://cdn.test/video.mp4", "ext": "mp4"}, True,
    )):
        result = await downloader.resolve(f"https://instagram.com/{kind}/example/")
    assert result.partial is partial


@pytest.mark.asyncio
async def test_mapped_extractor_error_traceback_omits_private_diagnostics():
    downloader = InstagramDownloader(Settings())
    with patch.object(downloader, "_extract_info", side_effect=DownloadError("private-session-value")):
        try:
            await downloader.resolve("https://instagram.com/p/example/")
        except Exception:
            logged = traceback.format_exc()
        else:
            pytest.fail("Expected extraction to fail")
    assert "private-session-value" not in logged


def test_extractor_libraries_do_not_print_raw_sensitive_diagnostics(capsys, caplog):
    downloader = InstagramDownloader(Settings())

    def fail(ydl, url, download=False):
        ydl.report_error("private-session-value", tb=False)

    with patch("app.downloader.YoutubeDL.extract_info", fail), pytest.raises(DownloadError):
        downloader._extract_info("https://instagram.com/p/example/")
    output = capsys.readouterr()
    assert "private-session-value" not in output.out + output.err + caplog.text


def test_instaloader_nonfatal_errors_do_not_print_raw_sensitive_diagnostics(capsys, caplog):
    downloader = InstagramDownloader(Settings())

    def post(context, shortcode):
        context.error("private-session-value")
        return MagicMock(typename="GraphImage", is_video=False, url="https://cdn.test/photo.jpg")

    with patch("app.downloader.instaloader.Post.from_shortcode", side_effect=post):
        downloader._extract_via_instaloader("https://instagram.com/p/example/")
    output = capsys.readouterr()
    assert "private-session-value" not in output.out + output.err + caplog.text
