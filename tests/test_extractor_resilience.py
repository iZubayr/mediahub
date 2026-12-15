import traceback
from unittest.mock import MagicMock, PropertyMock, patch

import httpx
import pytest
from yt_dlp.utils import DownloadError

from app.config import Settings
from app.downloader import InstagramDownloader, _optional_thumbnail
from app.errors import MediaNotFound, MediaTooLarge, PrivateMedia, UnsupportedMedia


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
        assert client.params['socket_timeout'] == 4
        assert client.params['retries'] == client.params['extractor_retries'] == 0
        return {'url':'https://scontent.cdninstagram.com/video.mp4','ext':'mp4'}
    with patch('app.downloader.YoutubeDL.extract_info',autospec=True,side_effect=extract):
        info,partial=downloader._extract_info(f'https://{host}/reel/Example/')
    assert info['ext']=='mp4' and not partial
    assert observed==[('https://www.instagram.com/reel/Example/',{'Instagram'})]


def test_exhausted_extractor_fallbacks_are_an_expected_unavailable_result(caplog):
    caplog.set_level("INFO", logger="app.downloader")
    downloader=InstagramDownloader(Settings())
    with (
        patch('app.downloader.YoutubeDL.extract_info',side_effect=DownloadError('There is no video in this post')),
        patch.object(downloader,'_extract_via_instaloader',side_effect=UnsupportedMedia('No media')),
        patch.object(downloader,'_extract_open_graph',side_effect=UnsupportedMedia('No public metadata')),
        pytest.raises(DownloadError),
    ):
        downloader._extract_info('https://instagram.com/reel/Example/')
    records=[record for record in caplog.records if record.msg.startswith('all_fallbacks_exhausted')]
    assert len(records)==1 and records[0].levelname == "INFO"
    assert not hasattr(records[0], "fault_type")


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
@pytest.mark.parametrize("metadata_only", [False, True])
@pytest.mark.parametrize("missing", [None, {}, "unavailable"])
async def test_missing_extractor_slide_never_becomes_a_complete_or_cached_album(metadata_only, missing):
    downloader = InstagramDownloader(Settings(), metadata_only=metadata_only)
    source_url = "https://instagram.com/p/example/"
    info = {"entries": [
        {"url": "https://cdn.test/first.jpg", "ext": "jpg"},
        missing,
        {"url": "https://cdn.test/last.jpg", "ext": "jpg"},
    ]}
    try:
        with patch.object(downloader, "_extract_info", return_value=(info, False)):
            with pytest.raises(UnsupportedMedia):
                await downloader.resolve(source_url)
        assert not downloader._resolve_cache
    finally:
        await downloader.close()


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


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata_only", [True, False])
async def test_inline_reuses_only_exclusive_healthy_anonymous_sessions(monkeypatch, metadata_only):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=''), metadata_only=metadata_only)
    clients = []
    def create(*args):
        client = MagicMock()
        client._mediahub_failed = False
        clients.append(client)
        return client
    monkeypatch.setattr(downloader, '_metadata_client', create)
    url = 'https://www.instagram.com/reel/Example/'
    with downloader._extraction_client({}, url) as first:
        pass
    with downloader._extraction_client({}, url) as reused:
        assert reused is first
    barrier = Barrier(2)
    def lease():
        with downloader._extraction_client({}, url) as client:
            barrier.wait(timeout=5)
            return id(client)
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert len(set(executor.map(lambda _: lease(), range(2)))) == 2
    assert len(downloader._metadata_sessions) == 2
    await downloader.close()
    assert not downloader._metadata_sessions
    assert all(client.close.call_count == 1 for client in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata_only", [True, False])
async def test_failed_or_expired_anonymous_session_is_discarded(monkeypatch, metadata_only):
    import app.downloader as module
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=''), metadata_only=metadata_only)
    clients = []
    def create(*args):
        client = MagicMock()
        client._mediahub_failed = False
        clients.append(client)
        return client
    monkeypatch.setattr(downloader, '_metadata_client', create)
    clock = [100.0]
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    url = 'https://www.instagram.com/reel/Example/'
    with downloader._extraction_client({}, url) as failed:
        failed._mediahub_failed = True
    assert failed.close.call_count == 1 and not downloader._metadata_sessions
    with downloader._extraction_client({}, url) as expired:
        pass
    clock[0] += 601
    with downloader._extraction_client({}, url) as fresh:
        assert fresh is not expired and fresh is not failed
    assert expired.close.call_count == 1
    await downloader.close()


@pytest.mark.parametrize("metadata_only", [True, False])
def test_owner_session_is_never_reused_by_inline_pool(monkeypatch, metadata_only):
    downloader = InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=''), metadata_only=metadata_only)
    downloader._cookie_file = 'owner-session'
    factory = MagicMock()
    monkeypatch.setattr(downloader, '_metadata_client', factory)
    with downloader._extraction_client({}, 'https://www.instagram.com/reel/Example/'):
        pass
    assert not downloader._metadata_sessions
    factory.return_value.__exit__.assert_called_once()


