import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, DeleteMessage
from aiogram.types import (
    CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup,
    Message, Update, User, Video,
)

from app import bot as bot_module
from app.config import Settings
from app.full_music import FullMusicError, FullMusicService
from app.music_ui import music_markup


TRACK_KEY = "123456789"
METADATA_TOKEN = "0123456789abcdef01234567"
FULL_DATA = f"music:audio:{METADATA_TOKEN}"
SOURCE_URL = "https://www.instagram.com/reel/FullSong/"


def recognition_card(*, chat_id=777, chat_type="private", sender_id=999,
                     sender_is_bot=True, message_id=20, with_markup=True,
                     callback_data=FULL_DATA):
    return Message(
        message_id=message_id, date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type=chat_type),
        from_user=User(id=sender_id, is_bot=sender_is_bot, first_name="Sender"),
        text="Recognized song",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬇️ To‘liq audio", callback_data=callback_data),
        ]]) if with_markup else None,
    )


def source_video(*, chat_id=777):
    return Message(
        message_id=10, date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type="private"),
        from_user=User(id=999, is_bot=True, first_name="Bot"),
        video=Video(file_id="video-id", file_unique_id="video-unique", duration=25,
                    width=640, height=360, file_size=1024),
        reply_markup=music_markup(SOURCE_URL),
    )


@pytest.fixture
def dispatch(monkeypatch):
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    match = SimpleNamespace(
        title="Song <name>", artist="Artist & friend", shazam_key=TRACK_KEY,
        url=f"https://www.shazam.com/track/{TRACK_KEY}/song",
    )
    recognition = SimpleNamespace(recognize=AsyncMock(return_value=match), close=AsyncMock())
    full = SimpleNamespace(
        remember=MagicMock(return_value=METADATA_TOKEN), get_match=MagicMock(return_value=match),
        send=AsyncMock(return_value=None), close=AsyncMock(),
    )
    monkeypatch.setattr(bot_module, "MusicService", MagicMock(return_value=recognition))
    monkeypatch.setattr(bot_module, "FullMusicService", MagicMock(return_value=full))
    post = SimpleNamespace(send=AsyncMock(return_value=None), close=AsyncMock())
    monkeypatch.setattr(bot_module, "PostAudioService", MagicMock(return_value=post))
    settings = Settings(
        TELEGRAM_BOT_TOKEN="123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        MUSIC_ENABLED=True, MUSIC_FULL_ENABLED=True,
    )
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value.fetch = AsyncMock(return_value=[])
    dispatcher = bot_module.create_dispatcher(settings, pool)
    bot = AsyncMock()
    bot.id = 999
    bot.send_message.return_value = recognition_card(message_id=30, with_markup=False)
    return dispatcher, bot, recognition, full, match


async def feed_full(dispatcher, bot, *, data=FULL_DATA, message=None,
                    user_id=777, update_id=1):
    callback = CallbackQuery(
        id=f"full-{update_id}", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="chat", message=message or recognition_card(), data=data,
    )
    await dispatcher.feed_update(bot, Update(update_id=update_id, callback_query=callback))


async def feed_find(dispatcher, bot, *, user_id=777, update_id=1):
    message = source_video(chat_id=user_id)
    callback = CallbackQuery(
        id=f"find-{update_id}", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="chat", message=message,
        data=message.reply_markup.inline_keyboard[0][0].callback_data,
    )
    await dispatcher.feed_update(bot, Update(update_id=update_id, callback_query=callback))


async def finish_tasks(dispatcher):
    tasks = tuple(dispatcher["music_tasks"])
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("post_first", [False, True])
async def test_same_user_post_audio_and_song_run_together_without_releasing_each_others_lock(dispatch, post_first):
    dispatcher, bot, recognition, full, _ = dispatch
    post = dispatcher["post_audio_service"]
    song_started, post_started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def song_work(*args, **kwargs):
        song_started.set()
        await release.wait()

    async def post_work(*args, **kwargs):
        post_started.set()
        await release.wait()

    full.send.side_effect, post.send.side_effect = song_work, post_work
    original = source_video()
    button = next(b for row in original.reply_markup.inline_keyboard for b in row
                  if b.callback_data.startswith("audio:post:"))

    async def start_post(update_id):
        await feed_full(dispatcher, bot, data=button.callback_data, message=original, update_id=update_id)

    try:
        if post_first:
            await start_post(701)
            await asyncio.wait_for(post_started.wait(), 1)
            await feed_find(dispatcher, bot, update_id=702)
        else:
            await feed_find(dispatcher, bot, update_id=701)
            await asyncio.wait_for(song_started.wait(), 1)
            await start_post(702)
        await asyncio.wait_for(asyncio.gather(song_started.wait(), post_started.wait()), 1)
        await feed_find(dispatcher, bot, update_id=703)
        await start_post(704)
        assert full.send.await_count == post.send.await_count == 1
    finally:
        release.set()
        await finish_tasks(dispatcher)


