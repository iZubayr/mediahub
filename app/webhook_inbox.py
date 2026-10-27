"""Durable, bounded webhook inbox; only update metadata, never media bytes."""

import asyncio
from contextlib import suppress
import logging
from time import perf_counter

from aiogram import Bot, Dispatcher
from aiogram.types import Update

from .config import Settings
from .errors import QueueFull
from .worker_state import WorkerActivityTracker

logger = logging.getLogger(__name__)

# Reused for the unlocked availability probe and the locked claim. The probe
# is only a hint: eligibility is checked again after taking the admission lock.
_NEXT_UPDATE = """
    SELECT current.*,
           EXTRACT(EPOCH FROM (clock_timestamp() - current.received_at)) * 1000 AS queue_wait_ms
    FROM mediahub_webhook_updates AS current
    WHERE current.bot_id=$1 AND current.status IN ('queued','interrupted')
      AND NOT EXISTS (
        SELECT 1 FROM mediahub_webhook_updates AS other
        WHERE other.bot_id=current.bot_id AND other.ordering_key=current.ordering_key
          AND (other.status='processing' OR
               (other.status IN ('queued','interrupted') AND other.update_id < current.update_id))
      )
    ORDER BY current.update_id LIMIT 1
"""


def update_route(update: Update) -> tuple[str, int | None]:
    try:
        event = update.event
    except LookupError:
        return f"update:{update.update_id}", None
    chat = getattr(event, "chat", None) or getattr(getattr(event, "message", None), "chat", None)
    if chat is not None:
        return f"chat:{chat.id}", chat.id
    user = getattr(event, "from_user", None)
    return (f"user:{user.id}" if user else f"update:{update.update_id}"), None


class WebhookInbox:
    def __init__(self, pool, settings: Settings, bot_id: int):
        self.pool, self.settings, self.bot_id = pool, settings, bot_id
        self.activity = WorkerActivityTracker(settings.webhook_update_workers, "webhook_update")

    async def enqueue(self, update: Update) -> bool:
        ordering_key, chat_id = update_route(update)
        # Incoming link_preview_options (also inside replies/callbacks) gain
        # aiogram Default sentinels for omitted fields. They are not JSON
        # values. Persist only fields received from Telegram, retaining wire
        # aliases and explicitly supplied false/null values. Serialize before
        # acquiring a database connection or the admission lock.
        payload = update.model_dump_json(exclude_unset=True, by_alias=True)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Serialize the small admission/claim transactions per bot.
                # Unlike row-only locks, this also protects an empty queue.
                await conn.execute("SELECT pg_advisory_xact_lock($1)", self.bot_id)
                # Check deduplication/capacity and insert in one round trip.
                # Keep the lock in a PREVIOUS statement: taking it inside a
                # CTE could leave this statement using a pre-lock snapshot.
                admitted = await conn.fetchval("""
                    WITH existing AS (
                        SELECT status FROM mediahub_webhook_updates WHERE bot_id=$1 AND update_id=$2
                    ), inserted AS (
                        INSERT INTO mediahub_webhook_updates (bot_id,update_id,ordering_key,chat_id,payload)
                        SELECT $1,$2,$3,$4,$5::jsonb
                        WHERE NOT EXISTS (SELECT 1 FROM existing)
                          AND (SELECT count(*) FROM mediahub_webhook_updates
                               WHERE bot_id=$1 AND status IN ('queued','processing','interrupted')) < $6
                        RETURNING 1
                    )
                    SELECT CASE WHEN EXISTS (SELECT 1 FROM existing WHERE status IN ('queued','interrupted')) THEN 2
                                WHEN EXISTS (SELECT 1 FROM existing) THEN 0
                                WHEN EXISTS (SELECT 1 FROM inserted) THEN 1 ELSE -1 END
                """, self.bot_id, update.update_id, ordering_key, chat_id, payload,
                    self.settings.webhook_max_pending_updates,
                )
                if admitted == -1:
                    raise QueueFull("Webhook inbox is full")
        # A previous delivery may have committed and then lost its response
        # before notifying workers. Wake for pending duplicates too, but avoid
        # extra worker database probes for already handled/processing updates.
        if admitted in (1, 2):
            self.activity.notify_queued()
        return admitted == 1

    async def claim(self):
        async with self.pool.acquire() as conn:
            # Empty/blocked queues used to take the same global lock as an
            # incoming /start, holding it across several network round trips.
            # Idle workers now do one unlocked read; no admission lock or
            # explicit BEGIN/COMMIT until there is work they can process.
            if not await conn.fetchval("SELECT EXISTS (" + _NEXT_UPDATE + ")", self.bot_id):
                return None
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1)", self.bot_id)
                return await conn.fetchrow("WITH candidate AS (" + _NEXT_UPDATE + " FOR UPDATE OF current)" + """
                    UPDATE mediahub_webhook_updates AS claimed
                    SET status='processing',claimed_at=now()
                    FROM candidate
                    WHERE claimed.bot_id=candidate.bot_id AND claimed.update_id=candidate.update_id
                    RETURNING candidate.*
                """, self.bot_id)

    async def touch(self, update_id: int):
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE mediahub_webhook_updates SET claimed_at=now() WHERE bot_id=$1 AND update_id=$2 AND status='processing'", self.bot_id, update_id)

    async def finish(self, update_id: int, status: str):
        async with self.pool.acquire() as conn:
            # Do not retain users' full messages after handling them. Keep
            # just the deduplication record for two days.
            await conn.execute("UPDATE mediahub_webhook_updates SET status=$3,payload=NULL,finished_at=now() WHERE bot_id=$1 AND update_id=$2", self.bot_id, update_id, status)
        self.activity.notify_queued()

    async def interrupt(self, update_id: int):
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE mediahub_webhook_updates SET status='interrupted',payload=NULL,claimed_at=NULL WHERE bot_id=$1 AND update_id=$2", self.bot_id, update_id)

    async def interrupt_running(self) -> int:
        """Release the departed process's leases under the startup guard."""
        async with self.pool.acquire() as conn:
            recovered = await conn.fetchval("""
                WITH interrupted AS (
                    UPDATE mediahub_webhook_updates
                    SET status='interrupted',payload=NULL,claimed_at=NULL
                    WHERE bot_id=$1 AND status='processing'
                    RETURNING 1
                ) SELECT count(*) FROM interrupted
            """, self.bot_id)
        if recovered:
            self.activity.notify_queued()
        return int(recovered or 0)

    async def recover(self):
        async with self.pool.acquire() as conn:
            recovered = await conn.fetchval("""
                WITH recovered AS (
                    UPDATE mediahub_webhook_updates SET status='interrupted',payload=NULL,claimed_at=NULL
                    WHERE bot_id=$1 AND status='processing' AND claimed_at < now() - $2 * interval '1 second'
                    RETURNING 1
                ) SELECT count(*) FROM recovered
            """, self.bot_id, self.settings.stuck_job_timeout_seconds)
            # The UPDATE's implicit transaction has committed. Wake idle
            # workers even if the independent retention cleanup fails next.
            if recovered:
                self.activity.notify_queued()
            await conn.execute("DELETE FROM mediahub_webhook_updates WHERE bot_id=$1 AND finished_at < now() - interval '2 days'", self.bot_id)


