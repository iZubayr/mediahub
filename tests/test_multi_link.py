from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import Chat, Message, Update, User

from app.bot import create_dispatcher
from app.config import Settings
from app.texts import TEXT_DEFS_BY_KEY


def _settings(monkeypatch, **overrides) -> Settings:
    base = {
        "TELEGRAM_BOT_TOKEN": "123456:ABCDEFabcdefGHIJKLmnopQRSTUVwxyz1234567",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "PUBLIC_BASE_URL": "https://example.com",
        "TELEGRAM_WEBHOOK_SECRET": "0123456789abcdef",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    return Settings()


def _make_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.id = 999
    return bot


def _make_message(text: str, user_id: int = 777) -> Message:
    user = User(id=user_id, is_bot=False, first_name="User")
    chat = Chat(id=user_id, type="private")
    return Message(message_id=1, date=datetime.now(), chat=chat, from_user=user, text=text)


async def _fake_get_text(pool, key, **format_args):
    template = TEXT_DEFS_BY_KEY[key].default
    return template.format(**format_args) if format_args else template


@pytest.fixture(autouse=True)
def _patch_common(monkeypatch):
    monkeypatch.setattr("app.bot.get_text", _fake_get_text)
    monkeypatch.setattr("app.force_sub.list_channels", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.bot.upsert_user", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "app.limits.RateLimiter.allow_download", AsyncMock(return_value=(True, True))
    )


@pytest.mark.asyncio
async def test_multiple_links_in_one_message_are_all_enqueued(monkeypatch) -> None:
    """Regression test for a real bug: a message containing several
    Instagram links only had the first one processed (extract_url only
    ever found one URL). All valid links in the message must be enqueued
    independently."""
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    enqueue_mock = AsyncMock(return_value=True)
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue_mock)

    dispatcher = create_dispatcher(settings, FakePool())  # no activity_tracker -> always queues
    bot = _make_bot()
    text = (
        "https://www.instagram.com/reel/AAA111/ "
        "https://www.instagram.com/p/BBB222/ "
        "https://www.instagram.com/reel/CCC333/"
    )
    message = _make_message(text)
    update = Update(update_id=1, message=message)

    await dispatcher.feed_update(bot, update)

    assert enqueue_mock.await_count == 3
    enqueued_urls = {call.args[0].source_url for call in enqueue_mock.call_args_list}
    assert enqueued_urls == {
        "https://www.instagram.com/reel/AAA111/",
        "https://www.instagram.com/p/BBB222/",
        "https://www.instagram.com/reel/CCC333/",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("link_count", [4, 15])
async def test_one_users_batch_reaches_scheduler_and_charges_one_message(monkeypatch, link_count):
    settings = _settings(monkeypatch, MAX_ACTIVE_JOBS_PER_USER="2", WORKER_CONCURRENCY="10")
    limiter = AsyncMock(return_value=(True, True))
    monkeypatch.setattr("app.limits.RateLimiter.allow_download", limiter)
    scheduler = MagicMock(submit=AsyncMock(return_value=True))
    queue = AsyncMock()
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", queue)
    dispatcher = create_dispatcher(settings, MagicMock(), scheduler=scheduler)
    shortcodes = ["DPdRnf5jEFX", "DexU9ecMrfL", "DexUhwMMJvA", "DeZ5rEasopZ"] if link_count == 4 else [f"batch{index}" for index in range(link_count)]
    text = "\n".join(f"https://www.instagram.com/reel/{code}/?utm_source=ig_web_button_share_sheet" for code in shortcodes)
    await dispatcher.feed_update(_make_bot(), Update(update_id=10, message=_make_message(text)))
    limiter.assert_awaited_once_with(777, count=link_count)
    assert scheduler.submit.await_count == link_count
    jobs = [call.args[0] for call in scheduler.submit.await_args_list]
    assert all(job.user_id == 777 and job.source_link_count == link_count for job in jobs)
    assert len({job.source_url for job in jobs}) == link_count
    queue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,key", [((False, False), "rate_limited"), ((True, False), "daily_limit_reached")])
async def test_rejected_batch_is_reported_once_before_scheduling(monkeypatch, decision, key):
    monkeypatch.setattr("app.limits.RateLimiter.allow_download", AsyncMock(return_value=decision))
    scheduler = MagicMock(submit=AsyncMock(return_value=True))
    bot = _make_bot()
    dispatcher = create_dispatcher(_settings(monkeypatch), MagicMock(), scheduler=scheduler)
    await dispatcher.feed_update(bot, Update(update_id=11, message=_make_message(
        "https://instagram.com/reel/one/ https://instagram.com/reel/two/")))
    scheduler.submit.assert_not_awaited()
    assert bot.await_count == 1
    assert bot.call_args.args[0].text == TEXT_DEFS_BY_KEY[key].default


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://www.instagram.com/reel/ABC123/",
    "https://www.instagram.com/p/FixturePost_A1/",
])
async def test_single_link_still_works_as_before(monkeypatch, url) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    enqueue_mock = AsyncMock(return_value=True)
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue_mock)

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    message = _make_message(url)
    update = Update(update_id=2, message=message)

    await dispatcher.feed_update(bot, update)

    enqueue_mock.assert_awaited_once()
    assert enqueue_mock.call_args.args[0].source_url == url


