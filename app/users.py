import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg


async def upsert_user(
    pool: asyncpg.Pool, user_id: int, username: str | None, first_name: str | None = None
) -> None:
    """Persist a new/profile-changed user and periodically refresh activity.

    ``UserTracker`` removes the round trip in the common single-process case.
    The predicate below is a database-side backstop for restarts or multiple
    dispatchers: identical interactions within a minute do not create another
    physical UPDATE/WAL write.
    """
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO mediahub_users (user_id, username, first_name, first_seen_at, last_seen_at)
            VALUES ($1, $2, $3, now(), now())
            ON CONFLICT (user_id)
            DO UPDATE SET
                username = EXCLUDED.username,
                first_name = EXCLUDED.first_name,
                last_seen_at = now(),
                is_blocked = false
            WHERE mediahub_users.username IS DISTINCT FROM EXCLUDED.username
               OR mediahub_users.first_name IS DISTINCT FROM EXCLUDED.first_name
               OR mediahub_users.is_blocked
               OR mediahub_users.last_seen_at <= now() - interval '1 minute'
            """,
            user_id,
            username,
            first_name,
        )


@dataclass(slots=True)
class _TrackedUser:
    username: str | None
    first_name: str | None
    expires_at: float


class UserTracker:
    """Debounce unchanged activity writes within one dispatcher.

    New users and profile changes are persisted before the handler runs.
    An unchanged profile is written again on the first interaction after
    the TTL; cache hits never extend that window. Failed writes are never cached.
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        ttl_seconds: float = 60,
        max_entries: int = 2048,
        persist: Callable[[asyncpg.Pool, int, str | None, str | None], Awaitable[None]]
        | None = None,
    ) -> None:
        if ttl_seconds <= 0 or max_entries < 1:
            raise ValueError("User tracking cache requires a positive TTL and capacity")
        self._pool = pool
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._persist = persist if persist is not None else upsert_user
        self._entries: OrderedDict[int, _TrackedUser] = OrderedDict()
        # Fixed stripes bound memory while serializing writes for the same
        # user. Unlike a single lock, other users normally proceed in parallel.
        self._locks = tuple(asyncio.Lock() for _ in range(64))

    async def track(
        self, user_id: int, username: str | None, first_name: str | None = None
    ) -> None:
        async with self._locks[user_id % len(self._locks)]:
            previous = self._entries.get(user_id)
            if (
                previous is not None
                and time.monotonic() < previous.expires_at
                and previous.username == username
                and previous.first_name == first_name
            ):
                self._entries.move_to_end(user_id)
                return
            await self._persist(self._pool, user_id, username, first_name)
            self._entries[user_id] = _TrackedUser(
                username, first_name, time.monotonic() + self._ttl_seconds
            )
            self._entries.move_to_end(user_id)
            if len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)


async def mark_blocked(pool: asyncpg.Pool, user_id: int, blocked: bool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE mediahub_users SET is_blocked = $2 WHERE user_id = $1",
            user_id,
            blocked,
        )


async def count_users(pool: asyncpg.Pool) -> dict[str, int]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                count(*) AS total,
                count(*) FILTER (WHERE NOT is_blocked) AS active,
                count(*) FILTER (WHERE last_seen_at > now() - interval '1 day') AS today
            FROM mediahub_users
            """
        )
    return {"total": row["total"], "active": row["active"], "today": row["today"]}


async def iter_broadcast_targets(pool: asyncpg.Pool, batch_size: int = 200):
    """Yields user_ids in batches, oldest-registered first, skipping accounts
    already known to have blocked the bot. A generator (rather than loading
    everyone into one list) keeps memory bounded for large user counts."""
    last_id = 0
    while True:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id FROM mediahub_users
                WHERE NOT is_blocked AND user_id > $1
                ORDER BY user_id
                LIMIT $2
                """,
                last_id,
                batch_size,
            )
        if not rows:
            return
        yield [row["user_id"] for row in rows]
        last_id = rows[-1]["user_id"]


async def create_broadcast(pool: asyncpg.Pool, admin_id: int, text: str, total: int) -> UUID:
    broadcast_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO mediahub_broadcasts (broadcast_id, admin_id, text, total)
            VALUES ($1, $2, $3, $4)
            """,
            broadcast_id,
            admin_id,
            text,
            total,
        )
    return broadcast_id


async def finish_broadcast(pool: asyncpg.Pool, broadcast_id: UUID, sent: int, failed: int) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE mediahub_broadcasts
            SET sent = $2, failed = $3, finished_at = now()
            WHERE broadcast_id = $1
            """,
            broadcast_id,
            sent,
            failed,
        )
