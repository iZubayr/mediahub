import asyncio
from contextlib import asynccontextmanager
import json
from unittest.mock import AsyncMock, MagicMock

from aiogram.types import Update
import pytest

from app.config import Settings
from app.errors import QueueFull
from app.webhook_inbox import WebhookInbox, process_update, update_route


def pool_for(conn):
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool


@pytest.mark.asyncio
async def test_concurrent_duplicate_delivery_is_stored_once_and_wakes_after_commit():
    lock = asyncio.Lock()
    stored = set()
    pending = set()
    conn = MagicMock()

    @asynccontextmanager
    async def transaction():
        async with lock:
            yield
            stored.update(pending)
            pending.clear()

    async def fetchval(sql, *args):
        if "SELECT 1" in sql:
            return 1 if (args[0], args[1]) in stored else None
        return len(stored)

    async def execute(sql, *args):
        if "INSERT INTO" in sql:
            pending.add((args[0], args[1]))

    conn.transaction = transaction
    conn.execute = AsyncMock(side_effect=execute)
    conn.fetchval = AsyncMock(side_effect=fetchval)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    inbox.activity.notify_queued = MagicMock(side_effect=lambda: assert_committed(stored, pending))
    results = await asyncio.gather(*(inbox.enqueue(Update(update_id=10)) for _ in range(5)))
    assert results.count(True) == 1 and results.count(False) == 4
    assert stored == {(123, 10)}
    inbox.activity.notify_queued.assert_called_once()


def assert_committed(stored, pending):
    assert stored and not pending


@pytest.mark.asyncio
async def test_full_inbox_rejects_new_update_but_acknowledges_existing_one():
    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(side_effect=[None, 1, 1]))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    inbox = WebhookInbox(pool_for(conn), Settings(WEBHOOK_MAX_PENDING_UPDATES=1), 123)
    with pytest.raises(QueueFull):
        await inbox.enqueue(Update(update_id=11))
    assert not await inbox.enqueue(Update(update_id=10))
    assert all("INSERT" not in call.args[0] for call in conn.execute.call_args_list)


@pytest.mark.asyncio
async def test_processing_failure_is_not_replayed():
    inbox = MagicMock(finish=AsyncMock(), interrupt=AsyncMock())
    dispatcher = MagicMock(feed_update=AsyncMock(side_effect=RuntimeError("partially handled")))
    bot = MagicMock(send_message=AsyncMock())
    row = {"update_id": 1, "payload": '{"update_id":1}', "status": "queued", "chat_id": 2}
    await process_update(inbox, dispatcher, bot, row)
    dispatcher.feed_update.assert_awaited_once()
    inbox.finish.assert_awaited_once_with(1, "failed")


@pytest.mark.asyncio
async def test_interrupted_update_reports_failure_without_replaying_handler():
    inbox = MagicMock(finish=AsyncMock())
    dispatcher = MagicMock(feed_update=AsyncMock())
    bot = MagicMock(send_message=AsyncMock())
    await process_update(inbox, dispatcher, bot, {"update_id": 1, "status": "interrupted", "payload": None, "chat_id": 2})
    dispatcher.feed_update.assert_not_awaited()
    bot.send_message.assert_awaited_once()
    inbox.finish.assert_awaited_once_with(1, "failed")


@pytest.mark.asyncio
async def test_shutdown_keeps_unfinished_update_for_interruption_notice():
    started = asyncio.Event()

    async def feed(*args):
        started.set()
        await asyncio.Event().wait()

    inbox = MagicMock(finish=AsyncMock(), interrupt=AsyncMock())
    dispatcher = MagicMock(feed_update=feed)
    task = asyncio.create_task(process_update(inbox, dispatcher, MagicMock(), {"update_id": 1, "status": "queued", "payload": '{"update_id":1}', "chat_id": 2}))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    inbox.interrupt.assert_awaited_once_with(1)
    inbox.finish.assert_not_awaited()


def test_callback_and_message_from_same_chat_share_ordering_key():
    message = {"message_id": 1, "date": 0, "chat": {"id": 22, "type": "private"}, "from": {"id": 22, "is_bot": False, "first_name": "test"}}
    msg = Update.model_validate({"update_id": 1, "message": message})
    callback = Update.model_validate({"update_id": 2, "callback_query": {"id": "c", "chat_instance": "i", "from": message["from"], "message": message, "data": "admin:menu"}})
    assert update_route(msg) == update_route(callback) == ("chat:22", 22)


@pytest.mark.parametrize("kind", ["message", "reply", "callback", "edited_message"])
@pytest.mark.parametrize("preview", [{}, {"is_disabled": True}, {"is_disabled": False, "prefer_small_media": None}])
@pytest.mark.asyncio
async def test_link_preview_update_roundtrips_through_inbox_without_serializing_defaults(kind, preview):
    from aiogram import Bot

    message = {
        "message_id": 7, "date": 1725091200,
        "chat": {"id": 22, "type": "private"},
        "from": {"id": 22, "is_bot": False, "first_name": "Sinov"},
        "text": "https://www.instagram.com/reel/test/",
        "link_preview_options": preview,
        "future_telegram_field": {"value": 0, "enabled": False},
    }
    if kind == "callback":
        raw = {"update_id": 33, "callback_query": {"id": "c", "chat_instance": "i", "from": message["from"], "message": message, "data": "check"}}
    elif kind == "reply":
        raw = {"update_id": 33, "message": {**message, "message_id": 8, "reply_to_message": message}}
    else:
        raw = {"update_id": 33, kind: message}

    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(side_effect=[None, 0]))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    bot = Bot(token="123:synthetic-test-token")
    dispatcher = MagicMock(feed_update=AsyncMock())
    try:
        update = Update.model_validate_json(json.dumps(raw), context={"bot": bot})
        assert await inbox.enqueue(update)
        insert = next(call for call in conn.execute.call_args_list if "INSERT INTO" in call.args[0])
        payload = insert.args[-1]
        stored = json.loads(payload)
        nested = (stored["callback_query"]["message"] if kind == "callback" else
                  stored["message"]["reply_to_message"] if kind == "reply" else stored[kind])
        assert nested["link_preview_options"] == preview
        assert nested["from"] == message["from"] and "from_user" not in nested
        assert nested["future_telegram_field"] == message["future_telegram_field"]
        assert "synthetic-test-token" not in payload
        await process_update(inbox, dispatcher, bot, {"update_id": 33, "status": "queued", "chat_id": 22, "payload": payload})
        restored = dispatcher.feed_update.call_args.args[1]
        assert restored.bot is bot
        assert restored.model_dump_json(exclude_unset=True, by_alias=True) == payload
    finally:
        await bot.session.close()
