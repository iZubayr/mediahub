import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg

from .config import Settings


logger = logging.getLogger(__name__)

# The two-integer advisory-lock namespace is separate from the bigint keys
# used by the webhook inbox. All writers admitting media jobs share this gate.
DOWNLOAD_ADMISSION_LOCK_NAMESPACE = 1296581713
DOWNLOAD_ADMISSION_LOCK_KEY = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS mediahub_webhook_updates (
    bot_id BIGINT NOT NULL,
    update_id BIGINT NOT NULL,
    ordering_key TEXT NOT NULL,
    chat_id BIGINT,
    payload JSONB,
    status TEXT NOT NULL DEFAULT 'queued',
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    claimed_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    PRIMARY KEY (bot_id, update_id)
);
CREATE INDEX IF NOT EXISTS idx_mediahub_webhook_pending
    ON mediahub_webhook_updates (bot_id, status, update_id);
CREATE INDEX IF NOT EXISTS idx_mediahub_webhook_ordering
    ON mediahub_webhook_updates (bot_id, ordering_key, status);

CREATE TABLE IF NOT EXISTS mediahub_jobs (
    job_id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL,
    chat_id BIGINT NOT NULL,
    status_message_id BIGINT NOT NULL,
    source_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    claimed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_mediahub_jobs_status_created
    ON mediahub_jobs (status, created_at);

CREATE TABLE IF NOT EXISTS mediahub_active_jobs (
    user_id BIGINT NOT NULL,
    job_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, job_id)
);

CREATE TABLE IF NOT EXISTS mediahub_rate_minute (
    user_id BIGINT NOT NULL,
    bucket BIGINT NOT NULL,
    count INT NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, bucket)
);

CREATE TABLE IF NOT EXISTS mediahub_rate_daily (
    user_id BIGINT NOT NULL,
    day DATE NOT NULL,
    count INT NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);

CREATE TABLE IF NOT EXISTS mediahub_users (
    user_id BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_blocked BOOLEAN NOT NULL DEFAULT false
);

-- Added after first release: older deployments already have this table
-- without first_name, so add it if missing rather than assuming a fresh
-- CREATE TABLE always ran.
ALTER TABLE mediahub_users ADD COLUMN IF NOT EXISTS first_name TEXT;

