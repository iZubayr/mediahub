import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import CallbackQuery, Chat, Message, Update, User, Video

from app import bot as bot_module, worker
from app.config import Settings
from app.downloader import MediaItem
from app.media_cache import CachedTelegramMedia
from app.models import DownloadJob
from app.music_ui import music_markup


SOURCE_URL = "https://www.instagram.com/reel/Find_Me-123/"


def video_message(*, chat_id=777, chat_type="private", sender_id=999,
                  sender_is_bot=True, message_id=10, with_video=True,
                  with_markup=True, item_index=0):
    return Message(
        message_id=message_id, date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type=chat_type),
        from_user=User(id=sender_id, is_bot=sender_is_bot, first_name="Sender"),
        video=Video(
            file_id="video-file-id", file_unique_id="unique-video", duration=30,
            width=640, height=360, file_size=1024,
        ) if with_video else None,
        reply_markup=music_markup(SOURCE_URL, item_index) if with_markup and with_video else None,
    )


def button_data(source_url=SOURCE_URL, index=0):
    markup = music_markup(source_url, index)
    assert markup is not None
    return markup.inline_keyboard[0][0].callback_data


@pytest.mark.parametrize("source", [
    SOURCE_URL,
    "https://instagram.com/p/Find_Me-123/?igsh=ignored",
    "https://instagram.com/tv/Find_Me-123/",
    "https://instagram.com/reels/Find_Me-123/",
])
def test_music_button_encodes_only_the_source_identity(source):
    data = button_data(source, 19)
    assert data.startswith("music:find:")
    assert len(data.encode()) <= 64
    assert "http" not in data and "igsh" not in data
    assert data.endswith(":19")
    assert "Find_Me-123" in data
    assert music_markup(source, 19).inline_keyboard[0][0].text == "🎵 Find music"


@pytest.mark.parametrize("source,index", [
    ("https://instagram.com/stories/person/123/", 0),
    ("https://example.com/reel/FindMe/", 0),
    ("https://instagram.com.evil.test/reel/FindMe/", 0),
    ("https://instagram.com/reel/AAA:BBB/", 0),
    ("https://instagram.com/reel/" + "A" * 100 + "/", 0),
    (SOURCE_URL, -1),
])
def test_music_button_rejects_unsupported_or_unbounded_sources(source, index):
    assert music_markup(source, index) is None


@pytest.fixture
def dispatch(monkeypatch):
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    service = SimpleNamespace(
        recognize=AsyncMock(return_value=SimpleNamespace(
            title="Song <title>", artist="Artist & friend",
            url="https://www.shazam.com/track/123/song",
        )),
        close=AsyncMock(),
    )
    monkeypatch.setattr(bot_module, "MusicService", MagicMock(return_value=service))
    full_service = SimpleNamespace(
        send=AsyncMock(return_value=None), close=AsyncMock(),
        remember=MagicMock(return_value=None), get_match=MagicMock(return_value=None),
    )
    monkeypatch.setattr(bot_module, "FullMusicService", MagicMock(return_value=full_service))
    settings = Settings(
        TELEGRAM_BOT_TOKEN="123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        MUSIC_ENABLED=True,
    )
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value.fetch = AsyncMock(return_value=[])
    dispatcher = bot_module.create_dispatcher(settings, pool)
    bot = AsyncMock()
    bot.id = 999
    bot.send_message.return_value = video_message(message_id=20, with_video=False)
    return dispatcher, bot, service


async def feed_music(dispatcher, bot, *, data=None, message=None, user_id=777,
                     update_id=1):
    callback = CallbackQuery(
        id=f"music-{update_id}", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="chat", message=message or video_message(),
        data=button_data() if data is None else data,
    )
    await dispatcher.feed_update(bot, Update(update_id=update_id, callback_query=callback))


async def finish_music(dispatcher):
    tasks = tuple(dispatcher["music_tasks"])
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    await asyncio.sleep(0)


def callback_answers(bot):
    return [call.args[0] for call in bot.call_args_list
            if call.args and isinstance(call.args[0], AnswerCallbackQuery)]


