import logging
from unittest.mock import MagicMock, patch

import pytest
from aiogram.types import Update

from app import admin, worker
from app.bot import create_dispatcher
from app.db import SCHEMA
from app.config import Settings
from app.downloader import InstagramDownloader
from app.errors import UnsupportedMedia
from yt_dlp.utils import DownloadError
from test_admin_panel import _make_bot, _make_callback, _settings


@pytest.mark.asyncio
@pytest.mark.parametrize('action',['users','watchedusers','searchuser','viewuser:777',
                                   'watchuser:777','unwatchuser:777','userhistory:777'])
async def test_retired_archive_callbacks_never_access_database(monkeypatch,action):
    pool=MagicMock()
    bot=_make_bot()
    dispatcher=create_dispatcher(_settings(monkeypatch),pool)
    await dispatcher.feed_update(bot,Update(update_id=880,callback_query=_make_callback('admin:'+action)))
    pool.acquire.assert_not_called()
    answers=[call.args[0] for call in bot.call_args_list if call.args[0].__class__.__name__=='AnswerCallbackQuery']
    assert answers and 'eskirgan' in answers[-1].text


def test_admin_menu_and_worker_have_no_archive_entry_points():
    buttons=[b.callback_data for row in admin._main_menu_markup().inline_keyboard for b in row]
    assert 'admin:users' not in buttons
    assert not hasattr(worker,'record_download_if_watched')


def test_privacy_migration_drops_both_legacy_archive_tables_without_recreating_them():
    for table in ('mediahub_download_history','mediahub_watched_users'):
        assert f'DROP TABLE IF EXISTS {table};' in SCHEMA
        assert f'CREATE TABLE IF NOT EXISTS {table}' not in SCHEMA


@pytest.mark.asyncio
async def test_thumbnail_recovery_and_resolve_cache_do_not_log_source_identifiers(caplog):
    source = "https://instagram.com/p/PRIVATE_SHORTCODE/?igsh=PRIVATE_TRACKING"
    downloader = InstagramDownloader(Settings(), metadata_only=True)
    downloader._extract_info = MagicMock(return_value=({
        "thumbnails": [{"url": "https://cdn.test/photo.jpg"}],
    }, False))
    try:
        with caplog.at_level(logging.INFO, logger="app.downloader"):
            assert (await downloader.resolve(source)).items
            assert (await downloader.resolve(source)).items
        assert "media_recovered_from_thumbnails" in caplog.text
        assert "media_resolve_cache_hit" in caplog.text
        assert "PRIVATE_SHORTCODE" not in caplog.text
        assert "PRIVATE_TRACKING" not in caplog.text
        assert source not in caplog.text
    finally:
        await downloader.close()


@pytest.mark.parametrize("open_graph_succeeds", [False, True])
def test_extraction_fallbacks_do_not_log_source_urls(caplog, open_graph_succeeds):
    source = "https://instagram.com/p/PRIVATE_SHORTCODE/?igsh=PRIVATE_TRACKING"
    downloader = InstagramDownloader(Settings())
    recovered = {"url": "https://cdn.test/photo.jpg", "ext": "jpg"}
    with (
        caplog.at_level(logging.INFO, logger="app.downloader"),
        patch("app.downloader.YoutubeDL.extract_info", side_effect=DownloadError("No video formats found")),
        patch.object(downloader, "_extract_via_instaloader", side_effect=UnsupportedMedia("unavailable")),
        patch.object(downloader, "_extract_open_graph", return_value=recovered,
            side_effect=None if open_graph_succeeds else UnsupportedMedia("unavailable")),
    ):
        if open_graph_succeeds:
            assert downloader._extract_info(source) == (recovered, True)
        else:
            with pytest.raises(DownloadError):
                downloader._extract_info(source)
    assert "instaloader_failed_trying_open_graph" in caplog.text
    assert "PRIVATE_SHORTCODE" not in caplog.text
    assert "PRIVATE_TRACKING" not in caplog.text
