import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.enums import ChatMemberStatus
from aiogram.types import ChatMemberLeft, ChatMemberMember, Message, User

from app.channels import ForceSubChannel
from app.config import Settings
from app.force_sub import ForceSubscribeMiddleware, invalidate_channel_cache


@pytest.fixture(autouse=True)
def _stub_prompt_text(monkeypatch):
    monkeypatch.setattr("app.force_sub.get_text", AsyncMock(return_value="Obuna bo‘ling"))


def _settings(monkeypatch, **overrides) -> Settings:
    base = {
        "TELEGRAM_BOT_TOKEN": "test-token",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "PUBLIC_BASE_URL": "https://example.com",
        "TELEGRAM_WEBHOOK_SECRET": "0123456789abcdef",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    return Settings()


def _one_channel() -> list[ForceSubChannel]:
    return [
        ForceSubChannel(
            channel_id=1,
            chat_ref="@testchan",
            title="Test Channel",
            invite_link=None,
            added_by=1,
        )
    ]


@pytest.mark.asyncio
async def test_subscribed_user_passes_through(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    monkeypatch.setattr(
        "app.force_sub.list_channels", AsyncMock(return_value=_one_channel())
    )

    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        return_value=ChatMemberMember(user=user, status=ChatMemberStatus.MEMBER)
    )

    message = MagicMock(spec=Message)
    message.from_user = user

    called = False

    async def handler(event, data):
        nonlocal called
        called = True
        return "ok"

    result = await middleware(handler, message, {"bot": bot})
    assert called is True
    assert result == "ok"


@pytest.mark.asyncio
async def test_unsubscribed_user_is_blocked_and_prompted(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    monkeypatch.setattr(
        "app.force_sub.list_channels", AsyncMock(return_value=_one_channel())
    )

    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        return_value=ChatMemberLeft(user=user, status=ChatMemberStatus.LEFT)
    )

    message = MagicMock(spec=Message)
    message.from_user = user
    message.answer = AsyncMock()

    called = False

    async def handler(event, data):
        nonlocal called
        called = True
        return "ok"

    await middleware(handler, message, {"bot": bot})
    assert called is False
    assert message.answer.called is True


@pytest.mark.asyncio
async def test_admin_bypasses_membership_check(monkeypatch) -> None:
    settings = _settings(monkeypatch, ADMIN_IDS="555")
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    monkeypatch.setattr(
        "app.force_sub.list_channels", AsyncMock(return_value=_one_channel())
    )

    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(side_effect=AssertionError("should not be called for admins"))

    message = MagicMock(spec=Message)
    message.from_user = user

    called = False

    async def handler(event, data):
        nonlocal called
        called = True
        return "ok"

    await middleware(handler, message, {"bot": bot})
    assert called is True
    bot.get_chat_member.assert_not_called()


@pytest.mark.asyncio
async def test_no_channels_registered_skips_check_entirely(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    monkeypatch.setattr(
        "app.force_sub.list_channels", AsyncMock(return_value=[])
    )

    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(side_effect=AssertionError("should not be called"))

    message = MagicMock(spec=Message)
    message.from_user = user

    async def handler(event, data):
        return "ok"

    result = await middleware(handler, message, {"bot": bot})
    assert result == "ok"
    bot.get_chat_member.assert_not_called()


@pytest.mark.asyncio
async def test_bot_not_admin_in_channel_fails_open_for_that_channel(monkeypatch) -> None:
    """If the bot can't check membership (e.g. not an admin in the channel),
    that channel is skipped rather than blocking every user."""
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import GetChatMember

    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    monkeypatch.setattr(
        "app.force_sub.list_channels", AsyncMock(return_value=_one_channel())
    )

    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        side_effect=TelegramBadRequest(
            method=GetChatMember(chat_id="@testchan", user_id=555),
            message="Bad Request: not enough rights",
        )
    )

    message = MagicMock(spec=Message)
    message.from_user = user

    called = False

    async def handler(event, data):
        nonlocal called
        called = True
        return "ok"

    result = await middleware(handler, message, {"bot": bot})
    assert called is True
    assert result == "ok"


@pytest.mark.asyncio
async def test_subscribed_membership_is_reused_for_repeated_messages(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    channel = _one_channel()[0]
    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        return_value=ChatMemberMember(user=user, status=ChatMemberStatus.MEMBER)
    )

    assert await middleware._check_one_channel(bot, user.id, channel) is False
    assert await middleware._check_one_channel(bot, user.id, channel) is False

    bot.get_chat_member.assert_awaited_once()


@pytest.mark.asyncio
async def test_force_sub_recheck_bypasses_cached_missing_result(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    channel = _one_channel()[0]
    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        side_effect=[
            ChatMemberLeft(user=user, status=ChatMemberStatus.LEFT),
            ChatMemberMember(user=user, status=ChatMemberStatus.MEMBER),
        ]
    )

    assert await middleware._check_one_channel(bot, user.id, channel) is True
    assert (
        await middleware._check_one_channel(
            bot, user.id, channel, refresh_missing=True
        )
        is False
    )

    assert bot.get_chat_member.await_count == 2


@pytest.mark.asyncio
async def test_channel_edit_invalidates_membership_shortcuts(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    middleware = ForceSubscribeMiddleware(settings, pool=MagicMock())
    channel = _one_channel()[0]
    user = User(id=555, is_bot=False, first_name="Test")
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(
        return_value=ChatMemberMember(user=user, status=ChatMemberStatus.MEMBER)
    )

    assert await middleware._check_one_channel(bot, user.id, channel) is False
    invalidate_channel_cache()
    assert await middleware._check_one_channel(bot, user.id, channel) is False

    assert bot.get_chat_member.await_count == 2


@pytest.mark.asyncio
async def test_channel_cache_does_not_leak_between_pools(monkeypatch) -> None:
    settings = _settings(monkeypatch)
    first = ForceSubscribeMiddleware(settings, pool=MagicMock())
    second = ForceSubscribeMiddleware(settings, pool=MagicMock())
    fetch = AsyncMock(side_effect=[_one_channel(), []])
    monkeypatch.setattr("app.force_sub.list_channels", fetch)

    assert await first._get_channels() == _one_channel()
    assert await second._get_channels() == []
    assert fetch.await_count == 2


@pytest.mark.asyncio
async def test_channel_edit_during_refresh_discards_stale_snapshot(monkeypatch) -> None:
    middleware = ForceSubscribeMiddleware(_settings(monkeypatch), pool=MagicMock())
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fetch(pool):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            return _one_channel()
        return []

    monkeypatch.setattr("app.force_sub.list_channels", fetch)
    task = asyncio.create_task(middleware._get_channels())
    await started.wait()
    invalidate_channel_cache()
    release.set()

    assert await task == []
    assert await middleware._get_channels() == []
    assert calls == 2


@pytest.mark.asyncio
async def test_concurrent_channel_reads_share_one_refresh(monkeypatch) -> None:
    middleware = ForceSubscribeMiddleware(_settings(monkeypatch), pool=MagicMock())
    fetch = AsyncMock(return_value=_one_channel())
    monkeypatch.setattr("app.force_sub.list_channels", fetch)
    results = await asyncio.gather(*(middleware._get_channels() for _ in range(10)))
    assert all(result == _one_channel() for result in results)
    fetch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_member", [False, True])
async def test_restricted_status_uses_actual_membership(monkeypatch, is_member) -> None:
    middleware = ForceSubscribeMiddleware(_settings(monkeypatch), pool=MagicMock())
    bot = MagicMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(
        status=ChatMemberStatus.RESTRICTED, is_member=is_member
    ))
    assert await middleware._check_one_channel(bot, 555, _one_channel()[0]) is not is_member


@pytest.mark.asyncio
async def test_membership_cache_is_isolated_by_bot(monkeypatch) -> None:
    middleware = ForceSubscribeMiddleware(_settings(monkeypatch), pool=MagicMock())
    subscribed_bot, other_bot = MagicMock(id=1), MagicMock(id=2)
    subscribed_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER))
    other_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.LEFT))
    assert await middleware._check_one_channel(subscribed_bot, 555, _one_channel()[0]) is False
    assert await middleware._check_one_channel(other_bot, 555, _one_channel()[0]) is True


@pytest.mark.asyncio
async def test_join_prompt_uses_admin_customized_text(monkeypatch) -> None:
    middleware = ForceSubscribeMiddleware(_settings(monkeypatch), pool=MagicMock())
    monkeypatch.setattr("app.force_sub.get_text", AsyncMock(return_value="Yangi obuna matni"))
    message = MagicMock(spec=Message)
    message.answer = AsyncMock()
    await middleware._prompt_join(message, _one_channel())
    assert message.answer.call_args.args[0] == "Yangi obuna matni"
