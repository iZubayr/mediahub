from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.bot import create_dispatcher
from app.config import Settings
from app.texts import TEXT_DEFS_BY_KEY


def _settings(monkeypatch, **overrides) -> Settings:
    base = {
        "TELEGRAM_BOT_TOKEN": "123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "PUBLIC_BASE_URL": "https://example.com",
        "TELEGRAM_WEBHOOK_SECRET": "0123456789abcdef",
        "ADMIN_IDS": "555",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    return Settings()


def _make_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.id = 999
    return bot


def _make_message(text: str | None = None, user_id: int = 555) -> Message:
    user = User(id=user_id, is_bot=False, first_name="Admin")
    chat = Chat(id=user_id, type="private")
    return Message(message_id=1, date=datetime.now(), chat=chat, from_user=user, text=text)


def _make_callback(data: str, user_id: int = 555) -> CallbackQuery:
    user = User(id=user_id, is_bot=False, first_name="Admin")
    message = _make_message(text="🛠 Admin panel", user_id=user_id)
    return CallbackQuery(id="1", from_user=user, chat_instance="x", data=data, message=message)


async def _fake_get_text(pool, key, **format_args):
    template = TEXT_DEFS_BY_KEY[key].default
    return template.format(**format_args) if format_args else template


@pytest.fixture(autouse=True)
def _patch_texts(monkeypatch):
    monkeypatch.setattr("app.bot.get_text", _fake_get_text)
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.bot.upsert_user", AsyncMock(return_value=None))


@pytest.mark.asyncio
async def test_admin_command_shows_main_menu_with_buttons(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    message = _make_message("/admin")
    update = Update(update_id=1, message=message)

    await dispatcher.feed_update(bot, update)

    assert bot.called is True
    sent_request = bot.call_args.args[0]
    assert sent_request.reply_markup is not None
    button_texts = [
        button.text
        for row in sent_request.reply_markup.inline_keyboard
        for button in row
    ]
    assert "📊 Statistika" in button_texts
    assert all("story" not in text.lower() for text in button_texts)
    assert "✏️ Matnlarni tahrirlash" in button_texts
    assert "⚙️ Rate limit sozlamalari" in button_texts


@pytest.mark.asyncio
async def test_old_story_button_clears_pending_action_and_refreshes_main_menu(monkeypatch):
    from app.admin import _pending, PendingAction

    _pending[555] = (PendingAction.BROADCAST, None)
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=21, callback_query=_make_callback("admin:story")))
    edits = [c.args[0] for c in bot.call_args_list if c.args[0].__class__.__name__ == "EditMessageText"]
    assert len(edits) == 1 and edits[0].text == "🛠 Admin panel"
    assert all("story" not in button.text.lower()
               for row in edits[0].reply_markup.inline_keyboard for button in row)
    assert 555 not in _pending


@pytest.mark.asyncio
async def test_regular_user_cannot_open_story_panel(monkeypatch):
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=22, callback_query=_make_callback("admin:story", user_id=777)))
    assert not any(c.args[0].__class__.__name__ == "EditMessageText" for c in bot.call_args_list)


@pytest.mark.asyncio
async def test_limits_callback_shows_all_rate_limit_buttons(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    callback = _make_callback("admin:limits")
    update = Update(update_id=10, callback_query=callback)

    await dispatcher.feed_update(bot, update)

    called_methods = [call.args[0].__class__.__name__ for call in bot.call_args_list]
    assert "EditMessageText" in called_methods
    edit_call = next(
        call for call in bot.call_args_list
        if call.args[0].__class__.__name__ == "EditMessageText"
    )
    button_texts = [
        button.text
        for row in edit_call.args[0].reply_markup.inline_keyboard
        for button in row
    ]
    assert "Daqiqalik so‘rov limiti" in button_texts
    assert "Kunlik yuklash limiti" in button_texts
    assert "Qo‘shiq qidirish limiti" in button_texts


@pytest.mark.asyncio
@pytest.mark.parametrize("value,accepted", [("0", False), ("11", False), ("abc", False), ("5", True)])
async def test_admin_can_edit_music_limit_within_its_range(monkeypatch, value, accepted):
    save = AsyncMock()
    monkeypatch.setattr("app.admin.set_int", save)
    monkeypatch.setattr("app.admin._limit_detail_text", AsyncMock(return_value="Qo‘shiq limiti: 5"))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=90,
        callback_query=_make_callback("admin:dolimit:music_requests_per_minute")))
    await dispatcher.feed_update(bot, Update(update_id=91, message=_make_message(value)))
    if accepted:
        save.assert_awaited_once()
        assert save.await_args.args[1:3] == ("music_requests_per_minute", 5)
        assert save.await_args.kwargs["updated_by"] == 555
    else:
        save.assert_not_awaited()
        assert ("masalan: 10" if value == "abc" else "1–10") in bot.call_args.args[0].text
    from app.admin import _pending
    _pending.pop(555, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [OSError("lost connection"), TimeoutError("slow database")])
