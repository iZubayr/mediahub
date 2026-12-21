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
    pub user: i64,
    pub chat: i64,
    pub status: i64,
    pub source: String,
    pub audio: bool,
    pub interrupted: bool,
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
        let result = sqlx::query_scalar(
            "SELECT outcome FROM mediahub_enqueue_download($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,false)",
        )
        .bind(j.id)
        .bind(j.user)
        .bind(j.chat)
        .bind(j.status)
        .bind(&j.source)
        .bind(i32::MAX)
        .bind(self.setting("max_queue_size").await)
        .bind(j.audio)
        .bind(source_id)
        .bind(count)
        .fetch_one(&self.db)
        .await?;
        self.jobs.notify_one();
        Ok(result)
    }
    async fn take_job(&self) -> Result<Option<Job>> {
        let row=sqlx::query("WITH next AS (SELECT job_id,status FROM mediahub_jobs WHERE status IN ('queued','interrupted')
            ORDER BY created_at,job_id FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE mediahub_jobs j SET status='processing',claimed_at=now() FROM next WHERE j.job_id=next.job_id
            RETURNING j.*,next.status='interrupted' AS lost").fetch_optional(&self.db).await?;
        Ok(row.map(|r| Job {
            id: r.get("job_id"),
            user: r.get("user_id"),
            chat: r.get("chat_id"),
            status: r.get("status_message_id"),
            source: r.get("source_url"),
            audio: r.get("audio_only"),
            interrupted: r.get("lost"),
        }))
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
        let ok = with_heartbeat(self.deliver(&job), Duration::from_secs(20), || async {
            let status = sqlx::query_scalar::<_,i64>(
                "UPDATE mediahub_jobs SET claimed_at=now() WHERE job_id=$1 AND status='processing' RETURNING status_message_id",
            )
            .bind(job.id)
            .fetch_one(&self.db)
            .await.unwrap_or(job.status);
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
        let source: Option<i64> = sqlx::query_scalar("SELECT mediahub_finish_download($1,$2,$3)")
            .bind(job.id)
            .bind(job.user)
            .bind(ok)
            .fetch_one(&self.db)
            .await?;
        if let Some(id) = source {
            self.delete(job.chat, id).await;
        }
        Ok(true)
    }
    async fn take_update(&self) -> Result<Option<(i64, Option<Value>, Option<i64>)>> {
        Ok(sqlx::query_as("WITH next AS (
            SELECT u.update_id FROM mediahub_webhook_updates u WHERE u.bot_id=$1 AND u.status IN ('queued','interrupted')
            AND NOT EXISTS (SELECT FROM mediahub_webhook_updates other WHERE other.bot_id=$1 AND other.ordering_key=u.ordering_key AND
            (other.status='processing' OR (other.status IN ('queued','interrupted') AND other.update_id<u.update_id)))
            ORDER BY u.update_id FOR UPDATE OF u SKIP LOCKED LIMIT 1)
            UPDATE mediahub_webhook_updates u SET status='processing',claimed_at=now() FROM next WHERE u.bot_id=$1 AND u.update_id=next.update_id
            RETURNING u.update_id,u.payload,u.chat_id").bind(self.cfg.bot).fetch_optional(&self.db).await?)
    }
    async fn process_update(&self) -> Result<bool> {
        let Some((id, payload, chat)) = self.take_update().await? else {
            return Ok(false);
        };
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
                        "worker failed"
                    );
                    sleep(Duration::from_secs(1)).await
                }
            }
        }
    }
    async fn clean(&self) -> Result<()> {
        sqlx::query("UPDATE mediahub_jobs SET status='interrupted',claimed_at=NULL WHERE status='processing' AND claimed_at < now()-$1::bigint*interval '1 second'").bind(self.cfg.stuck).execute(&self.db).await?;
        sqlx::query("UPDATE mediahub_webhook_updates SET status='interrupted',payload=NULL,claimed_at=NULL WHERE bot_id=$1 AND status='processing' AND claimed_at<now()-$2::bigint*interval '1 second'").bind(self.cfg.bot).bind(self.cfg.stuck).execute(&self.db).await?;
        sqlx::raw_sql("DELETE FROM mediahub_webhook_updates WHERE finished_at<now()-interval '2 days';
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
