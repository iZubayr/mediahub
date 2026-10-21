from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import audio_mode, bot as bot_module
from app.bot import create_dispatcher
from app.config import Settings
from app.force_sub import ForceSubscribeMiddleware
from app.texts import TEXT_DEFS_BY_KEY


def message(text="", message_id=1, user_id=777):
    return Message(
        message_id=message_id, date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="User"), text=text,
    )


@pytest.fixture
def dispatch(monkeypatch):
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    monkeypatch.setattr(bot_module, "upsert_user", AsyncMock())

    async def get_text(pool, key, **kwargs):
        return TEXT_DEFS_BY_KEY[key].default.format(**kwargs)

    monkeypatch.setattr(bot_module, "get_text", get_text)
    monkeypatch.setattr("app.limits.RateLimiter.allow_download", AsyncMock(return_value=(True, True)))
    enqueue = AsyncMock(return_value=True)
    save = AsyncMock()
    stop = AsyncMock(return_value={"command_message_id": 1, "status_message_id": 20})
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue)
    monkeypatch.setattr(bot_module, "save_audio_session", save)
    monkeypatch.setattr(bot_module, "stop_audio_session", stop)
    settings = Settings(TELEGRAM_BOT_TOKEN="123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567")
    dispatcher = create_dispatcher(settings, MagicMock())
    bot = AsyncMock()
    bot.id = 999
    bot.return_value = message(message_id=20)
    return dispatcher, bot, enqueue, save, stop


async def stop_update(dispatcher, bot, status_id=20, user_id=777):
    callback = CallbackQuery(
        id="callback", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="chat", message=message(message_id=status_id), data="audio:stop",
    )
    await dispatcher.feed_update(bot, Update(update_id=100, callback_query=callback))


@pytest.mark.asyncio
async def test_audio_command_registers_session_and_stop_button(dispatch):
    dispatcher, bot, enqueue, save, _ = dispatch
    await dispatcher.feed_update(bot, Update(update_id=1, message=message("/audio")))
    sent = bot.call_args.args[0]
    assert "Audio rejimi yoqildi" in sent.text
    button = sent.reply_markup.inline_keyboard[0][0]
    assert button.text == "⏹ Stop" and button.callback_data == "audio:stop"
    assert save.await_args.args[1:] == (777, 777, 1, 20)
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_disables_mode_and_deletes_exactly_both_control_messages(dispatch):
    dispatcher, bot, _, _, stop = dispatch
    await stop_update(dispatcher, bot)
    assert stop.await_args.args[1:] == (777, 777, 20)
    assert [call.kwargs for call in bot.delete_message.await_args_list] == [
        {"chat_id": 777, "message_id": 1}, {"chat_id": 777, "message_id": 20},
    ]


