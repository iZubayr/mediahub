from unittest.mock import MagicMock

import pytest
from aiogram.types import Update

from app import admin, worker
from app.bot import create_dispatcher
from app.db import SCHEMA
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
