use crate::{App, config::Config, media::now};
use anyhow::{Context, Result};
use serde_json::Value;
use sqlx::{
    ConnectOptions, PgPool, Row,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::{sync::atomic::Ordering, time::Duration};
use tokio::time::{interval, sleep, timeout};
use uuid::Uuid;
#[cfg(test)]
#[path = "spec/database/mod.rs"]
mod database;
#[cfg(test)]
#[path = "integration.rs"]
mod integration;

pub async fn connect(c: &Config) -> Result<PgPool> {
    let opts = c
        .database
        .parse::<PgConnectOptions>()?
        .log_statements(if c.log_sql {
            log::LevelFilter::Info
        } else {
            log::LevelFilter::Off
        })
        .log_slow_statements(log::LevelFilter::Warn, Duration::from_millis(c.slow_ms));
    let pool = PgPoolOptions::new()
        .max_connections(c.pool_max)
        .min_connections(c.pool_min)
        .acquire_slow_threshold(Duration::from_millis(c.wait_ms))
        .acquire_timeout(Duration::from_secs(10))
        .connect_with(opts)
        .await?;
    migrate(&pool).await?;
    Ok(pool)
}
pub async fn migrate(pool: &PgPool) -> Result<()> {
    let mut tx = pool.begin().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(1296581713,2)")
        .execute(&mut *tx)
        .await?;
    sqlx::raw_sql(include_str!("schema.sql"))
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}
pub fn route(v: &Value) -> Option<(String, Option<i64>)> {
    let chat = v["message"]["chat"]["id"]
        .as_i64()
        .or_else(|| v["callback_query"]["message"]["chat"]["id"].as_i64());
    if let Some(id) = chat {
        return Some((format!("chat:{id}"), chat));
    }
    for k in ["inline_query", "callback_query", "my_chat_member"] {
        if let Some(id) = v[k]["from"]["id"].as_i64() {
            return Some((format!("user:{id}"), None));
        }
    }
    None
}

pub struct Job {
    pub id: Uuid,
    pub claim: Option<Uuid>,
    pub user: i64,
    pub chat: i64,
    pub status: i64,
    pub source: String,
    pub audio: bool,
    pub interrupted: bool,
}

fn sqlstate(e: &sqlx::Error) -> String {
    match e {
        sqlx::Error::Database(db) => db.code().map(|code| code.into_owned()).unwrap_or_default(),
        sqlx::Error::Io(_) => "io".into(),
        sqlx::Error::PoolTimedOut => "pool_timeout".into(),
        sqlx::Error::Tls(_) => "tls".into(),
        sqlx::Error::Protocol(_) => "protocol".into(),
        _ => "other".into(),
    }
}
fn transient(e: &sqlx::Error) -> bool {
    let code = sqlstate(e);
    code.starts_with("08")
        || matches!(
            code.as_str(),
            "io" | "pool_timeout"
                | "tls"
                | "protocol"
                | "40001"
                | "40P01"
                | "55P03"
                | "53300"
                | "57P01"
                | "57P02"
                | "57P03"
        )
}
pub(crate) fn admission_notice(e: &anyhow::Error) -> &'static str {
    if e.downcast_ref::<sqlx::Error>().is_some_and(|error| {
        matches!(
            error,
            sqlx::Error::Database(_) | sqlx::Error::PoolTimedOut | sqlx::Error::PoolClosed
        ) && !sqlstate(error).starts_with("08")
    }) {
        "server_busy_enqueue"
    } else {
        "enqueue_uncertain"
    }
}

