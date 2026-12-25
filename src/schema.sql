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
ALTER TABLE mediahub_jobs ADD COLUMN IF NOT EXISTS audio_only BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE mediahub_jobs ADD COLUMN IF NOT EXISTS source_message_id BIGINT;
-- A claim is valid only for this attempt. Legacy processing rows have no
-- token and must not be replayed because their Telegram outcome is unknown.
ALTER TABLE mediahub_jobs ADD COLUMN IF NOT EXISTS claim_id UUID;
ALTER TABLE mediahub_jobs ADD COLUMN IF NOT EXISTS send_started BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE mediahub_jobs ADD COLUMN IF NOT EXISTS recovered_once BOOLEAN NOT NULL DEFAULT false;

-- A lost commit acknowledgement can arrive after the job already finished.
-- Keep only its random id, never the link or the sender. This insert is part
-- of the same transaction as admission and is also a unique retry fence.
CREATE TABLE IF NOT EXISTS mediahub_admissions (
    job_id UUID PRIMARY KEY,
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_mediahub_admissions_age ON mediahub_admissions (accepted_at);

-- Keep a multi-link input until every link has been delivered successfully.
-- Rejected admissions leave the count incomplete, preserving the input.
CREATE TABLE IF NOT EXISTS mediahub_source_messages (
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    remaining INT NOT NULL CHECK (remaining >= 0),
    failed BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, message_id)
);