@pytest.mark.asyncio
async def test_story_link_is_enqueued_for_an_admin_only(monkeypatch, tmp_path) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\ttest\n")
    settings = _settings(monkeypatch, ADMIN_IDS="555", INSTAGRAM_COOKIES_FILE=str(cookie_file), INSTAGRAM_STORY_COOKIES_ENABLED="true")

    class FakePool:
        pass

    enqueue_mock = AsyncMock(return_value=True)
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue_mock)
    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    story_url = "https://www.instagram.com/stories/someone/123456/"
    update = Update(update_id=4, message=_make_message(story_url, user_id=555))

    await dispatcher.feed_update(bot, update)

    enqueue_mock.assert_awaited_once()
    assert enqueue_mock.call_args.args[0].source_url == story_url


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://instagram.com/stories/person/123/",
    "https://www.instagram.com/stories/fixture_profile/",
])
async def test_admin_story_does_not_read_cookie_without_explicit_opt_in(monkeypatch, url) -> None:
    settings = _settings(monkeypatch, ADMIN_IDS="555", INSTAGRAM_COOKIES_FILE="unused-owner-session",
        INSTAGRAM_STORY_COOKIES_ENABLED="false", STORY_ANONYMOUS_PROVIDER="disabled")
    enqueue = AsyncMock()
    read_session = MagicMock(side_effect=AssertionError("Disabled story cookies must not be read"))
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue)
    monkeypatch.setattr("app.bot.require_story_session", read_session)
    dispatcher = create_dispatcher(settings, MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=400,
        message=_make_message(url, user_id=555)))
    read_session.assert_not_called()
    enqueue.assert_not_awaited()
    assert "Public story olish xizmati yoqilmagan" in bot.call_args.args[0].text


@pytest.mark.asyncio
async def test_story_link_remains_rejected_for_a_regular_user(monkeypatch) -> None:
    settings = _settings(monkeypatch, ADMIN_IDS="555")

    class FakePool:
        pass

    enqueue_mock = AsyncMock(return_value=True)
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue_mock)
    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    update = Update(
        update_id=5,
        message=_make_message("https://www.instagram.com/stories/someone/123456/", user_id=777),
    )

    await dispatcher.feed_update(bot, update)

    enqueue_mock.assert_not_awaited()
    assert bot.called is True


@pytest.mark.asyncio
async def test_opted_in_admin_without_cookie_is_rejected_before_limits_and_queue(monkeypatch):
    settings = _settings(monkeypatch, ADMIN_IDS="555", INSTAGRAM_STORY_COOKIES_ENABLED="true")
    enqueue = AsyncMock(return_value=True)
    allow_download = AsyncMock()
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue)
    monkeypatch.setattr("app.limits.RateLimiter.allow_download", allow_download)
    dispatcher = create_dispatcher(settings, MagicMock())
    bot = _make_bot()
    await dispatcher.feed_update(bot, Update(update_id=6, message=_make_message("https://instagram.com/stories/person/123/", user_id=555)))
    enqueue.assert_not_awaited()
    allow_download.assert_not_awaited()
    assert "cookie" in bot.call_args.args[0].text


@pytest.mark.asyncio
async def test_public_story_mode_accepts_regular_user_without_a_cookie(monkeypatch):
    settings = _settings(monkeypatch, ADMIN_IDS="555", STORY_ANONYMOUS_PROVIDER="storysaver")
    enqueue = AsyncMock(return_value=True)
    session = MagicMock(side_effect=AssertionError("No cookie precheck in public mode"))
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue)
    monkeypatch.setattr("app.bot.require_story_session", session)
    dispatcher = create_dispatcher(settings, MagicMock())
    await dispatcher.feed_update(_make_bot(), Update(update_id=12,
        message=_make_message("https://instagram.com/stories/nasa/4012912506531989349/", user_id=777)))
    enqueue.assert_awaited_once()
    session.assert_not_called()


@pytest.mark.asyncio
async def test_mixed_valid_and_invalid_links_processes_only_valid_ones(monkeypatch) -> None:
    settings = _settings(monkeypatch)

    class FakePool:
        pass

    enqueue_mock = AsyncMock(return_value=True)
    monkeypatch.setattr("app.queue.DownloadQueue.enqueue_with_slot", enqueue_mock)

    dispatcher = create_dispatcher(settings, FakePool())
    bot = _make_bot()
    text = (
        "https://www.instagram.com/reel/AAA111/ "
        "https://example.com/not-instagram/ "
        "https://www.instagram.com/p/BBB222/"
    )
    message = _make_message(text)
    update = Update(update_id=3, message=message)

    await dispatcher.feed_update(bot, update)

    assert enqueue_mock.await_count == 2
    enqueued_urls = {call.args[0].source_url for call in enqueue_mock.call_args_list}
    assert enqueued_urls == {
        "https://www.instagram.com/reel/AAA111/",
        "https://www.instagram.com/p/BBB222/",
    }
