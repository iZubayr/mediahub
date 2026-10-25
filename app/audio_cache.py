"""Small, versioned audio results; media bytes never enter PostgreSQL.

Cache failures are bounded and fail open. A write is attempted once, only
after a provider result or Telegram upload has been confirmed.
"""

import asyncio
from collections import OrderedDict
import hashlib
import json
import logging
import math
from time import monotonic


logger = logging.getLogger(__name__)
CACHE_TIMEOUT_SECONDS = 0.5
MAX_PAYLOAD_BYTES = 8192


class AudioResultCache:
    def __init__(self, pool, namespace):
        self.pool = pool
        self.namespace = namespace
        self._unavailable_until = 0
        self._misses = OrderedDict()

    def _key(self, scope):
        value = json.dumps([self.namespace, scope], ensure_ascii=True, allow_nan=False,
                           separators=(",", ":"))
        return hashlib.sha256(value.encode()).hexdigest()

    async def load(self, scope, max_age):
        if self.pool is None or max_age <= 0 or monotonic() < self._unavailable_until:
            return None
        started = monotonic()
        try:
            key = self._key(scope)
            if self._misses.get(key, 0) > started:
                return None
            async with asyncio.timeout(CACHE_TIMEOUT_SECONDS):
                async with self.pool.acquire() as conn:
                    row = await conn.fetchrow(
                        """SELECT payload,
                                  EXTRACT(EPOCH FROM expires_at - now()) AS remaining,
                                  EXTRACT(EPOCH FROM now() - updated_at) AS age
                           FROM mediahub_audio_result_cache
                           WHERE cache_key = $1 AND expires_at > now()
                             AND updated_at >= now() - $2 * interval '1 second'""",
                        key, max_age,
                    )
            if row is None:
                self._misses[key] = monotonic() + 2
                self._misses.move_to_end(key)
                while len(self._misses) > 512:
                    self._misses.popitem(last=False)
                return None
            raw = row["payload"]
            if not isinstance(raw, str) or len(raw.encode()) > MAX_PAYLOAD_BYTES:
                return None
            payload = json.loads(raw)
            remaining = min(float(row["remaining"]), max_age - float(row["age"]), max_age)
            if not isinstance(payload, dict) or not math.isfinite(remaining) or remaining <= 0:
                return None
            # Subtract query time so RAM never extends the database expiry.
            remaining -= monotonic() - started
            return (payload, remaining) if remaining > 0 else None
        except Exception as error:
            self._unavailable_until = monotonic() + 5
            logger.warning("audio_cache_failed kind=%s operation=load error=%s",
                           self.namespace, type(error).__name__)
            return None

    async def store(self, scope, payload, ttl):
        if self.pool is None or ttl <= 0 or monotonic() < self._unavailable_until:
            return
        try:
            raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if not isinstance(payload, dict) or len(raw.encode()) > MAX_PAYLOAD_BYTES:
                return
            key = self._key(scope)
            async with asyncio.timeout(CACHE_TIMEOUT_SECONDS):
                async with self.pool.acquire() as conn:
                    await conn.execute(
                        """WITH expired AS (
                               SELECT cache_key FROM mediahub_audio_result_cache
                               WHERE expires_at <= now() AND cache_key <> $1
                               ORDER BY expires_at LIMIT 64
                           ), pruned AS (
                               DELETE FROM mediahub_audio_result_cache
                               WHERE cache_key IN (SELECT cache_key FROM expired)
                           )
                           INSERT INTO mediahub_audio_result_cache
                               (cache_key, payload, updated_at, expires_at)
                           VALUES ($1, $2::jsonb, now(), now() + $3 * interval '1 second')
                           ON CONFLICT (cache_key) DO UPDATE
                           SET payload = EXCLUDED.payload, updated_at = now(),
                               expires_at = EXCLUDED.expires_at""",
                        key, raw, ttl,
                    )
            self._misses.pop(key, None)
        except Exception as error:
            self._unavailable_until = monotonic() + 5
            logger.warning("audio_cache_failed kind=%s operation=store error=%s",
                           self.namespace, type(error).__name__)

    async def invalidate(self, scope, *, file_id=None):
        if self.pool is None:
            return
        try:
            async with asyncio.timeout(CACHE_TIMEOUT_SECONDS):
                async with self.pool.acquire() as conn:
                    if file_id is None:
                        await conn.execute("DELETE FROM mediahub_audio_result_cache WHERE cache_key = $1",
                                           self._key(scope))
                    else:
                        await conn.execute("DELETE FROM mediahub_audio_result_cache WHERE cache_key = $1 AND payload->>'file_id' = $2",
                                           self._key(scope), file_id)
        except Exception as error:
            logger.warning("audio_cache_failed kind=%s operation=invalidate error=%s",
                           self.namespace, type(error).__name__)