async def _heartbeat(inbox: WebhookInbox, update_id: int):
    while True:
        await asyncio.sleep(20)
        try:
            await inbox.touch(update_id)
        except Exception:
            logger.warning("webhook_heartbeat_failed update_id=%s", update_id)


async def process_update(inbox: WebhookInbox, dispatcher: Dispatcher, bot: Bot, row):
    update_id = row["update_id"]
    started = perf_counter()
    logger.info("webhook_update_started update_id=%s queue_wait_ms=%s", update_id, row.get("queue_wait_ms"))
    heartbeat = asyncio.create_task(_heartbeat(inbox, update_id))
    try:
        if row["status"] == "interrupted":
            if row["chat_id"] is not None:
                await bot.send_message(row["chat_id"], "⚠️ Server uzilishi sababli oldingi so‘rov to‘liq bajarilmagan bo‘lishi mumkin. Javob kelmagan bo‘lsa, qayta yuboring.")
            await inbox.finish(update_id, "failed")
            return
        update = Update.model_validate_json(row["payload"], context={"bot": bot})
        await dispatcher.feed_update(bot, update)
        await inbox.finish(update_id, "completed")
    except asyncio.CancelledError:
        await inbox.interrupt(update_id)
        raise
    except Exception as error:
        # Handlers may already have sent media/admin messages. Do not
        # blindly replay their side effects after an uncertain failure.
        logger.error("webhook_update_failed update_id=%s error=%s", update_id, type(error).__name__)
        if row["chat_id"] is not None:
            with suppress(Exception):
                await bot.send_message(row["chat_id"], "❌ So‘rovni bajarishda xato yuz berdi. Javob kelmagan bo‘lsa, qayta yuboring.")
        await inbox.finish(update_id, "failed")
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        logger.info("webhook_update_finished update_id=%s elapsed_ms=%.0f", update_id, (perf_counter() - started) * 1000)


async def inbox_worker(inbox: WebhookInbox, dispatcher: Dispatcher, bot: Bot):
    while True:
        try:
            generation = inbox.activity.work_generation
            row = await inbox.claim()
            if row is None:
                await inbox.activity.wait_for_work(None, after_generation=generation)
            else:
                await inbox.activity.enter()
                try:
                    await process_update(inbox, dispatcher, bot, row)
                finally:
                    await inbox.activity.exit()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error("webhook_worker_retry error=%s", type(error).__name__)
            await asyncio.sleep(2)


async def inbox_recovery_loop(inbox: WebhookInbox):
    while True:
        await asyncio.sleep(30)
        try:
            await inbox.recover()
        except Exception as error:
            logger.error("webhook_recovery_failed error=%s", type(error).__name__)