@pytest.mark.asyncio
@pytest.mark.parametrize("feed", [feed_find, feed_full])
async def test_expired_callback_ack_does_not_discard_valid_audio_request(dispatch, feed):
    dispatcher, bot, recognition, full, _ = dispatch
    bot.side_effect = TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="expired"),
        message="Bad Request: query is too old and response timeout expired or query ID is invalid")
    await feed(dispatcher, bot)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once()
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
async def test_unrelated_callback_error_still_propagates_and_releases_admission(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    bot.side_effect = TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="bad"),
        message="Bad Request: unexpected failure")
    with pytest.raises(TelegramBadRequest):
        await feed_find(dispatcher, bot)
    full.send.assert_not_awaited()
    bot.side_effect = None
    await feed_find(dispatcher, bot, update_id=2)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_ack_does_not_bypass_card_owner_check(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    bot.side_effect = TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="expired"),
        message="Bad Request: query is too old")
    await feed_full(dispatcher, bot, user_id=888)
    await finish_tasks(dispatcher)
    full.send.assert_not_awaited()
    recognition.recognize.assert_not_awaited()


def callback_answers(bot):
    return [call.args[0] for call in bot.call_args_list
            if call.args and isinstance(call.args[0], AnswerCallbackQuery)]


@pytest.mark.asyncio
async def test_find_music_delivers_full_audio_directly_and_deletes_progress(dispatch):
    dispatcher, bot, recognition, full, match = dispatch
    await feed_find(dispatcher, bot)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once_with(bot, match, 777, 10, source_url=SOURCE_URL)
    full.remember.assert_not_called()
    bot.edit_message_text.assert_not_awaited()
    assert bot.send_message.await_count == 1
    assert bot.send_message.await_args.kwargs.get("reply_markup") is None
    assert bot.delete_message.await_args.kwargs["chat_id"] == 777
    assert bot.delete_message.await_args.kwargs["message_id"] == 30
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
async def test_identified_song_is_preserved_when_the_full_source_is_unavailable(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    full.send.side_effect = FullMusicError("YouTube’da mos to‘liq audio topilmadi.")
    await feed_find(dispatcher, bot)
    await finish_tasks(dispatcher)
    text = bot.edit_message_text.await_args.kwargs["text"]
    assert "Topildi" in text and "Song &lt;name&gt;" in text and "Artist &amp; friend" in text
    assert "YouTube" in text and "band" not in text


@pytest.mark.asyncio
async def test_recognized_title_is_shown_before_full_audio_without_blocking_delivery(dispatch):
    dispatcher, bot, recognition, full, match = dispatch
    entered, release, shown = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def send(*args, **kwargs):
        entered.set()
        await release.wait()

    async def edit(**kwargs):
        assert kwargs["chat_id"] == 777 and kwargs["message_id"] == 30
        assert "Song &lt;name&gt;" in kwargs["text"] and "Artist &amp; friend" in kwargs["text"]
        assert "tayyorlanyapti" in kwargs["text"]
        shown.set()
        # A slow status edit must not hold up the actual audio.
        await asyncio.Event().wait()

    full.send.side_effect = send
    bot.edit_message_text.side_effect = edit
    await feed_find(dispatcher, bot)
    await asyncio.wait_for(entered.wait(), timeout=1)
    try:
        await asyncio.wait_for(shown.wait(), timeout=.5)
        bot.delete_message.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(finish_tasks(dispatcher), timeout=1)
    bot.delete_message.assert_awaited_once()
    assert bot.send_message.await_count == 1


@pytest.mark.asyncio
async def test_failed_direct_full_download_keeps_safe_error_without_result_buttons(dispatch):
    dispatcher, bot, recognition, full, match = dispatch
    full.send.side_effect = FullMusicError("Audio <topilmadi> & qayta urining")
    await feed_find(dispatcher, bot)
    await finish_tasks(dispatcher)
    result = bot.edit_message_text.await_args.kwargs
    assert result["text"].endswith("Audio &lt;topilmadi&gt; &amp; qayta urining")
    assert "Topildi" in result["text"]
    assert result.get("reply_markup") is None
    bot.delete_message.assert_not_awaited()
    assert bot.send_message.await_count == 1
    full.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_direct_audio_keeps_progress_and_global_admission_until_delivery_finishes(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(*args, **kwargs):
        entered.set()
        await release.wait()

    full.send.side_effect = send
    await asyncio.wait_for(feed_find(dispatcher, bot), timeout=1)
    await asyncio.wait_for(entered.wait(), timeout=1)
    try:
        bot.delete_message.assert_not_awaited()
        assert "Topildi:" in bot.edit_message_text.await_args.kwargs["text"]
        await feed_find(dispatcher, bot, user_id=888, update_id=2)
        assert recognition.recognize.await_count == 1
        assert full.send.await_count == 1
        assert bot.send_message.await_count == 1
        assert len(callback_answers(bot)) == 2
    finally:
        release.set()
        await finish_tasks(dispatcher)
    assert bot.delete_message.await_count == 3
    assert recognition.recognize.await_count == 2
    assert full.send.await_count == 2


@pytest.mark.asyncio
async def test_find_music_deadline_allows_recognition_followed_by_full_delivery(dispatch, monkeypatch):
    dispatcher, bot, recognition, full, match = dispatch
    original_timeout = asyncio.timeout

    def accelerated_timeout(seconds):
        # Preserve the relative budgets while exercising real cancellation.
        # The old recognition-only deadline expires during the audio phase.
        return original_timeout(seconds * 0.01)

    async def recognize(*args):
        await asyncio.sleep(0.3)
        return match

    async def send(*args, **kwargs):
        await asyncio.sleep(0.8)

    recognition.recognize.side_effect = recognize
    full.send.side_effect = send
    monkeypatch.setattr(bot_module.asyncio, "timeout", accelerated_timeout)
    await feed_find(dispatcher, bot)
    await asyncio.wait_for(asyncio.gather(*tuple(dispatcher["music_tasks"])), timeout=3)
    full.send.assert_awaited_once()
    bot.delete_message.assert_awaited_once()
    assert "Topildi:" in bot.edit_message_text.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_find_music_leaves_work_slot_admission_to_each_processing_service(dispatch):
    dispatcher, bot, recognition, full, match = dispatch
    slot = asyncio.Semaphore(1)
    recognition._work_slots = slot

    async def recognize(*args):
        assert not slot.locked()
        return match

    async def send(*args, **kwargs):
        assert not slot.locked()

    recognition.recognize.side_effect = recognize
    full.send.side_effect = send
    await feed_find(dispatcher, bot)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once()
    bot.delete_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_confirmed_audio_is_not_reported_failed_when_progress_deletion_is_rejected(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    bot.delete_message.side_effect = TelegramBadRequest(
        method=DeleteMessage(chat_id=777, message_id=30), message="message can't be deleted",
    )
    await feed_find(dispatcher, bot)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once()
    bot.delete_message.assert_awaited_once()
    bot.edit_message_text.assert_not_awaited()
    assert bot.send_message.await_count == 1


@pytest.mark.asyncio
async def test_full_audio_disabled_prevents_find_music_from_starting_recognition(dispatch):
    _, bot, recognition, full, _ = dispatch
    disabled = bot_module.create_dispatcher(
        Settings(MUSIC_ENABLED=True, MUSIC_FULL_ENABLED=False), MagicMock(),
    )
    await feed_find(disabled, bot)
    await finish_tasks(disabled)
    recognition.recognize.assert_not_awaited()
    full.send.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_post_audio_success_deletes_progress_without_a_success_message(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    original = source_video()
    post_button = next(button for row in original.reply_markup.inline_keyboard for button in row
                       if button.callback_data.startswith("audio:post:"))
    await feed_full(dispatcher, bot, data=post_button.callback_data, message=original)
    await finish_tasks(dispatcher)
    post = dispatcher["post_audio_service"]
    post.send.assert_awaited_once()
    assert post.send.await_args.args[4:] == (777, original.message_id)
    bot.edit_message_text.assert_not_awaited()
    assert bot.delete_message.await_args.kwargs["message_id"] == 30
    assert bot.send_message.await_count == 1
    full.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_post_audio_failure_keeps_a_safe_error_message(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    original = source_video()
    post_button = next(button for row in original.reply_markup.inline_keyboard for button in row
                       if button.callback_data.startswith("audio:post:"))
    post = dispatcher["post_audio_service"]
    post.send.side_effect = bot_module.PostAudioError("Audio <ajratilmadi>")
    await feed_full(dispatcher, bot, data=post_button.callback_data, message=original)
    await finish_tasks(dispatcher)
    assert bot.edit_message_text.await_args.kwargs["text"] == "Audio &lt;ajratilmadi&gt;"
    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_download_uses_bound_match_and_sends_standalone_progress(dispatch):
    dispatcher, bot, recognition, full, match = dispatch
    card = recognition_card()
    await feed_full(dispatcher, bot, message=card)
    await finish_tasks(dispatcher)
    full.get_match.assert_called_once_with(METADATA_TOKEN)
    full.send.assert_awaited_once_with(bot, match, 777, card.message_id)
    recognition.recognize.assert_not_awaited()
    assert callback_answers(bot)
    progress = bot.send_message.await_args.kwargs
    assert "reply_parameters" not in progress
    bot.edit_message_text.assert_not_awaited()
    assert bot.delete_message.await_args.kwargs["chat_id"] == 777
    assert bot.delete_message.await_args.kwargs["message_id"] == 30
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"user_id": 888},
    {"message": recognition_card(chat_id=-100123, chat_type="supergroup")},
    {"message": recognition_card(sender_id=555)},
    {"message": recognition_card(sender_is_bot=False)},
    {"message": recognition_card(with_markup=False)},
    {"data": "music:audio:" + "a" * 24},
    {"data": "music:audio:987654321"},
    {"data": "music:audio:-1"},
    {"data": "music:audio:not-a-track"},
    {"data": "music:audio:123:https://evil.test"},
    {"data": "music:audio:" + "9" * 80},
    {"message": recognition_card(callback_data=f"music:audio:{TRACK_KEY}"),
     "data": f"music:audio:{TRACK_KEY}"},
    {"message": recognition_card(callback_data="music:audio:" + "A" * 24),
     "data": "music:audio:" + "A" * 24},
])
async def test_invalid_or_unbound_full_callback_never_downloads(dispatch, invalid):
    dispatcher, bot, recognition, full, _ = dispatch
    await feed_full(dispatcher, bot, **invalid)
    await finish_tasks(dispatcher)
    full.send.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    recognition.recognize.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_recognition_does_not_start_a_new_title_search(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    full.get_match.return_value = None
    await feed_full(dispatcher, bot)
    await finish_tasks(dispatcher)
    full.send.assert_not_awaited()
    recognition.recognize.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    answers = callback_answers(bot)
    assert answers and answers[-1].text


@pytest.mark.asyncio
async def test_old_recognition_card_keeps_its_edition_after_same_key_is_recognized_again(dispatch):
    dispatcher, bot, recognition, full, first_match = dispatch
    first_match.apple_music_id = "111"
    first_match.duration_seconds = 240
    metadata = FullMusicService(Settings(_env_file=None, MUSIC_FULL_ENABLED=True), recognition)
    full.get_match.side_effect = metadata.get_match
    original_token = metadata.remember(first_match)
    original_data = f"music:audio:{original_token}"
    original_card = recognition_card(message_id=30, callback_data=original_data)

    later_match = SimpleNamespace(
        title="Song (Radio Edit)", artist=first_match.artist, shazam_key=TRACK_KEY,
        apple_music_id="222", duration_seconds=180, url=first_match.url,
    )
    later_token = metadata.remember(later_match)

    assert original_token != later_token
    await feed_full(dispatcher, bot, data=original_data, message=original_card, update_id=1)
    await finish_tasks(dispatcher)
    full.send.assert_awaited_once_with(bot, first_match, 777, original_card.message_id)
    await metadata.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("music_enabled,full_enabled", [(True, False), (False, True)])
async def test_disabled_full_audio_rejects_old_buttons_without_provider_calls(
    dispatch, music_enabled, full_enabled,
):
    _, bot, recognition, full, _ = dispatch
    disabled = bot_module.create_dispatcher(
        Settings(MUSIC_ENABLED=music_enabled, MUSIC_FULL_ENABLED=full_enabled), MagicMock(),
    )
    await feed_full(disabled, bot)
    await finish_tasks(disabled)
    full.get_match.assert_not_called()
    full.send.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_slow_full_download_is_acknowledged_and_duplicate_click_is_rejected(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    started, release = asyncio.Event(), asyncio.Event()

    async def send(*args, **kwargs):
        started.set()
        await release.wait()

    full.send.side_effect = send
    await asyncio.wait_for(feed_full(dispatcher, bot), timeout=1)
    await asyncio.wait_for(started.wait(), timeout=1)
    try:
        await feed_full(dispatcher, bot, update_id=2)
        assert full.send.await_count == 1
        assert bot.send_message.await_count == 1
        assert len(callback_answers(bot)) == 2
    finally:
        release.set()
        await finish_tasks(dispatcher)


@pytest.mark.asyncio
async def test_full_download_global_capacity_rejects_second_user(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    started, release = asyncio.Event(), asyncio.Event()

    async def send(*args, **kwargs):
        started.set()
        await release.wait()

    full.send.side_effect = send
    await feed_full(dispatcher, bot)
    await asyncio.wait_for(started.wait(), timeout=1)
    try:
        await feed_full(dispatcher, bot, user_id=888, message=recognition_card(chat_id=888), update_id=2)
        assert full.send.await_count == 1
        assert bot.send_message.await_count == 1
        assert len(callback_answers(bot)) == 2
    finally:
        release.set()
        await finish_tasks(dispatcher)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_feature", ["recognition", "full"])
async def test_one_user_cannot_start_full_and_recognition_simultaneously(dispatch, first_feature):
    dispatcher, bot, recognition, full, _ = dispatch
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        started.set()
        await release.wait()
        return None

    first = recognition.recognize if first_feature == "recognition" else full.send
    first.side_effect = slow
    await (feed_find(dispatcher, bot) if first_feature == "recognition" else feed_full(dispatcher, bot))
    await asyncio.wait_for(started.wait(), timeout=1)
    try:
        await (feed_full(dispatcher, bot, update_id=2) if first_feature == "recognition"
               else feed_find(dispatcher, bot, update_id=2))
        assert first.await_count == 1
        assert (full.send if first_feature == "recognition" else recognition.recognize).await_count == 0
        assert bot.send_message.await_count == 1
    finally:
        release.set()
        await finish_tasks(dispatcher)


@pytest.mark.asyncio
async def test_recognition_and_full_download_have_separate_user_rate_limits(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    for update_id in [1, 2]:
        await feed_find(dispatcher, bot, update_id=update_id)
        await finish_tasks(dispatcher)
    await feed_full(dispatcher, bot, update_id=3)
    await finish_tasks(dispatcher)
    await feed_full(dispatcher, bot, update_id=4)
    await finish_tasks(dispatcher)
    assert recognition.recognize.await_count == 2
    assert full.send.await_count == 4
    assert len(callback_answers(bot)) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("flow", ["find", "legacy_full"])
async def test_full_provider_failure_never_exposes_urls_or_secrets(dispatch, flow):
    dispatcher, bot, recognition, full, _ = dispatch
    full.send.side_effect = RuntimeError("secret-token https://signed.example/private")
    await (feed_find(dispatcher, bot) if flow == "find" else feed_full(dispatcher, bot))
    await finish_tasks(dispatcher)
    result = bot.edit_message_text.await_args.kwargs
    assert "secret" not in result["text"] and "signed.example" not in result["text"]
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
@pytest.mark.parametrize("flow", ["find", "legacy_full"])
async def test_shutdown_cancels_full_download_and_closes_it_before_recognition(dispatch, flow):
    dispatcher, bot, recognition, full, _ = dispatch
    started = asyncio.Event()
    close_order = []

    async def send(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    async def close_full():
        close_order.append("full")

    async def close_recognition():
        close_order.append("recognition")

    full.send.side_effect = send
    full.close.side_effect = close_full
    recognition.close.side_effect = close_recognition
    await (feed_find(dispatcher, bot) if flow == "find" else feed_full(dispatcher, bot))
    await asyncio.wait_for(started.wait(), timeout=1)
    await asyncio.wait_for(dispatcher.emit_shutdown(bot=bot), timeout=1)
    assert not dispatcher["music_tasks"]
    assert close_order == ["full", "recognition"]


@pytest.mark.asyncio
async def test_shutdown_during_full_callback_ack_cannot_start_download(dispatch):
    dispatcher, bot, recognition, full, _ = dispatch
    ack_started, release_ack = asyncio.Event(), asyncio.Event()

    async def acknowledge(method, **kwargs):
        if isinstance(method, AnswerCallbackQuery):
            ack_started.set()
            await release_ack.wait()
        return True

    bot.side_effect = acknowledge
    feeding = asyncio.create_task(feed_full(dispatcher, bot))
    try:
        await asyncio.wait_for(ack_started.wait(), timeout=1)
        await asyncio.wait_for(dispatcher.emit_shutdown(bot=bot), timeout=1)
    finally:
        release_ack.set()
        await asyncio.wait_for(feeding, timeout=1)
    await finish_tasks(dispatcher)
    full.send.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    assert not dispatcher["music_tasks"]
