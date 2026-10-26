import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update, User, Video

from app import bot as bot_module
from app.config import Settings
from app.music_ui import music_markup
from app.runtime_settings import get_int, set_int


KEY = "music_requests_per_minute"
SOURCE = "https://www.instagram.com/reel/Find_Me-123/"


class RuntimePool:
    """In-memory persistence at the existing runtime-settings SQL boundary."""

    def __init__(self, override=None):
        self.values = {} if override is None else {KEY: override}
        self.fetch_count = 0
        self.read_started = asyncio.Event()
        self.release_reads = None
        self.fetch_error = None

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetch(self, query):
        if "SELECT text_key, text_value FROM mediahub_texts" in query:
            return []
        assert "SELECT setting_key, setting_value FROM mediahub_runtime_settings" in query
        self.fetch_count += 1
        self.read_started.set()
        if self.release_reads is not None:
            await self.release_reads.wait()
        if self.fetch_error is not None:
            raise self.fetch_error
        return [{"setting_key": key, "setting_value": value} for key, value in self.values.items()]

    async def execute(self, query, key, value, updated_by):
        assert "INSERT INTO mediahub_runtime_settings" in query
        assert updated_by == 555
        self.values[key] = value
        return "INSERT 0 1"


def _video(user_id=777, *, with_video=True):
    return Message(
        message_id=10, date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=999, is_bot=True, first_name="Bot"),
        video=Video(file_id="fixture-video", file_unique_id="fixture-unique", duration=30,
                    width=640, height=360, file_size=1024) if with_video else None,
        reply_markup=music_markup(SOURCE, 0) if with_video else None,
    )


@pytest.fixture
async def make_dispatch(monkeypatch):
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    instances = []

    def create(*, env_limit=3, override=None, concurrency=2, music_enabled=True, queue_size=10, admin_ids=""):
        pool = RuntimePool(override)
        service = SimpleNamespace(recognize=AsyncMock(return_value=None), close=AsyncMock())
        monkeypatch.setattr(bot_module, "MusicService", MagicMock(return_value=service))
        full = SimpleNamespace(send=AsyncMock(), close=AsyncMock(), get_match=MagicMock(return_value=object()))
        post = SimpleNamespace(send=AsyncMock(), close=AsyncMock())
        monkeypatch.setattr(bot_module, "FullMusicService", MagicMock(return_value=full))
        monkeypatch.setattr(bot_module, "PostAudioService", MagicMock(return_value=post))
        options = {"MUSIC_ENABLED": music_enabled, "MUSIC_FULL_ENABLED": True,
                   "MUSIC_CONCURRENCY": concurrency, "MUSIC_QUEUE_SIZE": queue_size, "ADMIN_IDS": admin_ids}
        if env_limit is not None:
            options["MUSIC_REQUESTS_PER_MINUTE"] = env_limit
        settings = Settings(_env_file=None, **options)
        dispatcher = bot_module.create_dispatcher(settings, pool)
        bot = AsyncMock()
        bot.id = 999
        bot.send_message.return_value = _video(with_video=False)
        instance = SimpleNamespace(pool=pool, service=service, full=full, post=post, settings=settings,
                                   dispatcher=dispatcher, bot=bot, closed=False)
        instances.append(instance)
        return instance

    yield create
    for instance in instances:
        if not instance.closed:
            await instance.dispatcher.emit_shutdown(bot=instance.bot)


async def _feed(instance, update_id, user_id=777, action="find"):
    markup = music_markup(SOURCE, 0)
    message = _video(user_id)
    data = markup.inline_keyboard[0][0 if action == "find" else 1].callback_data
    if action == "full":
        data = "music:audio:0123456789abcdef01234567"
        message = message.model_copy(update={"reply_markup": InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Full audio", callback_data=data),
        ]])})
    callback = CallbackQuery(
        id=f"music-{update_id}", from_user=User(id=user_id, is_bot=False, first_name="User"),
        chat_instance="fixture-chat", message=message, data=data,
    )
    await instance.dispatcher.feed_update(instance.bot, Update(update_id=update_id, callback_query=callback))


