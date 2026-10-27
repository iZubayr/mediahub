"""One process: webhook ingress (via HTTPS proxy), inbox and media workers."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import hashlib
import hmac
import logging
from pathlib import Path
import signal
from time import perf_counter

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Update
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from .bot import create_dispatcher, setup_menu_button
from .config import Settings
from .db import create_pool, fetchval_with_retry
from .downloader import InstagramDownloader
from .errors import QueueFull
from .limits import RateLimiter
from .inline import add_inline_routes
from .logging_config import configure_logging, log_runtime_settings, current_rss_mb
from .queue import DownloadQueue
from .webhook_inbox import WebhookInbox, inbox_recovery_loop, inbox_worker
from .worker import _supervised_worker, rate_limit_cleanup_loop, stuck_job_recovery_loop
from .worker_state import WorkerActivityTracker
from .alerts import Fault, OwnerAlerts
from .media_transport import MediaTransport
from .audio_resources import audio_memory_snapshot
from .runtime_marker import RuntimeMarker
from .scheduler import DownloadScheduler

logger = logging.getLogger(__name__)


def build_revision() -> str:
    try:
        return Path(__file__).with_name("build_revision.txt").read_text().strip()[:40]
    except OSError:
        return "dev"


def create_app(config: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging()
        settings = config if config is not None else Settings()
        errors = settings.webhook_configuration_errors()
        if not settings.telegram_bot_token:
            errors.append("TELEGRAM_BOT_TOKEN is not configured")
        if errors:
            raise RuntimeError(" ".join(errors))
        log_runtime_settings(settings)
        app.state.settings = settings
        app.state.revision = build_revision()
        app.state.ready = False
        async with AsyncExitStack() as stack:
            bot = Bot(token=settings.telegram_bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
            stack.push_async_callback(bot.session.close)
            alerts = OwnerAlerts(bot, settings.error_notification_recipient)
            alerts.install()
            alert_task = asyncio.create_task(alerts.run(), name="owner-alerts")

            async def stop_alerts():
                alerts.uninstall()
                alert_task.cancel()
                await asyncio.gather(alert_task, return_exceptions=True)

            stack.push_async_callback(stop_alerts)

            async def report_startup_failure(error_type, error, traceback):
                if error_type is not None and issubclass(error_type, Exception):
                    with suppress(Exception):
                        await alerts.send(Fault("server_startup", error_type.__name__))

            stack.push_async_exit(report_startup_failure)
            marker = RuntimeMarker(bot.id)
            stack.callback(marker.close)
            if marker.unclean:
                alerts.enqueue(Fault("server_restart", "UncleanShutdown"))
            pool = await create_pool(settings)
            stack.push_async_callback(pool.close)
            transport = MediaTransport(settings)
            stack.push_async_callback(transport.close)
            activity = WorkerActivityTracker(settings.worker_concurrency, "media")
            downloader = InstagramDownloader(settings, transport=transport)
            stack.push_async_callback(downloader.close)
            queue = DownloadQueue(pool, settings)
            limiter = RateLimiter(pool, settings)
            scheduler = DownloadScheduler(bot, pool, queue, limiter, downloader, settings, activity)
            dispatcher = create_dispatcher(settings, pool, activity, downloader, scheduler=scheduler)
            stack.push_async_callback(dispatcher.emit_shutdown, bot=bot)
            stack.push_async_callback(scheduler.close)
            await dispatcher.emit_startup(bot=bot)
            inbox = WebhookInbox(pool, settings, bot.id)
            # The exclusive process guard makes every pre-existing lease
            # orphaned, even after failed startup cleanup marked a clean exit.
            # Do not block a chat behind a fresh lease until its timeout.
            await queue.interrupt_running()
            await inbox.interrupt_running()
            await queue.recover_stuck()
            await inbox.recover()
            await setup_menu_button(bot, settings)
            await bot.set_webhook(
                url=settings.webhook_url,
                secret_token=settings.telegram_webhook_secret,
                allowed_updates=dispatcher.resolve_used_update_types(),
                max_connections=settings.webhook_max_connections,
                drop_pending_updates=False,
                request_timeout=20,
            )
            app.state.pool, app.state.bot, app.state.inbox = pool, bot, inbox
            app.state.inline_service = dispatcher["inline_service"]
            app.state.dispatcher = dispatcher
            app.state.media_activity = activity
            app.state.scheduler, app.state.alerts = scheduler, alerts
            tasks = [asyncio.create_task(scheduler.run(), name="media-scheduler"), alert_task]
            tasks += [asyncio.create_task(inbox_worker(inbox, dispatcher, bot)) for _ in range(settings.webhook_update_workers)]
            tasks += [asyncio.create_task(stuck_job_recovery_loop(queue, settings, scheduler.request_recovery)),
                      asyncio.create_task(rate_limit_cleanup_loop(limiter)),
                      asyncio.create_task(inbox_recovery_loop(inbox))]
            app.state.tasks = tasks
            app.state.ready = True
            app.state.inline_service.prepare()
            logger.info("webhook_ready url=%s update_workers=%s max_connections=%s revision=%s", settings.webhook_url,
                        settings.webhook_update_workers, settings.webhook_max_connections, app.state.revision)
            try:
                yield
            finally:
                app.state.ready = False
                await scheduler.close()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                # Keep the webhook registered during restarts. Telegram
                # retries while offline; deleteWebhook would disable delivery.

    app = FastAPI(title="MediaHub Webhook", version="0.4.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    add_inline_routes(app)

    @app.get("/live")
    async def live():
        return {"status": "ok"}

    @app.get("/health")
    async def health():
        if not getattr(app.state, "ready", False) or any(task.done() for task in app.state.tasks):
            raise HTTPException(status_code=503, detail="Workers not ready")
        try:
            database_started = perf_counter()
            async with asyncio.timeout(5):
                await fetchval_with_retry(app.state.pool, "SELECT 1")
            database_ms = round((perf_counter() - database_started) * 1000)
        except Exception:
            raise HTTPException(status_code=503, detail="Database unavailable") from None
        media_activity = app.state.media_activity
        inbox_activity = app.state.inbox.activity
        return {
            "status": "ok",
            "database": "ok",
            "mode": "webhook",
            "delivery": "stream",
            "workers": "embedded",
            "media_worker_slots": {
                "active": media_activity.active_count,
                "capacity": media_activity.capacity,
            },
            "media_pending_local": getattr(getattr(app.state, "scheduler", None), "pending_count", 0),
            "python_rss_mb": current_rss_mb(),
            "audio_memory": audio_memory_snapshot(),
            "full_music_verification": "fingerprint" if app.state.settings.music_full_verify_identity else "metadata",
            "instagram_audio_recovery_provider": app.state.settings.instagram_audio_recovery_provider,
            "owner_alerts_enabled": app.state.settings.error_notification_recipient is not None,
            "public_story_provider": app.state.settings.anonymous_story_provider,
            "update_worker_slots": {
                "active": inbox_activity.active_count,
                "capacity": inbox_activity.capacity,
            },
            "database_pool": {
                "size": app.state.pool.metric("get_size"),
                "idle": app.state.pool.metric("get_idle_size"),
                "max_size": app.state.pool.metric("get_max_size"),
            },
            "revision": app.state.revision,
            "database_ms": database_ms,
        }

    @app.post("/{path:path}")
    async def telegram_webhook(request: Request, path: str):
        if not getattr(app.state, "ready", False):
            raise HTTPException(status_code=503, detail="Not ready")
        settings = app.state.settings
        if "/" + path != settings.webhook_path:
            raise HTTPException(status_code=404, detail="Not found")
        received = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(hashlib.sha256(received.encode()).digest(),
                                   hashlib.sha256(settings.telegram_webhook_secret.encode()).digest()):
            raise HTTPException(status_code=403, detail="Invalid webhook secret")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > settings.webhook_max_body_bytes:
                raise HTTPException(status_code=413, detail="Update too large")
            body.extend(chunk)
        try:
            update = Update.model_validate_json(body, context={"bot": app.state.bot})
        except (ValidationError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid Telegram update") from None
        if update.inline_query is not None:
            if not app.state.inline_service.submit(app.state.dispatcher, app.state.bot, update):
                raise HTTPException(503, 'Inline queries busy', headers={'Retry-After': '1'})
            return {"ok": True}
        try:
            persisted_started = perf_counter()
            async with asyncio.timeout(8):
                admitted = await app.state.inbox.enqueue(update)
        except QueueFull:
            raise HTTPException(status_code=503, detail="Inbox full", headers={"Retry-After": "5"}) from None
        except Exception as error:
            logger.error("webhook_persist_failed update_id=%s error=%s", update.update_id, type(error).__name__)
            raise HTTPException(status_code=503, detail="Inbox unavailable", headers={"Retry-After": "5"}) from None
        logger.info("webhook_persisted update_id=%s new=%s elapsed_ms=%.0f",
                    update.update_id, admitted, (perf_counter() - persisted_started) * 1000)
        return {"ok": True}

    return app


app = create_app()


def main():
    import uvicorn

    settings = Settings()
    if hasattr(signal, "SIGHUP"):
        # AlwaysData Service restart sends SIGHUP; uvicorn handles SIGTERM
        # gracefully but not SIGHUP. Let workers persist interruptions first.
        signal.signal(signal.SIGHUP, lambda _signum, _frame: signal.raise_signal(signal.SIGTERM))
    uvicorn.run("app.webhook:app", host=settings.webhook_host, port=settings.webhook_port, workers=1,
                access_log=False, limit_concurrency=24, timeout_graceful_shutdown=30)


if __name__ == "__main__":
    main()
