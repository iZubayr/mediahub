from unittest.mock import AsyncMock,MagicMock

import pytest
from aiogram.types import Update

from app import admin,texts
from app.bot import create_dispatcher
from app.full_music import FullMusicError
from test_admin_panel import _make_bot,_make_callback,_settings
from test_music_ui import dispatch,feed_music,finish_music


def test_text_sections_are_complete_and_do_not_expose_retired_audio_mode():
    assert {'general','downloads','music','post_audio','subscription'}<=texts.TEXT_CATEGORIES.keys()
    keys=[key for category in texts.TEXT_CATEGORIES.values() for key in category.keys]
    assert len(keys)==len(set(keys)) and set(keys)==set(texts.TEXT_DEFS_BY_KEY)
    assert 'audio_started' not in keys and 'audio_processing' not in keys
    assert 'music_not_found' in texts.TEXT_CATEGORIES['music'].keys
    assert 'full_music_not_found' in texts.TEXT_CATEGORIES['music'].keys


@pytest.mark.asyncio
async def test_music_category_lists_just_its_own_editable_texts(monkeypatch):
    bot=_make_bot()
    dispatcher=create_dispatcher(_settings(monkeypatch),MagicMock())
    await dispatcher.feed_update(bot,Update(update_id=900,callback_query=_make_callback('admin:texts:music')))
    edits=[c.args[0] for c in bot.call_args_list if c.args[0].__class__.__name__=='EditMessageText']
    assert edits
    values=[b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert 'admin:edittext:music_not_found' in values
    assert 'admin:edittext:start' not in values
    buttons=[b for row in edits[-1].reply_markup.inline_keyboard for b in row]
    full_song=next(b for b in buttons if b.callback_data=='admin:edittext:full_music_not_found')
    assert full_song.text=='YouTube’da to‘liq audio topilmadi'
    assert buttons.index(full_song)<3


@pytest.mark.asyncio
async def test_youtube_not_found_editor_shows_the_message_users_receive(monkeypatch):
    from test_admin_panel import _make_message

    original='Bu qo‘shiqning nomi va ijrochisi mos to‘liq audiosi YouTube’da topilmadi.'
    values={}
    monkeypatch.setattr(texts,'_cached_values',AsyncMock(return_value=values))
    monkeypatch.setattr(admin,'get_bool',AsyncMock(return_value=True))
    async def save(pool,key,value,updated_by):
        values[key]=value
    save_mock=AsyncMock(side_effect=save)
    monkeypatch.setattr(admin,'set_text',save_mock)
    bot=_make_bot()
    pool=MagicMock()
    dispatcher=create_dispatcher(_settings(monkeypatch),pool)

    await dispatcher.feed_update(bot,Update(update_id=903,callback_query=_make_callback('admin:edittext:full_music_not_found')))
    edits=[c.args[0] for c in bot.call_args_list if c.args[0].__class__.__name__=='EditMessageText']
    assert original in edits[-1].text
    assert 'admin:dotext:full_music_not_found' in [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert await texts.get_error_text(pool,FullMusicError('Different internal no-match reason',text_key='full_music_not_found'))==original

    await dispatcher.feed_update(bot,Update(update_id=904,callback_query=_make_callback('admin:dotext:full_music_not_found')))
    await dispatcher.feed_update(bot,Update(update_id=905,message=_make_message('YouTube’dan mos qo‘shiq topilmadi.')))
    save_mock.assert_awaited_once_with(pool,'full_music_not_found','YouTube’dan mos qo‘shiq topilmadi.',updated_by=555)
    assert await texts.get_error_text(pool,FullMusicError(original,text_key='full_music_not_found'))=='YouTube’dan mos qo‘shiq topilmadi.'


@pytest.mark.asyncio
async def test_custom_not_found_message_is_used_by_actual_music_handler(dispatch,monkeypatch):
    dispatcher,bot,service=dispatch
    service.recognize.return_value=None
    monkeypatch.setattr(texts,'_cached_values',AsyncMock(return_value={'music_not_found':'Bu musiqani taniy olmadim.'}))
    await feed_music(dispatcher,bot)
    await finish_music(dispatcher)
    assert bot.edit_message_text.await_args.kwargs['text']=='Bu musiqani taniy olmadim.'


@pytest.mark.asyncio
async def test_large_saved_text_can_be_opened_in_detail_view(monkeypatch):
    monkeypatch.setattr(admin,'get_text',AsyncMock(return_value='🎵<&'*3000))
    monkeypatch.setattr(texts,'get_customized_keys',AsyncMock(return_value={'help'}))
    value=await admin._text_detail_text(MagicMock(),'help')
    assert len(value.encode('utf-16-le'))//2<=4000
    assert '…' in value


@pytest.mark.asyncio
async def test_custom_full_song_not_found_message_keeps_escaped_recording_name(dispatch,monkeypatch):
    dispatcher,bot,_=dispatch
    dispatcher['full_music_service'].send.side_effect=FullMusicError('Original failure',text_key='full_music_not_found')
    monkeypatch.setattr(texts,'_cached_values',AsyncMock(return_value={'full_music_not_found':'To‘liq nusxa topilmadi.'}))
    await feed_music(dispatcher,bot)
    await finish_music(dispatcher)
    value=bot.edit_message_text.await_args.kwargs['text']
    assert 'To‘liq nusxa topilmadi.' in value and 'Original failure' not in value
    assert 'Song &lt;title&gt;' in value and 'Artist &amp; friend' in value


@pytest.mark.asyncio
async def test_invalid_template_can_be_corrected_without_reopening_editor(monkeypatch):
    bot=_make_bot()
    save=AsyncMock()
    monkeypatch.setattr(admin,'set_text',save)
    monkeypatch.setattr(admin,'_text_detail_text',AsyncMock(return_value='Saved text'))
    dispatcher=create_dispatcher(_settings(monkeypatch),MagicMock())
    from test_admin_panel import _make_message
    admin._pending[555]=(admin.PendingAction.EDIT_TEXT,'music_preparing')
    await dispatcher.feed_update(bot,Update(update_id=901,message=_make_message('Song {typo}')))
    save.assert_not_awaited()
    assert admin._pending[555]==(admin.PendingAction.EDIT_TEXT,'music_preparing')
    await dispatcher.feed_update(bot,Update(update_id=902,message=_make_message('Song {title} — {artist}')))
    save.assert_awaited_once()
    assert 555 not in admin._pending