async def test_failed_limit_save_keeps_prompt_and_allows_manual_retry(monkeypatch, error):
    from app.admin import _pending, PendingAction

    save = AsyncMock(side_effect=[error, None])
    monkeypatch.setattr("app.admin.set_int", save)
    monkeypatch.setattr("app.admin._limit_detail_text", AsyncMock(return_value="Limit: 5"))
    monkeypatch.setattr("app.bot.get_int", AsyncMock(return_value=1))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()
    try:
        await dispatcher.feed_update(bot, Update(update_id=290,
            callback_query=_make_callback("admin:dolimit:music_requests_per_minute")))
        await dispatcher.feed_update(bot, Update(update_id=291, message=_make_message("5")))
        assert _pending[555] == (PendingAction.EDIT_LIMIT, "music_requests_per_minute")
        assert "saqlab bo‘lmadi" in bot.call_args.args[0].text
        assert save.await_count == 1  # An uncertain write must not be retried automatically.
        await dispatcher.feed_update(bot, Update(update_id=292, message=_make_message("5")))
        assert save.await_count == 2 and 555 not in _pending
        assert "Yangilandi" in bot.call_args.args[0].text
    finally:
        _pending.pop(555, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value,accepted", [
    ("music_downloads_per_minute", 30, True), ("music_downloads_per_minute", 31, False),
    ("music_concurrency", 4, True), ("music_concurrency", 5, False),
    ("music_full_concurrency", 4, True), ("music_full_concurrency", 0, False),
    ("audio_concurrency", 2, True), ("audio_concurrency", 5, False),
    ("music_queue_size", 0, True), ("music_queue_size", 100, True),
    ("music_queue_size", 101, False),
])
async def test_admin_can_change_audio_queue_and_concurrency_settings(monkeypatch, key, value, accepted):
    save = AsyncMock()
    monkeypatch.setattr("app.admin.set_int", save)
    monkeypatch.setattr("app.admin._limit_detail_text", AsyncMock(return_value="Audio sozlamalari"))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=190,
        callback_query=_make_callback(f"admin:dolimit:{key}")))
    await dispatcher.feed_update(bot, Update(update_id=191, message=_make_message(str(value))))
    if accepted:
        save.assert_awaited_once_with(save.await_args.args[0], key, value, updated_by=555)
    else:
        save.assert_not_awaited()
    from app.admin import _pending
    _pending.pop(555, None)


