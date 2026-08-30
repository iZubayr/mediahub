import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from .bot import create_dispatcher, setup_menu_button
from .config import Settings
from .db import create_pool
from .downloader import InstagramDownloader
from .limits import RateLimiter
from .logging_config import configure_logging, log_runtime_settings
from .queue import DownloadQueue
from .worker import _supervised_worker, stuck_job_recovery_loop
from .worker_state import WorkerActivityTracker


logger = logging.getLogger(__name__)


async def rate_limit_cleanup_loop(limiter: RateLimiter) -> None:
    """Periodically deletes old rate-minute buckets, replacing the inline
    per-request cleanup that used to run on every single allow_request()
    call (an extra DB round-trip on every incoming message for a cleanup
    that only needs to happen occasionally)."""
    while True:
        await asyncio.sleep(120)
        try:
            await limiter.cleanup_old_buckets()
        except Exception:
            logger.exception("rate_limit_cleanup_failed")


async def main() -> None:
    """Runs everything — bot polling, N worker tasks, and stuck-job
    recovery — in one process. This avoids needing a separate AlwaysData
    Site for the webhook: only one Service needs to be configured and kept
    alive, which is simpler to operate than a Site (which serves the
    webhook over HTTP and has its own uptime/idle behavior) plus a
    Service (the worker) as two independently-managed processes.

    Trade-off versus webhook mode: polling means Telegram updates arrive
    with a small delay (long-poll interval) instead of instantly pushed,
    and this one process handles both receiving messages and running
    downloads, so a very large burst of incoming messages could compete
    for CPU/event-loop time with active downloads. For a single bot with
    moderate traffic this is a reasonable trade for operational simplicity.

    Every request is persisted in Postgres before processing. A local event
    wakes the bounded worker pool immediately, without losing requests or
    status-message IDs when the server kills this process.
    """
    configure_logging()
    settings = Settings()
    log_runtime_settings(settings)
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")

    pool = await create_pool(settings)
    queue = DownloadQueue(pool, settings)
    await queue.recover_stuck()
    limiter = RateLimiter(pool, settings)
    downloader = InstagramDownloader(settings)
    activity_tracker = WorkerActivityTracker()

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = create_dispatcher(settings, pool, activity_tracker, downloader)
    await setup_menu_button(bot, settings)

    worker_tasks = [
        asyncio.create_task(
            _supervised_worker(
                bot, pool, queue, limiter, downloader, settings, index, activity_tracker
            )
        )
        for index in range(settings.worker_concurrency)
    ]
    recovery_task = asyncio.create_task(stuck_job_recovery_loop(queue, settings))
    cleanup_task = asyncio.create_task(rate_limit_cleanup_loop(limiter))
    polling_task = asyncio.create_task(dispatcher.start_polling(bot))

    all_tasks = worker_tasks + [recovery_task, cleanup_task, polling_task]
    try:
        # Workers supervise their own failures. If polling stops, finish
        # shutdown too, instead of leaving a service that accepts no updates.
        await polling_task
    finally:
        for task in all_tasks:
            task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
        await bot.session.close()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
