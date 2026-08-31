import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Chat, Message, Update, User

from app import bot as bot_module, users
from app.config import Settings
from app.users import UserTracker


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(users, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.asyncio
async def test_unchanged_activity_is_debounced_but_expiry_does_not_slide(clock):
    pool = object()
    persist = AsyncMock()
    tracker = UserTracker(pool, persist=persist)
    await tracker.track(1, "user", "User")
    clock[0] = 159
    await tracker.track(1, "user", "User")
    persist.assert_awaited_once_with(pool, 1, "user", "User")
    clock[0] = 160
    await tracker.track(1, "user", "User")
    assert persist.await_count == 2


@pytest.mark.asyncio
async def test_profile_changes_and_removed_names_are_saved_immediately(clock):
    persist = AsyncMock()
    tracker = UserTracker(object(), persist=persist)
    profiles = [("old", "User"), ("new", "User"), ("new", "Renamed"), (None, None)]
    for username, first_name in profiles:
        await tracker.track(1, username, first_name)
        await tracker.track(1, username, first_name)
    assert [call.args[2:] for call in persist.await_args_list] == profiles


@pytest.mark.asyncio
async def test_failed_writes_are_retried_and_never_cached(clock):
    persist = AsyncMock(side_effect=[RuntimeError("database unavailable"), None])
    tracker = UserTracker(object(), persist=persist)
    with pytest.raises(RuntimeError, match="database unavailable"):
        await tracker.track(1, "user", "User")
    await tracker.track(1, "user", "User")
    await tracker.track(1, "user", "User")
    assert persist.await_count == 2


@pytest.mark.asyncio
async def test_concurrent_same_user_writes_are_coalesced(clock):
    started = asyncio.Event()
    release = asyncio.Event()

    async def save(*args):
        started.set()
        await release.wait()

    persist = AsyncMock(side_effect=save)
    tracker = UserTracker(object(), persist=persist)
    records = [asyncio.create_task(tracker.track(1, "user", "User")) for _ in range(20)]
    await started.wait()
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(*records)
    assert persist.await_count == 1


@pytest.mark.asyncio
async def test_changed_profile_waits_for_prior_write_without_losing_update(clock):
    started = asyncio.Event()
    release = asyncio.Event()

    async def save(pool, user_id, username, first_name):
        if username == "old":
            started.set()
            await release.wait()

    persist = AsyncMock(side_effect=save)
    tracker = UserTracker(object(), persist=persist)
    older = asyncio.create_task(tracker.track(1, "old", "User"))
    await started.wait()
    newer = asyncio.create_task(tracker.track(1, "new", "User"))
    await asyncio.sleep(0)
    assert persist.await_count == 1
    release.set()
    await asyncio.gather(older, newer)
    await tracker.track(1, "new", "User")
    assert [call.args[2] for call in persist.await_args_list] == ["old", "new"]


@pytest.mark.asyncio
async def test_cancelled_write_is_not_cached_and_other_users_can_proceed(clock):
    started = asyncio.Event()
    release = asyncio.Event()

    async def save(pool, user_id, *args):
        if user_id == 1 and not release.is_set():
            started.set()
            await release.wait()

    persist = AsyncMock(side_effect=save)
    tracker = UserTracker(object(), persist=persist)
    blocked = asyncio.create_task(tracker.track(1, "user", "User"))
    await started.wait()
    await asyncio.wait_for(tracker.track(2, "other", "Other"), timeout=1)
    blocked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await blocked
    release.set()
    await tracker.track(1, "user", "User")
    assert [call.args[1] for call in persist.await_args_list] == [1, 2, 1]


@pytest.mark.asyncio
async def test_user_cache_is_bounded_and_evicted_users_are_saved_again(clock):
    persist = AsyncMock()
    tracker = UserTracker(object(), max_entries=2, persist=persist)
    for user_id in (1, 2, 1, 3, 2):
        await tracker.track(user_id, "user", "User")
    assert [call.args[1] for call in persist.await_args_list] == [1, 2, 3, 2]
    assert len(tracker._entries) == 2


@pytest.mark.asyncio
async def test_separate_trackers_never_share_activity_cache(clock):
    persist = AsyncMock()
    pool = object()
    first = UserTracker(pool, persist=persist)
    second = UserTracker(pool, persist=persist)
    await first.track(1, "user", "User")
    await second.track(1, "user", "User")
    assert persist.await_count == 2


@pytest.mark.asyncio
async def test_direct_upsert_has_database_side_write_debounce():
    execute = AsyncMock()

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return SimpleNamespace(execute=execute)

        async def __aexit__(self, *args):
            return False

    pool = Pool()
    await users.upsert_user(pool, 1, "user", "User")
    await users.upsert_user(pool, 1, "user", "User")
    assert execute.await_count == 2
    query = execute.await_args.args[0]
    assert "IS DISTINCT FROM" in query
    assert "last_seen_at <= now() - interval '1 minute'" in query
    assert "is_blocked = false" in query


@pytest.mark.asyncio
async def test_dispatcher_reuses_tracker_but_a_new_dispatcher_records_first_use(monkeypatch):
    settings = Settings(
        telegram_bot_token="123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        database_url="postgresql://user:pass@localhost/db",
        public_base_url="https://example.com",
        telegram_webhook_secret="0123456789abcdef",
        _env_file=None,
    )
    persist = AsyncMock()
    monkeypatch.setattr(bot_module, "upsert_user", persist)
    monkeypatch.setattr(bot_module, "get_text", AsyncMock(return_value="Welcome"))
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    pool = object()
    first = bot_module.create_dispatcher(settings, pool)
    second = bot_module.create_dispatcher(settings, pool)
    bot = AsyncMock()
    bot.id = 999
    for update_id, dispatcher in enumerate((first, first, second), start=1):
        message = Message(
            message_id=update_id,
            date=datetime.now(),
            chat=Chat(id=777, type="private"),
            from_user=User(id=777, is_bot=False, username="user", first_name="User"),
            text="/start",
        )
        await dispatcher.feed_update(bot, Update(update_id=update_id, message=message))
    assert persist.await_count == 2
    assert bot.await_count == 3
