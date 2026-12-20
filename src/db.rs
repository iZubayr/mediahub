use crate::{App, config::Config, media::now};
use anyhow::{Context, Result};
use serde_json::Value;
use sqlx::{
    ConnectOptions, PgPool, Row,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::{sync::atomic::Ordering, time::Duration};
use tokio::time::{interval, sleep};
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
        let mut tx = self.db.begin().await?;
        sqlx::query("SELECT pg_advisory_xact_lock($1)")
            .bind(self.cfg.bot)
            .execute(&mut *tx)
            .await?;
        let exists: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT FROM mediahub_webhook_updates WHERE bot_id=$1 AND update_id=$2)",
        )
        .bind(self.cfg.bot)
        .bind(id)
        .fetch_one(&mut *tx)
        .await?;
        if !exists {
            let n=sqlx::query("INSERT INTO mediahub_webhook_updates(bot_id,update_id,ordering_key,chat_id,payload) SELECT $1,$2,$3,$4,$5 WHERE (SELECT count(*) FROM mediahub_webhook_updates WHERE bot_id=$1 AND status IN ('queued','processing','interrupted'))<$6")
                .bind(self.cfg.bot).bind(id).bind(key).bind(chat).bind(payload).bind(self.cfg.pending).execute(&mut *tx).await?;
            if n.rows_affected() == 0 {
                return Ok(false);
            }
        }
        tx.commit().await?;
        self.inbox.notify_one();
        Ok(true)
    }
    pub async fn rate(&self, user: i64, count: i32) -> Result<Option<&'static str>> {
        let minute = self.setting("requests_per_minute").await;
        let daily = self.setting("daily_download_limit").await;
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
        let mut tick = interval(Duration::from_secs(20));
        tick.tick().await;
        let task = self.deliver(&job);
        tokio::pin!(task);
        let started = now();
        let ok = loop {
            tokio::select! {
                res=&mut task=>break res,
                _=tick.tick()=>{
                    let _=sqlx::query("UPDATE mediahub_jobs SET claimed_at=now() WHERE job_id=$1 AND status='processing'").bind(job.id).execute(&self.db).await;
                    self.edit(job.chat,job.status,&self.text("still_uploading").await.replace("{elapsed_seconds}",&now().saturating_sub(started).to_string())).await;
                }
            }
        };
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
        tokio::pin!(task);
        let mut tick = interval(Duration::from_secs(20));
        tick.tick().await;
        let res = loop {
            tokio::select! {
                res=&mut task=>break res,
                _=tick.tick()=>{let _=sqlx::query("UPDATE mediahub_webhook_updates SET claimed_at=now() WHERE bot_id=$1 AND update_id=$2 AND status='processing'").bind(self.cfg.bot).bind(id).execute(&self.db).await;}
            }
        };
        self.update_count.fetch_sub(1, Ordering::Relaxed);
        let status = if res.is_ok() { "done" } else { "failed" };
        sqlx::query("UPDATE mediahub_webhook_updates SET status=$3,payload=NULL,finished_at=now() WHERE bot_id=$1 AND update_id=$2")
            .bind(self.cfg.bot).bind(id).bind(status).execute(&self.db).await?;
        if res.is_err() {
            tracing::warn!(id, "update failed");
            self.alert("So‘rovni qayta ishlashda xato").await
        }
        self.inbox.notify_one();
        Ok(true)
    }
    pub async fn worker(self, media: bool) {
        loop {
            let notify = if media { &self.jobs } else { &self.inbox };
            let wake = notify.notified();
            match if media {
                self.process_job().await
            } else {
                self.process_update().await
            } {
                Ok(true) => continue,
                Ok(false) => tokio::select! {_=wake=>{},_=sleep(self.cfg.poll)=>{}},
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
