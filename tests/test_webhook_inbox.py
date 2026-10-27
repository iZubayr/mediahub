import asyncio
from contextlib import asynccontextmanager
import json
from unittest.mock import AsyncMock, MagicMock

from aiogram.types import Update
import pytest

from app.config import Settings
from app.errors import QueueFull
from app.webhook_inbox import WebhookInbox, inbox_worker, process_update, update_route
from app.worker_state import WorkerActivityTracker


def pool_for(conn):
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    return pool


@pytest.mark.asyncio
async def test_idle_inbox_waits_for_notification_instead_of_polling():
    claimed = asyncio.Event()

    async def claim():
        claimed.set()
        return None

    inbox = MagicMock(activity=WorkerActivityTracker(), claim=AsyncMock(side_effect=claim))
    task = asyncio.create_task(inbox_worker(inbox, MagicMock(), MagicMock()))
    try:
        await asyncio.wait_for(claimed.wait(), timeout=0.2)
        for _ in range(20):
            await asyncio.sleep(0)
        assert inbox.claim.await_count == 1
        claimed.clear()
        inbox.activity.notify_queued()
        await asyncio.wait_for(claimed.wait(), timeout=0.2)
        assert inbox.claim.await_count == 2
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
        key = (args[0], args[1])
        if key in stored:
            return 2
        if len(stored) >= args[5]:
            return -1
        pending.add(key)
        return 1

    conn.transaction = transaction
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=fetchval)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    inbox.activity.notify_queued = MagicMock(side_effect=lambda: assert_committed(stored, pending))
    results = await asyncio.gather(*(inbox.enqueue(Update(update_id=10)) for _ in range(5)))
    assert results.count(True) == 1 and results.count(False) == 4
    assert stored == {(123, 10)}
    assert inbox.activity.notify_queued.call_count == 5


def assert_committed(stored, pending):
    assert stored and not pending


@pytest.mark.asyncio
async def test_duplicate_webhook_wakes_idle_worker_after_lost_admission_response():
    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(return_value=2))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    claimed = asyncio.Event()

    async def claim():
        claimed.set()
        return None

    inbox.claim = AsyncMock(side_effect=claim)
    worker = asyncio.create_task(inbox_worker(inbox, MagicMock(), MagicMock()))
    try:
        await asyncio.wait_for(claimed.wait(), 1)
        claimed.clear()
        # The first request committed but lost its response before notifying
        # workers. Telegram's retry must wake them without inserting again.
        assert not await inbox.enqueue(Update(update_id=10))
        await asyncio.wait_for(claimed.wait(), 0.2)
        assert inbox.claim.await_count == 2
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_finished_duplicate_does_not_trigger_extra_worker_database_probes():
    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(return_value=0))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    claimed = asyncio.Event()

    async def claim():
        claimed.set()
        return None

    inbox.claim = AsyncMock(side_effect=claim)
    worker = asyncio.create_task(inbox_worker(inbox, MagicMock(), MagicMock()))
    try:
        await asyncio.wait_for(claimed.wait(), 1)
        for _ in range(10):
            assert not await inbox.enqueue(Update(update_id=10))
            await asyncio.sleep(0)
        assert inbox.claim.await_count == 1
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("recovered", [0, 1])
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_recovery_wakes_workers_only_for_committed_interrupted_updates(recovered, cleanup_fails):
    conn = MagicMock(
        fetchval=AsyncMock(return_value=recovered),
        execute=AsyncMock(side_effect=OSError("cleanup connection lost") if cleanup_fails else None),
    )
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    inbox.activity.notify_queued = MagicMock()
    if cleanup_fails:
        with pytest.raises(OSError):
            await inbox.recover()
    else:
        await inbox.recover()
    assert inbox.activity.notify_queued.call_count == recovered


@pytest.mark.asyncio
@pytest.mark.parametrize("recovered", [0, 2])
async def test_startup_interrupts_only_this_bots_processing_updates(recovered):
    conn = MagicMock(fetchval=AsyncMock(return_value=recovered))
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    inbox.activity.notify_queued = MagicMock()
    assert await inbox.interrupt_running() == recovered
    query, bot_id = conn.fetchval.await_args.args
    assert bot_id == 123 and "bot_id=$1" in query and "status='processing'" in query
    assert "payload=NULL" in query and "status='interrupted'" in query
    assert "claimed_at <" not in query  # Fresh leases also belong to the departed process.
    assert inbox.activity.notify_queued.call_count == bool(recovered)


@pytest.mark.asyncio
async def test_full_inbox_rejects_new_update_but_acknowledges_existing_one():
    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(side_effect=[-1, 0]))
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

    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(return_value=1))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    inbox = WebhookInbox(pool_for(conn), Settings(), 123)
    bot = Bot(token="123:synthetic-test-token")
    dispatcher = MagicMock(feed_update=AsyncMock())
    try:
        update = Update.model_validate_json(json.dumps(raw), context={"bot": bot})
        assert await inbox.enqueue(update)
        insert = conn.fetchval.call_args
        payload = insert.args[5]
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
