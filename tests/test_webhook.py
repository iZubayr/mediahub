import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app import webhook
from app.config import Settings
from app.errors import QueueFull


def settings(**kwargs):
    return Settings(TELEGRAM_BOT_TOKEN="123:fake", DATABASE_URL="postgresql://unused",
                    PUBLIC_BASE_URL="https://bot.example", TELEGRAM_WEBHOOK_SECRET="s" * 32, **kwargs)


@pytest.fixture
def configured_app():
    app = webhook.create_app(settings())
    app.state.settings = settings()
    app.state.ready = True
    app.state.bot = MagicMock()
    app.state.inbox = MagicMock(enqueue=AsyncMock(return_value=True))
    app.state.tasks = []
    app.state.revision = "test-build"
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("secret,status", [(None, 403), ("wrong", 403), ("s" * 32, 200)])
async def test_webhook_authenticates_before_persisting(configured_app, secret, status):
    headers = {} if secret is None else {"X-Telegram-Bot-Api-Secret-Token": secret}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.post("/telegram/webhook", headers=headers, json={"update_id": 123})
    assert response.status_code == status
    assert configured_app.state.inbox.enqueue.await_count == (1 if status == 200 else 0)


@pytest.mark.asyncio
async def test_webhook_does_not_acknowledge_until_commit(configured_app):
    entered, commit = asyncio.Event(), asyncio.Event()

    async def enqueue(update):
        entered.set()
        await commit.wait()

    configured_app.state.inbox.enqueue.side_effect = enqueue
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        task = asyncio.create_task(client.post("/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32}, json={"update_id": 1}))
        await entered.wait()
        assert not task.done()
        commit.set()
        assert (await task).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('admitted,status', [(True,200),(False,503)])
async def test_ephemeral_inline_queries_bypass_durable_message_queue(configured_app, admitted, status):
    configured_app.state.inline_service = MagicMock(submit=MagicMock(return_value=admitted))
    configured_app.state.dispatcher = MagicMock()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url='http://local') as client:
        response = await client.post('/telegram/webhook', headers={'X-Telegram-Bot-Api-Secret-Token':'s'*32},
            json={'update_id':1,'inline_query':{'id':'query','from':{'id':123,'is_bot':False,'first_name':'Test'},
                'query':'https://instagram.com/reel/test/','offset':''}})
    assert response.status_code == status
    configured_app.state.inbox.enqueue.assert_not_called()
    configured_app.state.inline_service.submit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [QueueFull("full"), RuntimeError("secret database error"), TimeoutError()])