@pytest.mark.asyncio
async def test_success_uses_clicked_video_and_sends_audio_without_a_result_card(dispatch):
    dispatcher, bot, service = dispatch
    original = video_message(item_index=2)
    await feed_music(dispatcher, bot, message=original, data=button_data(index=2))
    await finish_music(dispatcher)

    assert callback_answers(bot)
    service.recognize.assert_awaited_once()
    args = service.recognize.await_args.args
    assert args[0] is bot
    assert args[1].endswith("/reel/Find_Me-123/")
    assert args[2] == 2 and args[3].file_id == original.video.file_id
    progress = bot.send_message.await_args.kwargs
    assert "qidirilyapti" in progress["text"]
    assert progress["reply_parameters"].message_id == original.message_id
    dispatcher["full_music_service"].send.assert_awaited_once_with(
        bot, service.recognize.return_value, 777, original.message_id,
        source_url="https://www.instagram.com/reel/Find_Me-123/",
    )
    assert bot.delete_message.await_args.kwargs["chat_id"] == 777
    assert bot.delete_message.await_args.kwargs["message_id"] == 20
    bot.edit_message_text.assert_not_awaited()
    assert bot.send_message.await_count == 1
    assert progress.get("reply_markup") is None
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"user_id": 888},
    {"message": video_message(chat_id=-100123, chat_type="supergroup")},
    {"message": video_message(sender_id=555)},
    {"message": video_message(sender_is_bot=False)},
    {"message": video_message(with_video=False)},
    {"message": video_message(with_markup=False)},
    {"data": "music:find:reel:AnotherSource:0"},
    {"data": button_data(index=2)},
    {"data": "music:find:reel:AAA:-1"},
    {"data": "music:find:reel:AAA:9999999999999999999"},
    {"data": "music:find:reel:https://evil.test:0"},
    {"data": "music:find:stories:123:0"},
])
async def test_invalid_or_foreign_callback_never_recognizes(dispatch, invalid):
    dispatcher, bot, service = dispatch
    await feed_music(dispatcher, bot, **invalid)
    await finish_music(dispatcher)
    service.recognize.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_match_has_a_clear_user_message(dispatch):
    dispatcher, bot, service = dispatch
    service.recognize.return_value = None
    await feed_music(dispatcher, bot)
    await finish_music(dispatcher)
    result = bot.edit_message_text.await_args.kwargs
    assert "topilmadi" in result["text"].lower()
    assert "http" not in result["text"]
    dispatcher["full_music_service"].send.assert_not_awaited()
    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_failure_never_exposes_sensitive_diagnostics(dispatch):
    dispatcher, bot, service = dispatch
    service.recognize.side_effect = RuntimeError("secret-token https://signed.cdn/secret")
    await feed_music(dispatcher, bot)
    await finish_music(dispatcher)
    result = bot.edit_message_text.await_args.kwargs
    assert "secret" not in result["text"]
    dispatcher["full_music_service"].send.assert_not_awaited()
    assert not dispatcher["music_tasks"]


@pytest.mark.asyncio
async def test_callback_returns_before_slow_provider_and_rejects_duplicate(dispatch):
    dispatcher, bot, service = dispatch
    started, release = asyncio.Event(), asyncio.Event()

    async def recognize(*args):
        started.set()
        await release.wait()
        return None

    service.recognize.side_effect = recognize
    await asyncio.wait_for(feed_music(dispatcher, bot), timeout=1)
    await asyncio.wait_for(started.wait(), timeout=1)
    try:
        await feed_music(dispatcher, bot, update_id=2)
        assert service.recognize.await_count == 1
        assert bot.send_message.await_count == 1
        assert len(callback_answers(bot)) == 2
    finally:
        release.set()
        await finish_music(dispatcher)


@pytest.mark.asyncio
async def test_user_recognition_limit_stops_repeated_sequential_requests(dispatch):
    dispatcher, bot, service = dispatch
    for update_id in range(1, 5):
        await feed_music(dispatcher, bot, update_id=update_id)
        await finish_music(dispatcher)
    assert service.recognize.await_count == 3
    assert len(callback_answers(bot)) == 4


@pytest.mark.asyncio
async def test_global_audio_capacity_runs_one_and_queues_other_users(dispatch):
    dispatcher, bot, service = dispatch
    started, release = asyncio.Event(), asyncio.Event()
    in_flight = 0

    async def recognize(*args):
        nonlocal in_flight
        in_flight += 1
        if in_flight == 1:
            started.set()
        await release.wait()
        return None

    service.recognize.side_effect = recognize
    try:
        for update_id, user_id in enumerate([777, 888], start=1):
            await feed_music(dispatcher, bot, update_id=update_id, user_id=user_id,
                             message=video_message(chat_id=user_id))
        await asyncio.wait_for(started.wait(), timeout=1)
        await feed_music(dispatcher, bot, update_id=3, user_id=889,
                         message=video_message(chat_id=889))
        await asyncio.sleep(0)
        assert service.recognize.await_count == 1
        assert bot.send_message.await_count == 3
        assert len(dispatcher["music_tasks"]) == 3
        assert len(callback_answers(bot)) == 3
    finally:
        release.set()
        await finish_music(dispatcher)
    assert service.recognize.await_count == 3


