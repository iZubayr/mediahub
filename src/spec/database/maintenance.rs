use super::*;

// In each retention case the surviving row must have the expected identity.
async fn retain(w: World, setup: &str, remaining: &str, expected: &[&str]) -> Result<()> {
    w.sql(setup).await?;
    w.app.clean().await?;
    w.app.clean().await?;
    let rows: Vec<String> = sqlx::query_scalar(remaining).fetch_all(w.db()).await?;
    assert_eq!(rows, expected);
    Ok(())
}
db_cases! { retain;
    daily_buckets(
        "INSERT INTO mediahub_rate_daily SELECT 1,(now() AT TIME ZONE 'UTC')::date-n,n+1 FROM generate_series(0,3) n",
        "SELECT count::text FROM mediahub_rate_daily ORDER BY day DESC",&["1","2"]);
    minute_buckets(
        "INSERT INTO mediahub_rate_minute SELECT 1,floor(extract(epoch FROM now())/60)-n,n FROM unnest(ARRAY[0,3,8]) n",
        "SELECT count::text FROM mediahub_rate_minute ORDER BY bucket DESC",&["0","3"]);
    inbox_retention(
        "INSERT INTO mediahub_webhook_updates(bot_id,update_id,ordering_key,status,finished_at) VALUES
            (7878,1,'a','done',now()-interval '3 days'),(7878,2,'b','failed',now()-interval '12 hours'),(7878,3,'c','queued',NULL)",
        "SELECT status FROM mediahub_webhook_updates ORDER BY update_id",&["failed","queued"]);
    audio_expiration(
        "INSERT INTO mediahub_audio_result_cache(cache_key,payload,expires_at) VALUES
            ('old','{}',now()-interval '1 minute'),('live','{}',now()+interval '1 hour')",
        "SELECT cache_key FROM mediahub_audio_result_cache",&["live"]);
    file_expiration(
        "INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type,expires_at) VALUES
            ('old','a','photo',now()-interval '1 minute'),('live','b','photo',now()+interval '1 hour'),('legacy','c','video',NULL)",
        "SELECT file_id FROM mediahub_telegram_file_cache ORDER BY file_id",&["b","c"]);
    hard_file_retention(
        "INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type,updated_at) VALUES
            ('old','a','document',now()-interval '8 days'),('recent','b','document',now()-interval '6 days')",
        "SELECT source_key FROM mediahub_telegram_file_cache",&["recent"]);
    orphan_source_retention(
        "INSERT INTO mediahub_source_messages(chat_id,message_id,remaining,created_at) VALUES
            (42,91,1,now()-interval '2 days'),(42,92,2,now())",
        "SELECT message_id::text FROM mediahub_source_messages",&["92"]);
    unfinished_source_kept_across_chats(
        "INSERT INTO mediahub_source_messages(chat_id,message_id,remaining,created_at) VALUES
            (42,91,1,now()-interval '2 days'),(44,91,1,now()-interval '2 days');
         INSERT INTO mediahub_jobs(job_id,user_id,chat_id,status_message_id,source_url,source_message_id)
            VALUES (gen_random_uuid(),42,42,11,'src',91)",
        "SELECT chat_id::text FROM mediahub_source_messages",&["42"]);
}

async fn migration(w: World, setup: &str, check: &str, expected: i64) -> Result<()> {
    let j = job(USER);
    w.app.enqueue(&j, Some(91), 1).await?;
    w.sql(setup).await?;
    migrate(w.db()).await?;
    migrate(w.db()).await?;
    assert_eq!(w.count(check).await?, expected);
    assert_eq!(w.app.take_job().await?.unwrap().id, j.id);
    assert_eq!(
        w.count("SELECT remaining::bigint FROM mediahub_source_messages WHERE message_id=91")
            .await?,
        1
    );
    Ok(())
}
db_cases! { migration;
    remove_retired_history(
        "CREATE TABLE mediahub_download_history(link text); INSERT INTO mediahub_download_history VALUES ('obsolete')",
        "SELECT count(*) FROM pg_class WHERE oid=to_regclass('mediahub_download_history')",0);
    remove_retired_watch_list(
        "CREATE TABLE mediahub_watched_users(user_id bigint); INSERT INTO mediahub_watched_users VALUES (42)",
        "SELECT count(*) FROM pg_class WHERE oid=to_regclass('mediahub_watched_users')",0);
    old_user_table_adds_first_name(
        "ALTER TABLE mediahub_users DROP COLUMN first_name; INSERT INTO mediahub_users(user_id) VALUES (42)",
        "SELECT count(*) FROM mediahub_users WHERE user_id=42 AND first_name IS NULL",1);
    clean_only_retired_texts(
        "INSERT INTO mediahub_texts(text_key,text_value) VALUES ('audio_started','x'),('audio_processing','y'),('help','custom')",
        "SELECT count(*) FROM mediahub_texts WHERE text_key='help' AND text_value='custom' AND (SELECT count(*) FROM mediahub_texts)=1",1);
    legacy_video_cache_accepts_audio(
        "ALTER TABLE mediahub_telegram_file_cache DROP CONSTRAINT mediahub_telegram_file_cache_media_type_check;
         ALTER TABLE mediahub_telegram_file_cache ADD CHECK (media_type IN ('video','photo','document'));
         INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type) VALUES ('old','file','video')",
        "WITH added AS (INSERT INTO mediahub_telegram_file_cache(source_key,file_id,media_type) VALUES ('new','voice','audio') RETURNING 1)
            SELECT (SELECT count(*) FROM added)+count(*) FROM mediahub_telegram_file_cache WHERE file_id='file'",2);
    admission_functions_owner_only(
        "GRANT EXECUTE ON FUNCTION mediahub_enqueue_download(uuid,bigint,bigint,bigint,text,integer,integer) TO PUBLIC",
        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
         WHERE n.nspname=current_schema() AND p.proname IN ('mediahub_finish_download','mediahub_enqueue_download')
         AND NOT p.prosecdef AND NOT EXISTS (
            SELECT FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a WHERE a.grantee<>p.proowner)",4);
}