// Only for idempotent SQL operations. Never wrap an HTTP/Telegram send.
async fn retry_write<T, F, Fut>(stage: &'static str, mut write: F) -> sqlx::Result<T>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = sqlx::Result<T>>,
{
    for attempt in 0..=2 {
        match write().await {
            Ok(v) => return Ok(v),
            Err(e) => {
                let retry = attempt < 2 && transient(&e);
                tracing::warn!(stage, attempt, retry, sqlstate=%sqlstate(&e), "queue write failed");
                if !retry {
                    return Err(e);
                }
                sleep(Duration::from_millis(50 << attempt)).await;
            }
        }
    }
    unreachable!()
}
impl App {
    pub async fn persist(
        &self,
        id: i64,
        key: String,
        chat: Option<i64>,
        payload: Value,
    ) -> Result<bool> {
        let received = std::time::Instant::now();
        let mut tx = self.db.begin().await?;
        sqlx::query("SELECT pg_advisory_xact_lock($1)")
            .bind(self.cfg.bot)
            .execute(&mut *tx)
            .await?;
        // Keep the advisory lock in a separate statement so the capacity
        // check sees the preceding writer's commit. Duplicates must still
        // receive a successful acknowledgement when the queue is full.
        let inserted = sqlx::query(
            "INSERT INTO mediahub_webhook_updates(bot_id,update_id,ordering_key,chat_id,payload)
            SELECT $1,$2,$3,$4,$5 WHERE (SELECT count(*) FROM mediahub_webhook_updates
            WHERE bot_id=$1 AND status IN ('queued','processing','interrupted'))<$6
            ON CONFLICT (bot_id,update_id) DO NOTHING",
        )
        .bind(self.cfg.bot)
        .bind(id)
        .bind(key)
        .bind(chat)
        .bind(payload)
        .bind(self.cfg.pending)
        .execute(&mut *tx)
        .await?
        .rows_affected();
        // A replay can be the only notification after a restart or a lost
        // response. Wake the worker only if this update is still queued.
        let wake = if inserted == 0 {
            let Some(queued) = sqlx::query_scalar::<_, bool>(
                "SELECT status='queued' FROM mediahub_webhook_updates WHERE bot_id=$1 AND update_id=$2",
            ).bind(self.cfg.bot).bind(id).fetch_optional(&mut *tx).await? else {
                return Ok(false);
            };
            queued
        } else {
            true
        };
        if inserted != 0 {
            // Publish before COMMIT: an already polling worker can pick the
            // update up as soon as it becomes visible. Replays keep its time.
            self.arrivals.put(id.to_string(), received, 3600);
        }
        tx.commit().await?;
        if wake {
            self.inbox.notify_one();
        }
        Ok(true)
    }
    pub async fn rate(&self, user: i64, count: i32) -> Result<Option<&'static str>> {
        let [minute, daily, _, _] = self
            .load_settings([
                "requests_per_minute",
                "daily_download_limit",
                "max_queue_size",
                "caption_link_enabled",
            ])
            .await;
        let (ok,day):(bool,bool)=sqlx::query_as("WITH m AS (
            INSERT INTO mediahub_rate_minute(user_id,bucket,count) VALUES ($1,$2,1)
            ON CONFLICT(user_id,bucket) DO UPDATE SET count=mediahub_rate_minute.count+1 RETURNING count<=$3 AS ok),
            d AS (INSERT INTO mediahub_rate_daily(user_id,day,count) SELECT $1,(now() AT TIME ZONE 'UTC')::date,$4 FROM m WHERE ok AND $4 BETWEEN 1 AND $5
            ON CONFLICT(user_id,day) DO UPDATE SET count=mediahub_rate_daily.count+EXCLUDED.count WHERE mediahub_rate_daily.count<=$5-$4 RETURNING 1)
            SELECT ok,EXISTS(SELECT FROM d) FROM m").bind(user).bind((now()/60) as i64).bind(minute).bind(count).bind(daily).fetch_one(&self.db).await?;
        Ok(if !ok {
            Some("rate_limited")
        } else if !day && count > 0 {
            Some("daily_limit_reached")
        } else {
            None
        })
    }
    pub async fn enqueue(&self, j: &Job, source_id: Option<i64>, count: i32) -> Result<String> {
        let capacity = self.setting("max_queue_size").await;
        let submit = || {
            sqlx::query_scalar::<_,String>(
            "SELECT outcome FROM mediahub_enqueue_download($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,false)",
        )
        .bind(j.id)
        .bind(j.user)
        .bind(j.chat)
        .bind(j.status)
        .bind(&j.source)
        .bind(i32::MAX)
        .bind(capacity)
        .bind(j.audio)
        .bind(source_id)
        .bind(count)
        .fetch_one(&self.db)
        };
        let result = match submit().await {
            Ok(outcome) => outcome,
            Err(err) if transient(&err) => {
                tracing::warn!(sqlstate=%sqlstate(&err), "checking admission after database failure");
                self.reconcile_admission(j.id, submit).await?
            }
            Err(err) => {
                tracing::warn!(sqlstate=%sqlstate(&err), "admission rejected by database");
                return Err(err.into());
            }
        };
        self.jobs.notify_one();
        Ok(result)
    }
    async fn reconcile_admission<F, Fut>(&self, id: Uuid, submit: F) -> Result<String>
    where
        F: Fn() -> Fut,
        Fut: Future<Output = sqlx::Result<String>>,
    {
        let accepted = || {
            sqlx::query_scalar::<_, bool>(
                "SELECT EXISTS(SELECT FROM mediahub_admissions WHERE job_id=$1)",
            )
            .bind(id)
            .fetch_one(&self.db)
        };
        // The first call may still commit between the check and a retry.
        // Reuse the UUID and recheck after a collision or queue rejection.
        let result = retry_write("admission", || async {
            if accepted().await? {
                return Ok("accepted".to_owned());
            }
            submit().await
        })
        .await;
        if matches!(&result,Ok(v) if v=="accepted") {
            return Ok("accepted".to_owned());
        }
        match (accepted().await, result) {
            (Ok(true), _) => Ok("accepted".to_owned()),
            (Ok(false), Ok(verified)) => Ok(verified),
            // A later pool timeout or failed read says nothing about the
            // first transaction. Do not invite a duplicate submission.
            _ => anyhow::bail!("queue admission could not be verified"),
        }
    }
    async fn take_job(&self) -> Result<Option<Job>> {
        let claim = Uuid::new_v4();
        let row=sqlx::query("WITH next AS (SELECT job_id,status FROM mediahub_jobs WHERE status IN ('queued','interrupted')
            ORDER BY created_at,job_id FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE mediahub_jobs j SET status='processing',claimed_at=now(),claim_id=$1,
            send_started=j.send_started OR next.status='interrupted' FROM next WHERE j.job_id=next.job_id
            RETURNING j.*,next.status='interrupted' AS lost").bind(claim).fetch_optional(&self.db).await?;
        Ok(row.map(|r| Job {
            id: r.get("job_id"),
            claim: Some(claim),
            user: r.get("user_id"),
            chat: r.get("chat_id"),
            status: r.get("status_message_id"),
            source: r.get("source_url"),
            audio: r.get("audio_only"),
            interrupted: r.get("lost"),
        }))
    }
    pub(crate) async fn begin_dispatch(&self, j: &Job) -> sqlx::Result<bool> {
        let Some(claim) = j.claim else {
            return Ok(false);
        };
        // Commit intent before the very first irreversible send. The token
        // prevents a slow, superseded owner from sending or finishing a job.
        let update = retry_write("dispatch", || {
            sqlx::query(
                "UPDATE mediahub_jobs SET send_started=true,claimed_at=now()
             WHERE job_id=$1 AND claim_id=$2 AND status='processing'",
            )
            .bind(j.id)
            .bind(claim)
            .execute(&self.db)
        })
        .await?;
        Ok(update.rows_affected() == 1)
    }
    async fn finish_owned(&self, j: &Job, ok: bool) -> sqlx::Result<Option<i64>> {
        retry_write("finish", || sqlx::query_scalar::<_,Option<i64>>(
            "SELECT mediahub_finish_download(job_id,user_id,$4)
             FROM (SELECT job_id,user_id FROM mediahub_jobs
             WHERE job_id=$1 AND user_id=$2 AND claim_id=$3 AND status='processing' FOR UPDATE) AS owned"
        ).bind(j.id).bind(j.user).bind(j.claim).bind(ok).fetch_optional(&self.db))
        .await.map(Option::flatten)
    }
    async fn process_job(&self) -> Result<bool> {
        let Some(job) = self.take_job().await? else {
            return Ok(false);
        };
        self.job_count.fetch_add(1, Ordering::Relaxed);
        // Notifications coalesce. Let the next worker check for a backlog
        // before this one spends time on the network.
        self.jobs.notify_one();
        let started = now();
        let ok = with_heartbeat(self.deliver_claimed(&job), Duration::from_secs(20), || async {
            let status = sqlx::query_scalar::<_,i64>(
                "UPDATE mediahub_jobs SET claimed_at=now() WHERE job_id=$1 AND claim_id=$2 AND status='processing' RETURNING status_message_id",
            )
            .bind(job.id)
            .bind(job.claim)
            .fetch_one(&self.db)
            .await.unwrap_or(0);
            if status == 0 { return; }
            let _ = timeout(Duration::from_secs(2), async {
                self.edit(
                    job.chat,
                    status,
                    &self.text("still_uploading").await.replace(
                        "{elapsed_seconds}",
                        &now().saturating_sub(started).to_string(),
                    ),
                )
                .await;
            })
            .await;
        })
        .await;
        self.job_count.fetch_sub(1, Ordering::Relaxed);
        let source = self.finish_owned(&job, ok?).await?;
        if let Some(id) = source {
            self.delete(job.chat, id).await;
        }
        Ok(true)
    }
    #[cfg(test)]
    async fn take_update(&self) -> Result<Option<(i64, Option<Value>, Option<i64>)>> {
        self.claim_update(true).await
    }
    async fn claim_update(
        &self,
        allow_audio: bool,
    ) -> Result<Option<(i64, Option<Value>, Option<i64>)>> {
        Ok(sqlx::query_as("WITH next AS (
            SELECT u.update_id FROM mediahub_webhook_updates u WHERE u.bot_id=$1 AND u.status IN ('queued','interrupted')
            AND ($2 OR COALESCE(u.payload #>> '{callback_query,data}', '') !~ '^(music|audio):')
            AND NOT EXISTS (SELECT FROM mediahub_webhook_updates other WHERE other.bot_id=$1 AND other.ordering_key=u.ordering_key AND
            (other.status='processing' OR (other.status IN ('queued','interrupted') AND other.update_id<u.update_id)))
            ORDER BY u.update_id FOR UPDATE OF u SKIP LOCKED LIMIT 1)
            UPDATE mediahub_webhook_updates u SET status='processing',claimed_at=now() FROM next WHERE u.bot_id=$1 AND u.update_id=next.update_id
            RETURNING u.update_id,u.payload,u.chat_id").bind(self.cfg.bot).bind(allow_audio).fetch_optional(&self.db).await?)
    }
    async fn process_update(&self) -> Result<bool> {
        // Reserve before the SQL claim, never after it. Otherwise concurrent
        // workers could all claim audio, leaving no one to handle /admin.
        let permit = self.audio_updates.try_acquire().ok();
        let Some((id, payload, chat)) = self.claim_update(permit.is_some()).await? else {
            return Ok(false);
        };
        if !payload
            .as_ref()
            .and_then(|v| v["callback_query"]["data"].as_str())
            .is_some_and(|s| s.starts_with("music:") || s.starts_with("audio:"))
        {
            drop(permit);
        }
        self.update_count.fetch_add(1, Ordering::Relaxed);
        let task = async {
            if let Some(v) = payload {
                self.handle(v).await
            } else if let Some(c) = chat {
                self.say(c, "Server qayta ishga tushdi. So‘rovni qayta yuboring.")
                    .await
                    .map(|_| ())
            } else {
                Ok(())
            }
        };
        self.inbox.notify_one();
        let res = with_heartbeat(task, Duration::from_secs(20), || async {
            let _=sqlx::query("UPDATE mediahub_webhook_updates SET claimed_at=now() WHERE bot_id=$1 AND update_id=$2 AND status='processing'").bind(self.cfg.bot).bind(id).execute(&self.db).await;
        }).await;
        self.update_count.fetch_sub(1, Ordering::Relaxed);
        let status = if res.is_ok() { "done" } else { "failed" };
        sqlx::query("UPDATE mediahub_webhook_updates SET status=$3,payload=NULL,finished_at=now() WHERE bot_id=$1 AND update_id=$2")
            .bind(self.cfg.bot).bind(id).bind(status).execute(&self.db).await?;
        if res.is_err() {
            tracing::warn!("update failed");
            self.alert("So‘rovni qayta ishlashda xato").await
        }
        Ok(true)
    }
    pub async fn worker(self, media: bool) {
        let (notify, poll) = if media {
            (&self.jobs, &self.job_poll)
        } else {
            (&self.inbox, &self.inbox_poll)
        };
        loop {
            match if media {
                self.process_job().await
            } else {
                self.process_update().await
            } {
                Ok(true) => continue,
                Ok(false) => idle_wait(notify, poll, self.cfg.poll).await,
                Err(e) => {
                    tracing::warn!(
                        media,
                        db = e.downcast_ref::<sqlx::Error>().is_some(),
                        sqlstate = e.downcast_ref::<sqlx::Error>().map(sqlstate),
                        "worker failed"
                    );
                    sleep(Duration::from_secs(1)).await
                }
            }
        }
    }
    async fn clean(&self) -> Result<()> {
        let recovered = sqlx::query(
            "UPDATE mediahub_jobs SET
            status=CASE WHEN claim_id IS NOT NULL AND NOT send_started AND NOT recovered_once
                        THEN 'queued' ELSE 'interrupted' END,
            claimed_at=NULL,claim_id=NULL,recovered_once=true
            WHERE status='processing' AND claimed_at < now()-$1::bigint*interval '1 second'",
        )
        .bind(self.cfg.stuck)
        .execute(&self.db)
        .await?
        .rows_affected();
        if recovered > 0 {
            tracing::warn!(recovered, "expired media leases");
            self.jobs.notify_one();
        }
        sqlx::query("UPDATE mediahub_webhook_updates SET status='interrupted',payload=NULL,claimed_at=NULL WHERE bot_id=$1 AND status='processing' AND claimed_at<now()-$2::bigint*interval '1 second'").bind(self.cfg.bot).bind(self.cfg.stuck).execute(&self.db).await?;
        sqlx::raw_sql("DELETE FROM mediahub_webhook_updates WHERE finished_at<now()-interval '2 days';
            DELETE FROM mediahub_admissions WHERE accepted_at<now()-interval '15 minutes';
            DELETE FROM mediahub_audio_result_cache WHERE expires_at<now();
            DELETE FROM mediahub_telegram_file_cache WHERE expires_at<now() OR updated_at<now()-interval '7 days';
            DELETE FROM mediahub_rate_minute WHERE bucket<floor(extract(epoch FROM now())/60)-5;
            DELETE FROM mediahub_rate_daily WHERE day<(now() AT TIME ZONE 'UTC')::date-1;
            DELETE FROM mediahub_source_messages WHERE created_at<now()-interval '1 day' AND NOT EXISTS (SELECT FROM mediahub_jobs j WHERE j.chat_id=mediahub_source_messages.chat_id AND j.source_message_id=mediahub_source_messages.message_id);").execute(&self.db).await.context("cleanup")?;
        Ok(())
    }
    pub async fn maintain(self) {
        loop {
            if self.clean().await.is_err() {
                tracing::error!("maintenance failed")
            }
            sleep(Duration::from_secs(30)).await
        }
    }
}

// All workers listen for live submissions. Only one per queue needs to
// query PostgreSQL periodically for recovered or externally queued work.
async fn idle_wait(notify: &tokio::sync::Notify, poll: &tokio::sync::Mutex<()>, delay: Duration) {
    tokio::select! {
        _ = notify.notified() => (),
        _ = async {
            let _guard = poll.lock().await;
            sleep(delay).await;
        } => (),
    }
}

// A slow lease refresh or status edit must never stop polling the upload.
// Both futures are scoped here, including cancellation when work finishes.
async fn with_heartbeat<T, F: Future<Output = ()>>(
    work: impl Future<Output = T>,
    period: Duration,
    mut renew: impl FnMut() -> F,
) -> T {
    tokio::select! {
        biased;
        result = work => result,
        never = async {
            let mut tick = interval(period);
            tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            tick.tick().await;
            loop {
                tick.tick().await;
                renew().await;
            }
        } => never,
    }
}

#[cfg(test)]
mod scheduling {
    use super::*;
    use tokio::sync::{Mutex, Notify};

    #[tokio::test]
    async fn submission_wakes_a_waiter_even_when_poll_lock_is_held() {
        let notify = Notify::new();
        let poll = Mutex::new(());
        let _guard = poll.lock().await;
        notify.notify_one();
        timeout(
            Duration::from_secs(1),
            idle_wait(&notify, &poll, Duration::from_secs(60)),
        )
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn stalled_heartbeat_cannot_hold_delivery_open() {
        let editing = Notify::new();
        let result = timeout(
            Duration::from_secs(1),
            with_heartbeat(
                async {
                    editing.notified().await;
                    42
                },
                Duration::from_millis(1),
                || async {
                    editing.notify_one();
                    std::future::pending().await
                },
            ),
        )
        .await;
        assert_eq!(result.unwrap(), 42);
    }
}