@pytest.mark.asyncio
async def test_admin_stats_callback_edits_same_message(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    monkeypatch.setattr(
        "app.admin.count_users",
        AsyncMock(return_value={"total": 5, "active": 4, "today": 2}),
    )

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    callback = _make_callback("admin:stats")
    update = Update(update_id=2, callback_query=callback)

    await dispatcher.feed_update(bot, update)

    # editMessageText should have been called (not sendMessage), proving
    # navigation updates the existing panel message instead of spamming a
    # new one into the chat.
    called_methods = [call.args[0].__class__.__name__ for call in bot.call_args_list]
    assert "EditMessageText" in called_methods


@pytest.mark.asyncio
async def test_force_sub_check_callback_not_intercepted_by_admin_router(monkeypatch) -> None:
    """Regression guard: admin router matches on the 'admin:' prefix only,
    so the unrelated force_sub_check callback must still reach its own
    handler in bot.py."""
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()

    user = User(id=555, is_bot=False, first_name="Admin")
    message = _make_message(text="join prompt", user_id=555)
    callback = CallbackQuery(
        id="2", from_user=user, chat_instance="x", data="force_sub_check", message=message
    )
    update = Update(update_id=3, callback_query=callback)

    await dispatcher.feed_update(bot, update)

    called_methods = [call.args[0].__class__.__name__ for call in bot.call_args_list]
    # force_sub_recheck in bot.py sends a fresh confirmation message.
    assert "SendMessage" in called_methods


@pytest.mark.asyncio
async def test_edit_text_flow_updates_stored_text(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    set_text_mock = AsyncMock()
    monkeypatch.setattr("app.admin.set_text", set_text_mock)
    monkeypatch.setattr("app.admin.get_text", _fake_get_text)
    monkeypatch.setattr(
        "app.admin._text_detail_text", AsyncMock(return_value="«Salomlashuv» (tahrirlangan):\n\nYangi matn")
    )

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()

    # Step 1: admin taps "edit" on the start text -> pending state set
    callback = _make_callback("admin:dotext:start")
    await dispatcher.feed_update(bot, Update(update_id=4, callback_query=callback))

    # Step 2: admin sends the new text -> should be captured and stored
    message = _make_message("Yangi salomlashuv matni")
    await dispatcher.feed_update(bot, Update(update_id=5, message=message))

    set_text_mock.assert_awaited_once()
    args = set_text_mock.call_args.args
    assert args[1] == "start"
    assert args[2] == "Yangi salomlashuv matni"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edittext:help", "dotext:help"])
async def test_help_editor_shows_the_same_complete_template_as_user_help(monkeypatch, action):
    from app import texts
    saved = {"help": "Mening yordamim: {requests_per_minute}", "public_story_help": "Story haqida <b>yangi</b> matn"}
    monkeypatch.setattr(texts, "_cached_values", AsyncMock(return_value=saved))
    monkeypatch.setattr("app.bot.get_text", texts.get_text)
    monkeypatch.setattr("app.admin.get_bool", AsyncMock(return_value=True))
    monkeypatch.setattr("app.bot.get_int", AsyncMock(return_value=10))
    settings = _settings(monkeypatch, STORY_ANONYMOUS_PROVIDER="storysaver")
    bot = _make_bot()
    dispatcher = create_dispatcher(settings, MagicMock())
    await dispatcher.feed_update(bot, Update(update_id=80, callback_query=_make_callback("admin:" + action)))
    edits = [call.args[0] for call in bot.call_args_list if call.args[0].__class__.__name__ == "EditMessageText"]
    assert len(edits) == 1
    assert "Mening yordamim: {requests_per_minute}" in edits[0].text
    assert "Story haqida &lt;b&gt;yangi&lt;/b&gt; matn" in edits[0].text
    if action.startswith("dotext"):
        assert "Joriy matn:" in edits[0].text
    await dispatcher.feed_update(bot, Update(update_id=81, message=_make_message("/help")))
    sent = [call.args[0] for call in bot.call_args_list if call.args[0].__class__.__name__ == "SendMessage"]
    assert sent[-1].text == "Mening yordamim: 10\n\nStory haqida <b>yangi</b> matn"


@pytest.mark.asyncio
async def test_long_current_help_remains_visible_without_exceeding_message_limit(monkeypatch):
    from app import texts
    current = "x" * 4096
    monkeypatch.setattr(texts, "_cached_values", AsyncMock(return_value={"help": current, texts.HELP_TEMPLATE_VERSION_KEY: "1"}))
    settings = _settings(monkeypatch, STORY_ANONYMOUS_PROVIDER="storysaver")
    bot = _make_bot()
    await create_dispatcher(settings, MagicMock()).feed_update(bot,
        Update(update_id=82, callback_query=_make_callback("admin:dotext:help")))
    edits = [call.args[0] for call in bot.call_args_list if call.args[0].__class__.__name__ == "EditMessageText"]
    sent = [call.args[0] for call in bot.call_args_list if call.args[0].__class__.__name__ == "SendMessage"]
    assert len(edits[0].text) <= 4096
    assert all(len(message.text) <= 4096 and message.parse_mode is None for message in sent)
    assert "".join(message.text for message in sent) == current


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["channels", "edittext:start", "editlimit:requests_per_minute"])
async def test_back_navigation_cancels_pending_input(monkeypatch, action) -> None:
    from app.admin import _pending, PendingAction

    _pending[555] = (PendingAction.BROADCAST, None)
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.admin.get_bool", AsyncMock(return_value=True))
    monkeypatch.setattr("app.admin._text_detail_text", AsyncMock(return_value="Matn"))
    monkeypatch.setattr("app.admin._limit_detail_text", AsyncMock(return_value="Limit"))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())

    await dispatcher.feed_update(_make_bot(), Update(update_id=20, callback_query=_make_callback(f"admin:{action}")))

    assert 555 not in _pending


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["--1", "²", "0", "1001"])
async def test_invalid_limit_input_can_be_corrected_without_reopening_panel(monkeypatch, value) -> None:
    from app.admin import _pending, PendingAction

    _pending[555] = (PendingAction.EDIT_LIMIT, "requests_per_minute")
    save = AsyncMock()
    monkeypatch.setattr("app.admin.set_int", save)
    monkeypatch.setattr("app.admin._limit_detail_text", AsyncMock(return_value="Limit: 20"))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()

    await dispatcher.feed_update(bot, Update(update_id=21, message=_make_message(value)))
    save.assert_not_awaited()
    assert _pending[555] == (PendingAction.EDIT_LIMIT, "requests_per_minute")
    await dispatcher.feed_update(bot, Update(update_id=22, message=_make_message("20")))
    assert save.call_args.args[1:3] == ("requests_per_minute", 20)
    assert 555 not in _pending


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["dotext:deleted-key", "dolimit:deleted-key", "rmchannelid:--1", "viewuser:9223372036854775808"])
async def test_stale_or_malformed_callback_is_answered_without_mutation(monkeypatch, action) -> None:
    remove = AsyncMock()
    monkeypatch.setattr("app.admin.remove_channel_by_id", remove)
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()

    await dispatcher.feed_update(bot, Update(update_id=23, callback_query=_make_callback(f"admin:{action}")))

    remove.assert_not_awaited()
    methods = [call.args[0].__class__.__name__ for call in bot.call_args_list]
    assert methods == ["AnswerCallbackQuery"]