async def _finish(instance):
    tasks = tuple(instance.dispatcher["music_tasks"])
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    await asyncio.sleep(0)


async def _search(instance, update_id):
    await _feed(instance, update_id)
    await _finish(instance)


def _answers(instance):
    return [call.args[0] for call in instance.bot.call_args_list
            if call.args and isinstance(call.args[0], AnswerCallbackQuery)]


@pytest.mark.parametrize("override", [1, 5])
@pytest.mark.asyncio
async def test_persisted_music_limit_overrides_environment_in_existing_handler(make_dispatch, override):
    instance = make_dispatch(env_limit=3, override=override)
    for update_id in range(1, override + 2):
        await _search(instance, update_id)
    assert instance.service.recognize.await_count == override
    assert "limiti" in _answers(instance)[-1].text
    assert instance.pool.fetch_count == 1


@pytest.mark.asyncio
async def test_no_persisted_music_override_uses_environment_default(make_dispatch, monkeypatch):
    monkeypatch.setenv("MUSIC_REQUESTS_PER_MINUTE", "2")
    instance = make_dispatch(env_limit=None)
    assert instance.settings.music_requests_per_minute == 2
    for update_id in range(1, 4):
        await _search(instance, update_id)
    assert instance.service.recognize.await_count == 2
    assert "limiti" in _answers(instance)[-1].text


@pytest.mark.asyncio
async def test_raising_music_override_takes_effect_without_restarting_dispatcher(make_dispatch):
    instance = make_dispatch(env_limit=1, override=1)
    assert await get_int(instance.pool, KEY, instance.settings) == 1
    await _search(instance, 1)
    await _search(instance, 2)
    assert instance.service.recognize.await_count == 1
    await set_int(instance.pool, KEY, 3, updated_by=555)
    await _search(instance, 3)
    await _search(instance, 4)
    await _search(instance, 5)
    assert instance.service.recognize.await_count == 3
    assert "limiti" in _answers(instance)[-1].text
    assert instance.pool.values[KEY] == 3
    assert instance.pool.fetch_count == 2


@pytest.mark.asyncio
async def test_lowering_music_override_keeps_already_charged_attempts(make_dispatch):
    instance = make_dispatch(env_limit=3, override=3)
    assert await get_int(instance.pool, KEY, instance.settings) == 3
    await _search(instance, 1)
    await _search(instance, 2)
    await set_int(instance.pool, KEY, 1, updated_by=555)
    await _search(instance, 3)
    assert instance.service.recognize.await_count == 2
    assert "limiti" in _answers(instance)[-1].text
    # Raising above the retained count permits one more request; editing a
    # limit must neither reset attempts nor charge rejected callbacks.
    await set_int(instance.pool, KEY, 3, updated_by=555)
    await _search(instance, 4)
    await _search(instance, 5)
    assert instance.service.recognize.await_count == 3
    assert "limiti" in _answers(instance)[-1].text


@pytest.mark.parametrize("users,concurrency", [([777, 777], 2), ([777, 888], 1)])
@pytest.mark.asyncio
async def test_setting_refresh_cannot_double_admit_music_callbacks(make_dispatch, users, concurrency):
    instance = make_dispatch(env_limit=3, override=3, concurrency=concurrency)
    instance.pool.release_reads = asyncio.Event()
    release_provider = asyncio.Event()

    async def recognize(*args):
        await release_provider.wait()
        return None

    instance.service.recognize.side_effect = recognize
    callbacks = [asyncio.create_task(_feed(instance, index, user_id))
                 for index, user_id in enumerate(users, 1)]
    try:
        await asyncio.wait_for(instance.pool.read_started.wait(), timeout=1)
        await asyncio.sleep(0)
        assert all(not callback.done() for callback in callbacks)
        instance.service.recognize.assert_not_awaited()
        instance.pool.release_reads.set()
        await asyncio.wait_for(asyncio.gather(*callbacks), timeout=1)
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count == 1
        assert len(instance.dispatcher["music_tasks"]) == len(set(users))
        if len(set(users)) == 1:
            assert any("davom" in (answer.text or "") for answer in _answers(instance))
    finally:
        instance.pool.release_reads.set()
        release_provider.set()
        await asyncio.wait_for(asyncio.gather(*callbacks), timeout=1)
        await _finish(instance)