CREATE TABLE IF NOT EXISTS mediahub_download_history (
    history_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    source_url TEXT NOT NULL,
    media_type TEXT,
    item_count INT NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'completed',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_mediahub_download_history_user_created
    ON mediahub_download_history (user_id, created_at DESC);

-- Only users an admin explicitly adds here have their downloads recorded
-- in mediahub_download_history. Keeps that table small and intentional
-- (a handful of watched users) instead of logging every download from
-- every user, which would grow unbounded on a free-tier database.
CREATE TABLE IF NOT EXISTS mediahub_watched_users (
    user_id BIGINT PRIMARY KEY,
    added_by BIGINT NOT NULL,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mediahub_broadcasts (
    broadcast_id UUID PRIMARY KEY,
    admin_id BIGINT NOT NULL,
    text TEXT NOT NULL,
    total INT NOT NULL DEFAULT 0,
    sent INT NOT NULL DEFAULT 0,
    failed INT NOT NULL DEFAULT 0,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS mediahub_force_sub_channels (
    channel_id BIGSERIAL PRIMARY KEY,
    chat_ref TEXT NOT NULL UNIQUE,
    title TEXT,
    invite_link TEXT,
    added_by BIGINT NOT NULL,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mediahub_texts (
    text_key TEXT PRIMARY KEY,
    text_value TEXT NOT NULL,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mediahub_runtime_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value INT NOT NULL,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

SCHEMA += f"""
CREATE OR REPLACE FUNCTION mediahub_enqueue_download(
    p_job_id UUID,
    p_user_id BIGINT,
    p_chat_id BIGINT,
    p_status_message_id BIGINT,
    p_source_url TEXT,
    p_max_active_jobs INTEGER,
    p_max_queue_size INTEGER
)
RETURNS TABLE (outcome TEXT, queue_size BIGINT)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
PARALLEL UNSAFE
SET search_path FROM CURRENT
AS $admission$
DECLARE
    active_count BIGINT;
    queued_count BIGINT;
BEGIN
    -- A fresh snapshot after waiting for the admission gate is essential.
    -- VOLATILE obtains one for each internal statement at READ COMMITTED.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Download admission requires READ COMMITTED'
            USING ERRCODE = '25000';
    END IF;
    IF p_max_active_jobs IS NULL OR p_max_queue_size IS NULL THEN
        RAISE EXCEPTION 'Download admission limits must be configured'
            USING ERRCODE = '22023';
    END IF;
    PERFORM pg_advisory_xact_lock({DOWNLOAD_ADMISSION_LOCK_NAMESPACE}, {DOWNLOAD_ADMISSION_LOCK_KEY});

    -- Keep these reads in statements AFTER the lock, not inside its CTE.
    -- A single gate also protects the initially empty tables across processes.
    SELECT count(*) INTO active_count
        FROM mediahub_active_jobs WHERE user_id = p_user_id;
    IF active_count >= p_max_active_jobs THEN
        RETURN QUERY SELECT 'active_limit'::TEXT, NULL::BIGINT;
        RETURN;
    END IF;
    SELECT count(*) INTO queued_count FROM mediahub_jobs WHERE status = 'queued';
    IF queued_count >= p_max_queue_size THEN
        RETURN QUERY SELECT 'queue_full'::TEXT, queued_count;
        RETURN;
    END IF;

    -- A failure of either insert rolls back both. Do not swallow conflicts:
    -- silently ignoring one could leave a queued job without its active slot.
    INSERT INTO mediahub_active_jobs (user_id, job_id) VALUES (p_user_id, p_job_id);
    INSERT INTO mediahub_jobs
        (job_id, user_id, chat_id, status_message_id, source_url, status)
        VALUES (p_job_id, p_user_id, p_chat_id, p_status_message_id, p_source_url, 'queued');
    RETURN QUERY SELECT 'accepted'::TEXT, queued_count + 1;
END;
$admission$;

-- This internal RPC accepts trusted user IDs and limits. Hosting providers
-- can grant EXECUTE to PUBLIC or API roles through default privileges, even
-- for SECURITY INVOKER functions. Strip those grants on this exact function
-- without changing any other function, table, role, or default privileges.
DO $admission_acl$
DECLARE
    admission_oid OID;
    admission_identity TEXT;
    acl_role RECORD;
BEGIN
    SELECT p.oid,
           pg_catalog.format('%I.%I(%s)', n.nspname, p.proname,
                             pg_catalog.pg_get_function_identity_arguments(p.oid))
    INTO STRICT admission_oid, admission_identity
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE p.oid = pg_catalog.to_regprocedure(pg_catalog.format(
        '%I.mediahub_enqueue_download(pg_catalog.uuid,pg_catalog.int8,pg_catalog.int8,pg_catalog.int8,pg_catalog.text,pg_catalog.int4,pg_catalog.int4)',
        pg_catalog.current_schema()
    ));

    FOR acl_role IN
        SELECT DISTINCT acl.grantee
        FROM pg_catalog.pg_proc AS p
        CROSS JOIN LATERAL pg_catalog.aclexplode(
            COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
        ) AS acl
        WHERE p.oid = admission_oid AND acl.grantee <> p.proowner
    LOOP
        -- CASCADE removes only dependent grants on this same function.
        -- Quote actual role names; OID zero is the PUBLIC pseudo-role.
        EXECUTE pg_catalog.format(
            'REVOKE ALL PRIVILEGES ON FUNCTION %s FROM %s CASCADE',
            admission_identity,
            CASE WHEN acl_role.grantee = 0 THEN 'PUBLIC'
                 ELSE pg_catalog.quote_ident(pg_catalog.pg_get_userbyid(acl_role.grantee))
            END
        );
    END LOOP;

    -- Fail closed if an unexpected grant chain could not be removed.
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc AS p
        CROSS JOIN LATERAL pg_catalog.aclexplode(
            COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
        ) AS acl
        WHERE p.oid = admission_oid AND acl.grantee <> p.proowner
    ) THEN
        RAISE EXCEPTION 'Download admission must only be executable by its owner'
            USING ERRCODE = '42501';
    END IF;
END;
$admission_acl$;
"""


async def create_pool(settings: Settings) -> asyncpg.Pool:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=1,
        max_size=max(settings.worker_concurrency + 2, 5),
        command_timeout=30,
        # Recycle connections that have sat idle for a while. Supabase's
        # pooler (and network paths in general) can silently drop
        # long-idle connections; without this, asyncpg only discovers a
        # dead connection when a query on it fails, which is exactly the
        # kind of "worked, then went quiet for hours, then errors on the
        # next request" symptom this guards against.
        max_inactive_connection_lifetime=300,
        # Supabase's pooler (pgbouncer) does not support prepared statements
        # in transaction/session pool mode; each pooled connection may be
        # handed to a different backend session between queries, so a
        # statement prepared on one backend can collide with or vanish from
        # another. Disabling asyncpg's statement cache avoids
        # DuplicatePreparedStatementError entirely. See:
        # https://magicstack.github.io/asyncpg/current/faq.html#why-am-i-getting-prepared-statement-errors
        statement_cache_size=0,
    )
    try:
        async with pool.acquire() as conn:
            await conn.execute(SCHEMA)
    except BaseException:
        await pool.close()
        raise
    logger.info("database_pool_ready")
    return pool


# Errors that mean "this specific connection is dead/stale", as opposed to
# a real query problem (bad SQL, constraint violation, etc). Retrying with a
# fresh connection from the pool is safe and usually succeeds immediately,
# since it's the pooler dropping an idle connection, not the database itself
# being down.
_TRANSIENT_CONNECTION_ERRORS = (
    asyncpg.ConnectionDoesNotExistError,
    asyncpg.InterfaceError,
    asyncpg.TooManyConnectionsError,
    ConnectionResetError,
    OSError,
)


@asynccontextmanager
async def acquire_with_retry(
    pool: asyncpg.Pool, attempts: int = 2, backoff_seconds: float = 0.5
) -> AsyncIterator[asyncpg.pool.PoolConnectionProxy]:
    """Like `pool.acquire()`, but transparently retries once if the pooled
    connection turns out to be stale (Supabase's Session pooler can drop an
    idle connection without asyncpg noticing until the next query runs on
    it). Use this in places doing a single, retry-safe read; for multi-step
    transactions, catching _TRANSIENT_CONNECTION_ERRORS around the whole
    `async with pool.acquire()` block at the call site is more appropriate,
    since a transaction can't be transparently resumed mid-way.
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            async with pool.acquire() as conn:
                yield conn
                return
        except _TRANSIENT_CONNECTION_ERRORS as exc:
            last_error = exc
            logger.warning(
                "db_connection_retry attempt=%s/%s error=%s",
                attempt + 1,
                attempts,
                type(exc).__name__,
            )
            if attempt < attempts - 1:
                await asyncio.sleep(backoff_seconds)
    assert last_error is not None
    raise last_error