@pytest.mark.asyncio
async def test_old_channel_panel_removes_original_channel_after_list_order_changes(monkeypatch) -> None:
    from app.admin import _channels_markup
    from app.channels import ForceSubChannel

    first = ForceSubChannel(11, "@first", "First", None, 555)
    second = ForceSubChannel(22, "@second", "Second", None, 555)
    old_button = _channels_markup([first, second]).inline_keyboard[1][0]
    # Another admin already removed the preceding channel after rendering.
    current_channels = [second]

    async def remove(pool, channel_id):
        for channel in current_channels:
            if channel.channel_id == channel_id:
                current_channels.remove(channel)
                return channel
        return None

    monkeypatch.setattr("app.admin.remove_channel_by_id", remove)
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(side_effect=lambda pool: list(current_channels)))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    await dispatcher.feed_update(_make_bot(), Update(update_id=24, callback_query=_make_callback(old_button.callback_data)))

    assert current_channels == []


@pytest.mark.asyncio
async def test_stale_button_for_deleted_channel_does_not_delete_its_successor(monkeypatch) -> None:
    from app.admin import _channels_markup
    from app.channels import ForceSubChannel

    first = ForceSubChannel(11, "@first", "First", None, 555)
    second = ForceSubChannel(22, "@second", "Second", None, 555)
    old_button = _channels_markup([first, second]).inline_keyboard[0][0]
    current_channels = [second]

    async def remove(pool, channel_id):
        for channel in current_channels:
            if channel.channel_id == channel_id:
                current_channels.remove(channel)
                return channel
        return None

    monkeypatch.setattr("app.admin.remove_channel_by_id", remove)
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(side_effect=lambda pool: list(current_channels)))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    await dispatcher.feed_update(_make_bot(), Update(update_id=26, callback_query=_make_callback(old_button.callback_data)))

    assert current_channels == [second]


@pytest.mark.asyncio
async def test_legacy_channel_position_button_only_refreshes_panel(monkeypatch) -> None:
    remove = AsyncMock()
    monkeypatch.setattr("app.admin.remove_channel_by_id", remove)
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(return_value=[]))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    await dispatcher.feed_update(_make_bot(), Update(update_id=25, callback_query=_make_callback("admin:rmchannel:1")))
    remove.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_channel_without_invite_link_is_not_saved(monkeypatch) -> None:
    from types import SimpleNamespace
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import CreateChatInviteLink
    from app.admin import _handle_add_channel

    bot = _make_bot()
    bot.get_chat.return_value = SimpleNamespace(invite_link=None, title="Private")
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator")
    bot.create_chat_invite_link.side_effect = TelegramBadRequest(
        method=CreateChatInviteLink(chat_id=-100123), message="not enough rights"
    )
    save = AsyncMock()
    monkeypatch.setattr("app.admin.add_channel", save)
    message = MagicMock(spec=Message)
    message.text = "-100123"
    message.answer = AsyncMock()

    await _handle_add_channel(message, bot, MagicMock(), 555)

    save.assert_not_awaited()
    assert "taklif" in message.answer.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/start", "/help", "/stats", "/channels"])