CREATE TABLE IF NOT EXISTS mediahub_audio_sessions (
    chat_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    command_message_id BIGINT NOT NULL,
    status_message_id BIGINT NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_mediahub_jobs_user_active
    ON mediahub_jobs (user_id, job_id)
    WHERE status IN ('queued', 'processing', 'interrupted');

CREATE TABLE IF NOT EXISTS mediahub_telegram_file_cache (
    source_key TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    media_type TEXT NOT NULL CHECK (media_type IN ('video', 'photo', 'document', 'audio')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_mediahub_telegram_file_cache_updated
    ON mediahub_telegram_file_cache (updated_at);
ALTER TABLE mediahub_telegram_file_cache
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_mediahub_telegram_file_cache_expires
    ON mediahub_telegram_file_cache (expires_at) WHERE expires_at IS NOT NULL;
DO $audio_cache$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'mediahub_telegram_file_cache'::regclass
          AND conname = 'mediahub_telegram_file_cache_media_type_check'
          AND position('audio' in pg_get_constraintdef(oid)) > 0
    ) THEN
        ALTER TABLE mediahub_telegram_file_cache
            DROP CONSTRAINT IF EXISTS mediahub_telegram_file_cache_media_type_check;
        ALTER TABLE mediahub_telegram_file_cache
            ADD CONSTRAINT mediahub_telegram_file_cache_media_type_check
            CHECK (media_type IN ('video', 'photo', 'document', 'audio'));
    END IF;
END;
$audio_cache$;

-- Audio preparation results survive restarts. Only short metadata and
-- Telegram file_ids are stored, scoped by a hashed version/bot/recording key.
CREATE TABLE IF NOT EXISTS mediahub_audio_result_cache (
    cache_key TEXT PRIMARY KEY,
    payload JSONB NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mediahub_audio_result_cache_expires
    ON mediahub_audio_result_cache (expires_at);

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

-- Privacy migration: remove the retired per-user link archive and watch
-- list, including existing records. Never backfill or recreate them.
DROP TABLE IF EXISTS mediahub_download_history;
DROP TABLE IF EXISTS mediahub_watched_users;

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

-- Retired audio-mode editor entries must not linger as hidden settings.
DELETE FROM mediahub_texts WHERE text_key IN ('audio_started', 'audio_processing');

CREATE TABLE IF NOT EXISTS mediahub_runtime_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value INT NOT NULL,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION mediahub_enqueue_download(
    p_job_id UUID,
    p_user_id BIGINT,
    p_chat_id BIGINT,
    p_status_message_id BIGINT,
    p_source_url TEXT,
    p_max_active_jobs INTEGER,
    p_max_queue_size INTEGER,
    p_audio_only BOOLEAN,
    p_source_message_id BIGINT,
    p_source_link_count INTEGER,
    p_start_immediately BOOLEAN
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
    IF p_source_message_id IS NOT NULL AND (p_source_link_count IS NULL OR p_source_link_count < 1) THEN
        RAISE EXCEPTION 'Source link count must be positive' USING ERRCODE = '22023';
    END IF;
    PERFORM pg_advisory_xact_lock(1296581713, 1);

    -- Keep these reads in statements AFTER the lock, not inside its CTE.
    -- A single gate also protects the initially empty tables across processes.
    -- mediahub_jobs is the canonical active-job record.  Include unmatched
    -- rows from the old reservation table so rolling upgrades and legacy
    -- acquire_job_slot callers retain their slots without double-counting
    -- rows written by an older application version.
    SELECT count(*) INTO active_count
    FROM (
        SELECT job.job_id
        FROM mediahub_jobs AS job
        WHERE job.user_id = p_user_id
          AND job.status IN ('queued', 'processing', 'interrupted')
        UNION ALL
        SELECT active.job_id
        FROM mediahub_active_jobs AS active
        WHERE active.user_id = p_user_id
          AND NOT EXISTS (
              SELECT FROM mediahub_jobs AS job
              WHERE job.job_id = active.job_id
          )
        LIMIT GREATEST(p_max_active_jobs, 0)
    ) AS current_jobs;
    IF active_count >= p_max_active_jobs THEN
        RETURN QUERY SELECT 'active_limit'::TEXT, NULL::BIGINT;
        RETURN;
    END IF;
    queued_count := 0;
    IF NOT p_start_immediately THEN
        SELECT count(*) INTO queued_count FROM mediahub_jobs WHERE status = 'queued';
        IF queued_count >= p_max_queue_size THEN
            RETURN QUERY SELECT 'queue_full'::TEXT, queued_count;
            RETURN;
        END IF;
    END IF;

    -- The durable queue row is also the active-slot record.  Older releases
    -- duplicated user_id/job_id in mediahub_active_jobs; retaining that table
    -- only for unmatched legacy reservations. The separate short-lived UUID
    -- receipt can confirm a commit even after a worker removes the queue row.
    INSERT INTO mediahub_admissions (job_id) VALUES (p_job_id);
    INSERT INTO mediahub_jobs
        (job_id, user_id, chat_id, status_message_id, source_url, status,
         audio_only, source_message_id, claimed_at)
        VALUES (p_job_id, p_user_id, p_chat_id, p_status_message_id, p_source_url,
                CASE WHEN p_start_immediately THEN 'processing' ELSE 'queued' END,
                p_audio_only, p_source_message_id,
                CASE WHEN p_start_immediately THEN now() ELSE NULL END);
    IF p_source_message_id IS NOT NULL THEN
        INSERT INTO mediahub_source_messages (chat_id, message_id, remaining)
            VALUES (p_chat_id, p_source_message_id, p_source_link_count)
            ON CONFLICT (chat_id, message_id) DO NOTHING;
    END IF;
    RETURN QUERY SELECT 'accepted'::TEXT, queued_count + CASE WHEN p_start_immediately THEN 0 ELSE 1 END;
END;
$admission$;

-- Keep old signatures for rolling upgrades and offline tools.
CREATE OR REPLACE FUNCTION mediahub_enqueue_download(
    p_job_id UUID, p_user_id BIGINT, p_chat_id BIGINT,
    p_status_message_id BIGINT, p_source_url TEXT,
    p_max_active_jobs INTEGER, p_max_queue_size INTEGER
)
RETURNS TABLE (outcome TEXT, queue_size BIGINT)
LANGUAGE sql VOLATILE SECURITY INVOKER PARALLEL UNSAFE
SET search_path FROM CURRENT
AS $legacy$
    SELECT * FROM mediahub_enqueue_download(
        p_job_id, p_user_id, p_chat_id, p_status_message_id, p_source_url,
        p_max_active_jobs, p_max_queue_size, false, NULL::BIGINT, 1, false
    );
$legacy$;

CREATE OR REPLACE FUNCTION mediahub_enqueue_download(
    p_job_id UUID, p_user_id BIGINT, p_chat_id BIGINT,
    p_status_message_id BIGINT, p_source_url TEXT,
    p_max_active_jobs INTEGER, p_max_queue_size INTEGER,
    p_audio_only BOOLEAN, p_source_message_id BIGINT, p_source_link_count INTEGER
)
RETURNS TABLE (outcome TEXT, queue_size BIGINT)
LANGUAGE sql VOLATILE SECURITY INVOKER PARALLEL UNSAFE
SET search_path FROM CURRENT
AS $request$
    SELECT * FROM mediahub_enqueue_download(
        p_job_id, p_user_id, p_chat_id, p_status_message_id,
        p_source_url, p_max_active_jobs, p_max_queue_size,
        p_audio_only, p_source_message_id, p_source_link_count, false
    );
$request$;

CREATE OR REPLACE FUNCTION mediahub_finish_download(
    p_job_id UUID, p_user_id BIGINT, p_completed BOOLEAN
)
RETURNS BIGINT
LANGUAGE plpgsql VOLATILE SECURITY INVOKER PARALLEL UNSAFE
SET search_path FROM CURRENT
AS $finish$
DECLARE
    finished RECORD;
    source_state RECORD;
BEGIN
    DELETE FROM mediahub_jobs WHERE job_id = p_job_id AND user_id = p_user_id
        RETURNING chat_id, source_message_id INTO finished;
    IF NOT FOUND THEN RETURN NULL; END IF;
    DELETE FROM mediahub_active_jobs WHERE job_id = p_job_id AND user_id = p_user_id;
    IF finished.source_message_id IS NULL THEN RETURN NULL; END IF;
    -- Row locking makes concurrent completions of the same input serialize.
    UPDATE mediahub_source_messages
        SET remaining = remaining - 1, failed = failed OR NOT p_completed
        WHERE chat_id = finished.chat_id AND message_id = finished.source_message_id AND remaining > 0
        RETURNING remaining, failed INTO source_state;
    IF FOUND AND source_state.remaining = 0 THEN
        DELETE FROM mediahub_source_messages
            WHERE chat_id = finished.chat_id AND message_id = finished.source_message_id;
        IF NOT source_state.failed THEN RETURN finished.source_message_id; END IF;
    END IF;
    RETURN NULL;
END;
$finish$;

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
    FOR admission_oid, admission_identity IN SELECT p.oid,
           pg_catalog.format('%I.%I(%s)', n.nspname, p.proname,
                             pg_catalog.pg_get_function_identity_arguments(p.oid))
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE p.oid IN (pg_catalog.to_regprocedure(pg_catalog.format(
        '%I.mediahub_enqueue_download(pg_catalog.uuid,pg_catalog.int8,pg_catalog.int8,pg_catalog.int8,pg_catalog.text,pg_catalog.int4,pg_catalog.int4)',
        pg_catalog.current_schema()
    )), pg_catalog.to_regprocedure(pg_catalog.format(
        '%I.mediahub_enqueue_download(pg_catalog.uuid,pg_catalog.int8,pg_catalog.int8,pg_catalog.int8,pg_catalog.text,pg_catalog.int4,pg_catalog.int4,pg_catalog.bool,pg_catalog.int8,pg_catalog.int4)',
        pg_catalog.current_schema()
    )), pg_catalog.to_regprocedure(pg_catalog.format(
        '%I.mediahub_enqueue_download(pg_catalog.uuid,pg_catalog.int8,pg_catalog.int8,pg_catalog.int8,pg_catalog.text,pg_catalog.int4,pg_catalog.int4,pg_catalog.bool,pg_catalog.int8,pg_catalog.int4,pg_catalog.bool)',
        pg_catalog.current_schema()
    )), pg_catalog.to_regprocedure(pg_catalog.format(
        '%I.mediahub_finish_download(pg_catalog.uuid,pg_catalog.int8,pg_catalog.bool)',
        pg_catalog.current_schema()
    ))) LOOP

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
    END LOOP;
END;
$admission_acl$;