async def test_unpersisted_updates_return_retryable_error(configured_app, error):
    configured_app.state.inbox.enqueue.side_effect = error
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.post("/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32}, json={"update_id": 1})
    assert response.status_code == 503 and "secret" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("body,status", [(b"broken JSON", 400), (b'{}', 400), (b"x" * 262145, 413)], ids=["bad-json", "missing-id", "oversized"])
async def test_invalid_or_large_body_is_never_enqueued(configured_app, body, status):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.post("/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32}, content=body)
    assert response.status_code == status
    configured_app.state.inbox.enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_update_is_acknowledged_without_dispatch(configured_app):
    configured_app.state.inbox.enqueue.return_value = False
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.post("/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32}, json={"update_id": 1})
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_real_inbox_accepts_webhook_with_link_preview(configured_app):
    from app.webhook_inbox import WebhookInbox

    conn = MagicMock(execute=AsyncMock(), fetchval=AsyncMock(return_value=1))
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    configured_app.state.inbox = WebhookInbox(pool, configured_app.state.settings, 123)
    raw = {"update_id": 1, "message": {
        "message_id": 2, "date": 0, "chat": {"id": 22, "type": "private"},
        "from": {"id": 22, "is_bot": False, "first_name": "Test"},
        "text": "https://www.instagram.com/reel/test/", "link_preview_options": {"is_disabled": False},
    }}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.post("/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32}, json=raw)
    assert response.status_code == 200
    insert = conn.fetchval.call_args
    assert '"link_preview_options":{"is_disabled":false}' in insert.args[5]


@pytest.mark.asyncio
async def test_health_fails_if_a_worker_stops(configured_app):
    configured_app.state.tasks = [MagicMock(done=lambda: True)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        assert (await client.get("/health")).status_code == 503
        assert (await client.get("/live")).status_code == 200


@pytest.mark.asyncio
async def test_health_recovers_from_a_connection_lost_during_query(configured_app):
    from contextlib import asynccontextmanager
    import asyncpg
    from app.db import ObservedPool

    stale = MagicMock(fetchval=AsyncMock(side_effect=asyncpg.ConnectionDoesNotExistError("stale")))
    healthy = MagicMock(fetchval=AsyncMock(return_value=1))
    connections = iter((stale, healthy))

    @asynccontextmanager
    async def acquire(**kwargs):
        yield next(connections)

    configured_app.state.pool = ObservedPool(MagicMock(acquire=acquire), 25)
    configured_app.state.media_activity = MagicMock(active_count=0, capacity=2)
    configured_app.state.inbox.activity = MagicMock(active_count=0, capacity=4)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured_app), base_url="http://local") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["database"] == "ok"
    stale.fetchval.assert_awaited_once_with("SELECT 1")
    healthy.fetchval.assert_awaited_once_with("SELECT 1")


@pytest.mark.parametrize("overrides", [
    {"PUBLIC_BASE_URL": "http://bot.example"}, {"PUBLIC_BASE_URL": "https://user:password@bot.example"},
    {"PUBLIC_BASE_URL": "https://bot.example/prefix"}, {"PUBLIC_BASE_URL": "https://bot.example:8300"},
    {"TELEGRAM_WEBHOOK_SECRET": "contains spaces secret"}, {"TELEGRAM_WEBHOOK_SECRET": "short"},
    {"WEBHOOK_PATH": "no-leading-slash"}, {"WEBHOOK_PATH": "/health"}, {"WEBHOOK_PATH": "/hook?x=y"},
])
def test_invalid_webhook_settings_rejected_without_printing_values(overrides):
    values = {"PUBLIC_BASE_URL": "https://bot.example", "TELEGRAM_WEBHOOK_SECRET": "s" * 32, **overrides}
    errors = Settings(**values).webhook_configuration_errors()
    assert errors and all("password" not in error for error in errors)


def patch_lifespan(monkeypatch, *, startup_error=False):
    events = []
    pool = MagicMock(close=AsyncMock(side_effect=lambda: events.append("pool-close")))
    bot = MagicMock(id=123, session=MagicMock(close=AsyncMock(side_effect=lambda: events.append("bot-close"))),
                    set_webhook=AsyncMock(side_effect=RuntimeError("Telegram unavailable") if startup_error else None),
                    delete_webhook=AsyncMock(), send_message=AsyncMock())
    dispatcher = MagicMock(emit_startup=AsyncMock(), emit_shutdown=AsyncMock(), resolve_used_update_types=lambda: ["message", "callback_query"])

    async def background(*args):
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            events.append("worker-stop")

    monkeypatch.setattr(webhook, "configure_logging", lambda: None)
    monkeypatch.setattr(webhook, "create_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(webhook, "Bot", lambda **kwargs: bot)
    monkeypatch.setattr(webhook, "create_dispatcher", lambda *args, **kwargs: dispatcher)
    monkeypatch.setattr(webhook, "RuntimeMarker", lambda *args: MagicMock(unclean=False))
    monkeypatch.setattr(webhook, "DownloadScheduler", lambda *args: MagicMock(
        run=background, close=AsyncMock(), pending_count=0,
    ))
    monkeypatch.setattr(webhook, "InstagramDownloader", MagicMock(return_value=MagicMock(close=AsyncMock())))
    monkeypatch.setattr(webhook, "DownloadQueue", lambda *args: MagicMock(recover_stuck=AsyncMock(), interrupt_running=AsyncMock()))
    monkeypatch.setattr(webhook, "WebhookInbox", lambda *args: MagicMock(recover=AsyncMock(), interrupt_running=AsyncMock()))
    monkeypatch.setattr(webhook, "setup_menu_button", AsyncMock())
    for name in ("_supervised_worker", "inbox_worker", "stuck_job_recovery_loop", "rate_limit_cleanup_loop", "inbox_recovery_loop"):
        monkeypatch.setattr(webhook, name, background)
    return events, pool, bot


@pytest.mark.asyncio
async def test_shutdown_waits_for_all_workers_and_keeps_webhook(monkeypatch):
    events, pool, bot = patch_lifespan(monkeypatch)
    app = webhook.create_app(settings())
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert app.state.ready
        expected_tasks = settings().webhook_update_workers + 5
        assert len(app.state.tasks) == expected_tasks
    assert events.count("worker-stop") == expected_tasks - 1  # alert sender has its own cleanup
    assert events.index("bot-close") > max(i for i, event in enumerate(events) if event == "worker-stop")
    assert events.index("pool-close") < events.index("bot-close")
    bot.delete_webhook.assert_not_called()
    kwargs = bot.set_webhook.call_args.kwargs
    assert kwargs["max_connections"] == 2 and kwargs["drop_pending_updates"] is False
    assert kwargs["secret_token"] == "s" * 32


@pytest.mark.asyncio
async def test_startup_failure_closes_resources_without_removing_webhook(monkeypatch):
    events, pool, bot = patch_lifespan(monkeypatch, startup_error=True)
    app = webhook.create_app(settings())
    with pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            pytest.fail("Startup should fail")
    pool.close.assert_awaited_once()
    bot.session.close.assert_awaited_once()
    bot.delete_webhook.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("unclean", [False, True])
async def test_startup_releases_all_orphaned_jobs_before_accepting_updates(monkeypatch, unclean):
    patch_lifespan(monkeypatch)
    queue = MagicMock(interrupt_running=AsyncMock(), recover_stuck=AsyncMock())
    inbox = MagicMock(interrupt_running=AsyncMock(), recover=AsyncMock())
    monkeypatch.setattr(webhook, "RuntimeMarker", lambda *args: MagicMock(unclean=unclean))
    monkeypatch.setattr(webhook, "DownloadQueue", lambda *args: queue)
    monkeypatch.setattr(webhook, "WebhookInbox", lambda *args: inbox)
    app = webhook.create_app(settings())
    async with app.router.lifespan_context(app):
        queue.interrupt_running.assert_awaited_once()
        inbox.interrupt_running.assert_awaited_once()
        assert app.state.ready


@pytest.mark.asyncio
async def test_database_startup_failure_alerts_owner_and_closes_bot(monkeypatch):
    events, pool, bot = patch_lifespan(monkeypatch)
    monkeypatch.setattr(webhook, "create_pool", AsyncMock(side_effect=OSError("PRIVATE_DSN")))
    app = webhook.create_app(settings(ADMIN_IDS="123"))
    with pytest.raises(OSError):
        async with app.router.lifespan_context(app):
            pytest.fail("Database startup should fail")
    bot.send_message.assert_awaited_once()
    message = bot.send_message.await_args.args[1]
    assert "server_startup" in message and "OSError" in message and "PRIVATE_DSN" not in message
    assert "ishga tushmadi" in message
    bot.session.close.assert_awaited_once()


def test_alwaysdata_sighup_uses_graceful_sigterm(monkeypatch):
    import signal
    import uvicorn

    callbacks = {}
    raised = []
    monkeypatch.setattr(signal, "SIGHUP", 1, raising=False)
    monkeypatch.setattr(signal, "signal", lambda signum, callback: callbacks.update({signum: callback}))
    monkeypatch.setattr(signal, "raise_signal", raised.append)
    run = MagicMock()
    monkeypatch.setattr(uvicorn, "run", run)
    webhook.main()
    callbacks[1](1, None)
    assert raised == [signal.SIGTERM]
    assert run.call_args.kwargs["workers"] == 1


@pytest.mark.asyncio
async def test_failed_schema_migration_closes_pool(monkeypatch):
    from app import db

    conn = MagicMock(execute=AsyncMock(side_effect=RuntimeError("migration failed")))
    pool = MagicMock(close=AsyncMock())
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(db.asyncpg, "create_pool", AsyncMock(return_value=pool))
    with pytest.raises(RuntimeError, match="migration failed"):
        await db.create_pool(settings())
    pool.close.assert_awaited_once()