async def test_navigation_command_cancels_broadcast_instead_of_sending_it(monkeypatch, command) -> None:
    from app.admin import _pending, PendingAction

    _pending[555] = (PendingAction.BROADCAST, None)
    broadcast = AsyncMock()
    monkeypatch.setattr("app.admin.run_broadcast", broadcast)
    monkeypatch.setattr("app.bot.get_int", AsyncMock(return_value=10))
    monkeypatch.setattr("app.admin._stats_text", AsyncMock(return_value="Stats"))
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(return_value=[]))
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())

    await dispatcher.feed_update(_make_bot(), Update(update_id=27, message=_make_message(command)))

    broadcast.assert_not_awaited()
    assert 555 not in _pending


@pytest.mark.asyncio
async def test_group_message_cannot_consume_private_pending_broadcast(monkeypatch) -> None:
    from app.admin import _pending, PendingAction

    _pending[555] = (PendingAction.BROADCAST, None)
    broadcast = AsyncMock()
    monkeypatch.setattr("app.admin.run_broadcast", broadcast)
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    message = _make_message("Guruhdagi oddiy xabar").model_copy(update={"chat": Chat(id=-100123, type="supergroup")})

    await dispatcher.feed_update(_make_bot(), Update(update_id=28, message=message))

    broadcast.assert_not_awaited()
    assert _pending.pop(555) == (PendingAction.BROADCAST, None)


@pytest.mark.asyncio
async def test_inaccessible_panel_callback_is_answered_without_running_action(monkeypatch):
    from aiogram.types import InaccessibleMessage

    callback = _make_callback("admin:rmchannelid:22").model_copy(update={
        "message": InaccessibleMessage(chat=Chat(id=555, type="private"), message_id=1, date=0),
    })
    remove = AsyncMock()
    monkeypatch.setattr("app.admin.remove_channel_by_id", remove)
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock())
    bot = _make_bot()

    await dispatcher.feed_update(bot, Update(update_id=29, callback_query=callback))

    remove.assert_not_awaited()
    assert [call.args[0].__class__.__name__ for call in bot.call_args_list] == ["AnswerCallbackQuery"]


@pytest.mark.asyncio
async def test_channel_names_are_literal_text_in_admin_panel():
    from app.admin import _channels_text
    from app.channels import ForceSubChannel

    text = await _channels_text([ForceSubChannel(1, "@channel", "<Dars> & kitob", None, 555)])
    assert "&lt;Dars&gt; &amp; kitob" in text
    assert "<Dars>" not in text


@pytest.mark.asyncio
async def test_saved_text_preview_remains_readable_with_invalid_html(monkeypatch):
    from app.admin import _text_detail_text

    monkeypatch.setattr("app.admin.get_text", AsyncMock(return_value="<broken & text"))
    monkeypatch.setattr("app.texts.get_customized_keys", AsyncMock(return_value={"start"}))
    text = await _text_detail_text(MagicMock(), "start")
    assert "&lt;broken &amp; text" in text




@pytest.mark.asyncio
async def test_public_channel_by_numeric_id_uses_its_public_join_link(monkeypatch):
    from types import SimpleNamespace
    from app.admin import _handle_add_channel

    bot = _make_bot()
    bot.get_chat.return_value = SimpleNamespace(invite_link=None, username="public_channel", title="<Public>")
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator")
    save = AsyncMock(return_value=True)
    monkeypatch.setattr("app.admin.add_channel", save)
    monkeypatch.setattr("app.admin.list_channels", AsyncMock(return_value=[]))
    message = MagicMock(spec=Message, text="-100123", answer=AsyncMock())

    await _handle_add_channel(message, bot, MagicMock(), 555)

    assert save.await_args.kwargs["invite_link"] == "https://t.me/public_channel"
    bot.create_chat_invite_link.assert_not_awaited()
    assert "&lt;Public&gt;" in message.answer.await_args.args[0]