def test_inline_selects_small_cover_without_reducing_delivered_photo_quality():
    info = {'url':'https://scontent.cdninstagram.com/full.jpg','ext':'jpg',
            'thumbnail':'https://scontent.cdninstagram.com/full.jpg',
            'thumbnails':[{'url':'https://scontent.cdninstagram.com/tiny.jpg','width':64,'height':64},
                          {'url':'https://scontent.cdninstagram.com/small.jpg','width':320,'height':320},
                          {'url':'https://scontent.cdninstagram.com/full.jpg','width':1080,'height':1080}]}
    normal = InstagramDownloader(Settings())._to_media_item(info,index=1)
    small = InstagramDownloader(Settings(),metadata_only=True)._to_media_item(info,index=1)
    assert normal.thumbnail_url.endswith('/full.jpg')
    assert small.thumbnail_url.endswith('/small.jpg')
    assert small.url == normal.url == info['url']


@pytest.mark.asyncio
async def test_public_audio_alternatives_are_bounded_and_clone_headers_independently():
    from app.downloader import ResolveResult
    downloader=InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=''),metadata_only=True)
    entries=[]
    for index in range(20):
        entries.append({'id':str(index),'url':f'https://scontent.cdninstagram.com/{index}-main.mp4',
                        'ext':'mp4','vcodec':'h264','http_headers':{'Referer':'https://instagram.com/'},
                        'formats':[{'url':f'https://scontent.cdninstagram.com/{index}-{number}.mp4',
                                    'ext':'mp4','vcodec':'h264'} for number in range(4)]})
    result=await downloader._resolve_result('https://instagram.com/p/Album/',{'entries':entries},False)
    assert sum(map(len,result.audio_alternatives.values()))==32
    for index, alternatives in result.audio_alternatives.items():
        assert len(alternatives)<=2
        assert all(candidate.url!=result.items[index-1].url for candidate in alternatives)
        assert all(f'/{index-1}-' in candidate.url for candidate in alternatives)
    cloned=downloader._clone_result(result)
    cloned.audio_alternatives[1][0].headers['secret']='mutation'
    assert 'secret' not in result.audio_alternatives[1][0].headers
    await downloader.close()


@pytest.mark.asyncio
async def test_warm_session_only_initializes_the_anonymous_instagram_extractor(monkeypatch):
    downloader=InstagramDownloader(Settings(INSTAGRAM_COOKIES_FILE=''),metadata_only=True)
    client=MagicMock()
    client._mediahub_failed=False
    monkeypatch.setattr(downloader,'_metadata_client',MagicMock(return_value=client))
    assert downloader.warm_session()
    client.get_info_extractor.assert_called_once_with('Instagram')
    client.get_info_extractor.return_value.initialize.assert_called_once()
    client.extract_info.assert_not_called()
    downloader._cookie_file='owner-session'
    assert not downloader.warm_session()
    assert client.get_info_extractor.call_count==1
    await downloader.close()


@pytest.mark.parametrize("selected_size", [{"filesize": 2 * 1024 * 1024}, {"filesize_approx": 2 * 1024 * 1024}])
async def test_resolve_chooses_complete_video_within_cap(selected_size):
    url = "https://www.instagram.com/p/FixturePost_A1/"
    smaller = {"url": "https://cdn.test/small.mp4", "ext": "mp4", "acodec": "aac",
               "height": 480, "filesize": 1024 * 1024}
    larger = {"url": "https://cdn.test/large.mp4", "ext": "mp4", "acodec": "aac",
              "height": 1080, **selected_size}
    downloader = InstagramDownloader(Settings(MAX_MEDIA_SIZE_MB=1))
    with patch("app.downloader.YoutubeDL.extract_info", return_value={**larger, "formats": [larger, smaller]}):
        result = await downloader.resolve(url)
    assert [(item.url, item.height, item.size) for item in result.items] == [
        (smaller["url"], 480, 1024 * 1024),
    ]


async def test_resolve_rejects_video_when_all_direct_formats_exceed_cap():
    larger = {"url": "https://cdn.test/large.mp4", "ext": "mp4", "acodec": "aac", "filesize": 2 * 1024 * 1024}
    downloader = InstagramDownloader(Settings(MAX_MEDIA_SIZE_MB=1))
    with (
        patch("app.downloader.YoutubeDL.extract_info", return_value={**larger, "formats": [larger]}),
        pytest.raises(MediaTooLarge),
    ):
        await downloader.resolve("https://www.instagram.com/reel/example/")


async def test_login_redirect_from_open_graph_never_sends_the_login_page_image():
    url = "https://www.instagram.com/p/FixturePost_A1/"
    downloader = InstagramDownloader(Settings())
    login = httpx.Response(
        200, request=httpx.Request("GET", "https://www.instagram.com/accounts/login/"),
        text='<meta property="og:image" content="https://cdn.test/login-page.jpg">',
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.return_value = login
    with (
        patch("app.downloader.YoutubeDL.extract_info", side_effect=DownloadError("No video formats found")),
        patch.object(downloader, "_extract_via_instaloader", side_effect=UnsupportedMedia("No public media")),
        patch("app.downloader.httpx.Client", return_value=client),
        pytest.raises(PrivateMedia, match="login talab qilinmoqda"),
    ):
        await downloader.resolve(url)


def test_anonymous_worker_closes_client_if_account_cookie_appears(monkeypatch):
    from types import SimpleNamespace
    downloader = InstagramDownloader(Settings(_env_file=None, INSTAGRAM_COOKIES_FILE=""))
    client = MagicMock()
    client._mediahub_failed = False
    client.cookiejar = [SimpleNamespace(name="sessionid")]
    monkeypatch.setattr(downloader, "_metadata_client", lambda *_: client)
    with downloader._extraction_client({}, "https://www.instagram.com/p/Example/"):
        pass
    assert not downloader._metadata_sessions
    client.close.assert_called_once()