@pytest.mark.parametrize("action", ["find", "full", "post"])
@pytest.mark.asyncio
async def test_shutdown_while_music_setting_refresh_waits_does_not_start_work(make_dispatch, action):
    instance = make_dispatch(override=3)
    instance.pool.release_reads = asyncio.Event()
    callback = asyncio.create_task(_feed(instance, 1, action=action))
    try:
        await asyncio.wait_for(instance.pool.read_started.wait(), timeout=1)
        await asyncio.wait_for(instance.dispatcher.emit_shutdown(bot=instance.bot), timeout=1)
        instance.closed = True
    finally:
        instance.pool.release_reads.set()
        await asyncio.wait_for(callback, timeout=1)
        await _finish(instance)
    instance.service.recognize.assert_not_awaited()
    instance.full.send.assert_not_awaited()
    instance.post.send.assert_not_awaited()
    instance.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_transient_music_limit_read_failure_uses_environment_default(make_dispatch):
    instance = make_dispatch(env_limit=1, override=5)
    instance.pool.fetch_error = OSError("fixture settings read failed")
    await _search(instance, 1)
    await _search(instance, 2)
    assert instance.service.recognize.await_count == 1
    assert "limiti" in _answers(instance)[-1].text
    assert instance.pool.fetch_count >= 1


@pytest.mark.parametrize("action,music_enabled", [("full", True), ("post", True), ("post", False)])
@pytest.mark.asyncio
async def test_audio_actions_apply_updated_runtime_limit(make_dispatch, action, music_enabled):
    instance = make_dispatch(env_limit=3, override=1, music_enabled=music_enabled)
    await set_int(instance.pool, "music_downloads_per_minute", 1, updated_by=555)
    service = instance.full if action == "full" else instance.post
    for update_id in (1, 2):
        await _feed(instance, update_id, action=action)
        await _finish(instance)
    assert service.send.await_count == 1
    assert "limiti" in _answers(instance)[-1].text
    await set_int(instance.pool, "music_downloads_per_minute", 2, updated_by=555)
    await _feed(instance, 3, action=action)
    await _finish(instance)
    assert service.send.await_count == 2


@pytest.mark.asyncio
async def test_music_and_audio_actions_have_separate_attempt_histories(make_dispatch):
    instance = make_dispatch(override=2)
    for update_id, action in enumerate(("find", "full", "post"), 1):
        await _feed(instance, update_id, action=action)
        await _finish(instance)
    instance.service.recognize.assert_awaited_once()
    instance.full.send.assert_awaited_once()
    instance.post.send.assert_awaited_once()
    await _feed(instance, 4, action="post")
    await _finish(instance)
    await _feed(instance, 5, action="full")
    await _finish(instance)
    assert instance.post.send.await_count == 2
    instance.full.send.assert_awaited_once()
    assert "limiti" in _answers(instance)[-1].text


@pytest.mark.asyncio
async def test_post_audio_has_its_own_parallel_limit_after_settings_read(make_dispatch):
    instance = make_dispatch(override=3, concurrency=2)
    instance.pool.release_reads = asyncio.Event()
    release = asyncio.Event()
    async def hold(*args, **kwargs):
        await release.wait()
    instance.service.recognize.side_effect = hold
    instance.full.send.side_effect = hold
    instance.post.send.side_effect = hold
    callbacks = [asyncio.create_task(_feed(instance, index, user_id=777 + index, action=action))
                 for index, action in enumerate(("find", "full", "post"), 1)]
    try:
        await asyncio.wait_for(instance.pool.read_started.wait(), timeout=1)
        instance.pool.release_reads.set()
        await asyncio.wait_for(asyncio.gather(*callbacks), timeout=1)
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count + instance.full.send.await_count == 2
        assert instance.post.send.await_count == 1
        assert len(instance.dispatcher["music_tasks"]) == 3
    finally:
        instance.pool.release_reads.set()
        release.set()
        await asyncio.gather(*callbacks)
        await _finish(instance)