@pytest.mark.asyncio
async def test_shutdown_cancels_pending_music_and_closes_service(dispatch):
    dispatcher, bot, service = dispatch
    started = asyncio.Event()

    async def recognize(*args):
        started.set()
        await asyncio.Event().wait()

    service.recognize.side_effect = recognize
    await feed_music(dispatcher, bot)
    await asyncio.wait_for(started.wait(), timeout=1)
    await asyncio.wait_for(dispatcher.emit_shutdown(bot=bot), timeout=1)
    assert not dispatcher["music_tasks"]
    service.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_during_callback_ack_never_starts_new_music_work(dispatch):
    dispatcher, bot, service = dispatch
    ack_started, release_ack = asyncio.Event(), asyncio.Event()

    async def acknowledge(method, **kwargs):
        if isinstance(method, AnswerCallbackQuery):
            ack_started.set()
            await release_ack.wait()
        return True

    bot.side_effect = acknowledge
    feeding = asyncio.create_task(feed_music(dispatcher, bot))
    try:
        await asyncio.wait_for(ack_started.wait(), timeout=1)
        await asyncio.wait_for(dispatcher.emit_shutdown(bot=bot), timeout=1)
    finally:
        release_ack.set()
        await asyncio.wait_for(feeding, timeout=1)
    await finish_music(dispatcher)
    service.recognize.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    assert not dispatcher["music_tasks"]
    service.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_disabled_music_never_recognizes(dispatch):
    dispatcher, bot, service = dispatch
    # Settings are captured by the dispatcher closure, so construct the
    # disabled variant rather than mutating unrelated dispatcher state.
    disabled = bot_module.create_dispatcher(Settings(MUSIC_ENABLED=False), MagicMock())
    await feed_music(disabled, bot)
    await finish_music(disabled)
    service.recognize.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type,has_audio,enabled,show_button", [
    ("video", True, True, True),
    ("video", None, True, True),
    ("video", False, True, False),
    ("video", True, False, False),
    ("photo", None, True, False),
    ("audio", True, True, False),
])
async def test_fresh_delivery_attaches_music_only_to_enabled_audible_videos(
    media_type, has_audio, enabled, show_button,
):
    settings = Settings(MUSIC_ENABLED=enabled)
    bot = MagicMock(send_video=AsyncMock(), send_photo=AsyncMock(), send_audio=AsyncMock())
    job = DownloadJob.create(user_id=777, chat_id=777, status_message_id=9, source_url=SOURCE_URL)
    item = MediaItem("https://cdn.test/media", "media.mp4", media_type, has_audio=has_audio)
    await worker.send_item(bot, MagicMock(), settings, job, item, 2, 2, "caption")
    sent = getattr(bot, f"send_{media_type}").await_args.kwargs
    if show_button:
        assert sent["reply_markup"].inline_keyboard[0][0].callback_data == button_data(index=1)
    elif media_type == "video" and has_audio is not False:
        assert sent["reply_markup"].inline_keyboard[0][0].text == "🎧 Video audiosi"
    else:
        assert sent.get("reply_markup") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type,enabled,show_button", [
    ("video", True, True), ("video", False, False),
    ("photo", True, False), ("audio", True, False),
])
async def test_cached_delivery_preserves_video_music_button(media_type, enabled, show_button):
    bot = MagicMock(send_video=AsyncMock(), send_photo=AsyncMock(), send_audio=AsyncMock())
    job = DownloadJob.create(user_id=777, chat_id=777, status_message_id=9, source_url=SOURCE_URL)
    await worker.send_cached_item(
        bot, MagicMock(), Settings(MUSIC_ENABLED=enabled), job,
        CachedTelegramMedia("cached-file-id", media_type), caption="caption",
    )
    sent = getattr(bot, f"send_{media_type}").await_args.kwargs
    if show_button:
        assert sent["reply_markup"].inline_keyboard[0][0].callback_data == button_data()
    elif media_type == "video":
        assert sent["reply_markup"].inline_keyboard[0][0].text == "🎧 Video audiosi"
    else:
        assert sent.get("reply_markup") is None