@pytest.mark.asyncio
async def test_foreign_user_cannot_stop_another_session(dispatch):
    dispatcher, bot, _, _, stop = dispatch
    await stop_update(dispatcher, bot, user_id=888)
    stop.assert_not_awaited()
    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_stop_does_not_delete_new_session(dispatch):
    dispatcher, bot, _, _, stop = dispatch
    stop.return_value = None
    await stop_update(dispatcher, bot, status_id=19)
    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_repeated_audio_replaces_and_cleans_previous_controls(dispatch, monkeypatch):
    dispatcher, bot, _, save, _ = dispatch
    monkeypatch.setattr(bot_module, "get_audio_session", AsyncMock(return_value={
        "command_message_id": 2, "status_message_id": 3,
    }))
    await dispatcher.feed_update(bot, Update(update_id=1, message=message("/audio", message_id=4)))
    assert save.await_args.args[1:] == (777, 777, 4, 20)
    assert [call.kwargs["message_id"] for call in bot.delete_message.await_args_list] == [2, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("audio_enabled", [True, False])
async def test_all_links_capture_audio_mode_at_submission(dispatch, monkeypatch, audio_enabled):
    dispatcher, bot, enqueue, _, _ = dispatch
    monkeypatch.setattr(bot_module, "get_audio_session", AsyncMock(return_value={} if audio_enabled else None))
    await dispatcher.feed_update(bot, Update(update_id=1, message=message(
        "https://instagram.com/reel/AAA/ https://instagram.com/reel/BBB/",
    )))
    assert enqueue.await_count == 2
    assert all(call.args[0].audio_only is audio_enabled for call in enqueue.await_args_list)


@pytest.mark.asyncio
async def test_stop_then_next_link_returns_to_normal_media(dispatch, monkeypatch):
    dispatcher, bot, enqueue, _, stop = dispatch
    current = {"command_message_id": 1, "status_message_id": 20}

    async def get_session(*args):
        return current

    async def stop_session(*args):
        nonlocal current
        old = current
        current = None
        return old

    monkeypatch.setattr(bot_module, "get_audio_session", get_session)
    stop.side_effect = stop_session
    await dispatcher.feed_update(bot, Update(update_id=1, message=message("https://instagram.com/reel/AAA/")))
    await stop_update(dispatcher, bot)
    await dispatcher.feed_update(bot, Update(update_id=2, message=message("https://instagram.com/reel/BBB/")))
    assert [call.args[0].audio_only for call in enqueue.await_args_list] == [True, False]


@pytest.mark.asyncio
async def test_unreadable_mode_never_falls_back_to_sending_video(dispatch, monkeypatch):
    dispatcher, bot, enqueue, _, _ = dispatch
    monkeypatch.setattr(bot_module, "get_audio_session", AsyncMock(side_effect=asyncpg.PostgresError()))
    await dispatcher.feed_update(bot, Update(update_id=1, message=message("https://instagram.com/reel/AAA/")))
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_cleanup_attempts_status_even_if_command_was_already_deleted():
    bot = MagicMock(delete_message=AsyncMock(side_effect=[
        TelegramBadRequest(method=DeleteMessage(chat_id=777, message_id=1), message="not found"), None,
    ]))
    await audio_mode.delete_audio_messages(bot, 777, {"command_message_id": 1, "status_message_id": 20})
    assert bot.delete_message.await_count == 2


@pytest.mark.asyncio
async def test_database_stop_matches_user_chat_and_current_button():
    conn = MagicMock(fetchrow=AsyncMock(return_value={"command_message_id": 1, "status_message_id": 20}))
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    session = await audio_mode.stop_audio_session(pool, 777, 777, 20)
    query, *args = conn.fetchrow.await_args.args
    assert "DELETE FROM mediahub_audio_sessions" in query and "status_message_id = $3" in query
    assert args == [777, 777, 20] and session["command_message_id"] == 1


@pytest.mark.asyncio
async def test_stop_is_available_even_after_leaving_required_channel():
    middleware = ForceSubscribeMiddleware(Settings(), MagicMock())
    middleware._get_channels = AsyncMock(side_effect=AssertionError("No subscription gate for Stop"))
    callback = CallbackQuery(
        id="callback", from_user=User(id=777, is_bot=False, first_name="User"),
        chat_instance="chat", message=message(message_id=20), data="audio:stop",
    )
    handler = AsyncMock(return_value="stopped")
    assert await middleware(handler, callback, {"bot": MagicMock()}) == "stopped"
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_durable_session_is_saved_and_loaded_with_control_ids():
    conn = MagicMock(execute=AsyncMock(), fetchrow=AsyncMock(return_value={
        "command_message_id": 1, "status_message_id": 20,
    }))
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    await audio_mode.save_audio_session(pool, 777, 777, 1, 20)
    assert conn.execute.await_args.args[1:] == (777, 777, 1, 20)
    assert "ON CONFLICT (chat_id, user_id) DO UPDATE" in conn.execute.await_args.args[0]
    session = await audio_mode.get_audio_session(pool, 777, 777)
    assert session == {"command_message_id": 1, "status_message_id": 20}
    assert conn.fetchrow.await_args.args[1:] == (777, 777)