@pytest.mark.asyncio
async def test_parallel_users_can_be_increased_without_restarting_and_queue_drains(make_dispatch):
    instance = make_dispatch(concurrency=1, queue_size=1)
    entered, release = asyncio.Event(), asyncio.Event()
    async def hold(*args):
        entered.set()
        await release.wait()
        return None
    instance.service.recognize.side_effect = hold
    try:
        await _feed(instance, 1, 777)
        await entered.wait()
        await _feed(instance, 2, 888)
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count == 1
        assert len(instance.dispatcher["music_tasks"]) == 2
        assert any("navbatga" in call.kwargs["text"] for call in instance.bot.send_message.await_args_list)
        await _feed(instance, 3, 999)
        assert "to‘lgan" in _answers(instance)[-1].text
        await set_int(instance.pool, "music_concurrency", 2, updated_by=555)
        await _feed(instance, 4, 888)  # refreshes settings, still rejects a duplicate user
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count == 2
        assert instance.service.concurrency == 2
    finally:
        release.set()
        await _finish(instance)


@pytest.mark.asyncio
async def test_queue_full_rejection_does_not_spend_user_rate_limit(make_dispatch):
    instance = make_dispatch(concurrency=1, queue_size=0, override=1)
    entered, release = asyncio.Event(), asyncio.Event()
    async def hold(*args):
        entered.set()
        await release.wait()
    instance.service.recognize.side_effect = hold
    try:
        await _feed(instance, 1, 777)
        await entered.wait()
        await _feed(instance, 2, 888)
        assert "to‘lgan" in _answers(instance)[-1].text
    finally:
        release.set()
        await _finish(instance)
    await _feed(instance, 3, 888)
    await _finish(instance)
    assert instance.service.recognize.await_count == 2


@pytest.mark.asyncio
async def test_shutdown_cancels_queued_users_without_starting_their_work(make_dispatch):
    instance = make_dispatch(concurrency=1)
    entered = asyncio.Event()
    async def hold(*args):
        entered.set()
        await asyncio.Event().wait()
    instance.service.recognize.side_effect = hold
    await _feed(instance, 1, 777)
    await entered.wait()
    await _feed(instance, 2, 888)
    await asyncio.sleep(0)
    await instance.dispatcher.emit_shutdown(bot=instance.bot)
    instance.closed = True
    instance.service.recognize.assert_awaited_once()
    assert not instance.dispatcher["music_tasks"]


@pytest.mark.asyncio
async def test_admin_save_immediately_wakes_queue_without_another_music_callback(make_dispatch, monkeypatch):
    instance = make_dispatch(concurrency=1, admin_ids="555")
    monkeypatch.setattr(bot_module, "upsert_user", AsyncMock())
    entered, release = asyncio.Event(), asyncio.Event()
    async def hold(*args):
        entered.set()
        await release.wait()
    instance.service.recognize.side_effect = hold
    try:
        await _feed(instance, 1, 777)
        await entered.wait()
        await _feed(instance, 2, 888)
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count == 1
        callback = CallbackQuery(id="admin-edit", from_user=User(id=555, is_bot=False, first_name="Admin"),
            chat_instance="chat", message=_video(555, with_video=False), data="admin:dolimit:music_concurrency")
        await instance.dispatcher.feed_update(instance.bot, Update(update_id=3, callback_query=callback))
        message = Message(message_id=11, date=datetime.now(timezone.utc), chat=Chat(id=555,type="private"),
            from_user=User(id=555,is_bot=False,first_name="Admin"), text="2")
        await instance.dispatcher.feed_update(instance.bot, Update(update_id=4,message=message))
        await asyncio.sleep(0)
        assert instance.service.recognize.await_count == 2
        assert instance.pool.values["music_concurrency"] == 2
    finally:
        release.set()
        await _finish(instance)
