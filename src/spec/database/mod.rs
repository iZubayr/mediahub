//! Every database case gets a fresh schema, pool, temporary directory and loopback Telegram API.
use crate::{
    App,
    config::Config,
    db::{Job, migrate},
    media::{Item, Source, item, now},
    regressions::server,
};
use anyhow::Result;
use axum::{Json, Router, extract::Path, routing::post};
use futures_util::FutureExt;
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::{
    collections::{HashMap, VecDeque},
    panic::AssertUnwindSafe,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::sync::Semaphore;
use uuid::Uuid;

const ADMIN: i64 = 43;
const USER: i64 = 42;
const POST: &str = "https://www.instagram.com/reel/B7/";

#[derive(Default)]
struct Telegram {
    sent: Vec<(String, Value)>,
    responses: HashMap<String, VecDeque<Value>>,
    delays: HashMap<String, Duration>,
    video_response: Option<std::time::Instant>,
    audio_response: Option<std::time::Instant>,
    audio_pause: Option<Arc<Semaphore>>,
    audio_started: usize,
}
struct World {
    app: App,
    tg: Arc<Mutex<Telegram>>,
    _dir: tempfile::TempDir,
}
impl World {
    async fn new(db: PgPool) -> Result<Self> {
        let tg = Arc::new(Mutex::new(Telegram::default()));
        let log = tg.clone();
        let base = server(Router::new().route(
            "/{method}",
            post(
                move |Path(method): Path<String>, Json(payload): Json<Value>| async move {
                    if method == "sendAudio" {
                        let pause = {
                            let mut state = log.lock().unwrap();
                            state.audio_started += 1;
                            state.audio_pause.clone()
                        };
                        if let Some(pause) = pause {
                            pause.acquire().await.unwrap().forget();
                        }
                    }
                    let delay = log.lock().unwrap().delays.get(&method).copied();
                    if let Some(delay) = delay {
                        tokio::time::sleep(delay).await;
                    }
                    let mut mock = log.lock().unwrap();
                    if method == "sendVideo" {
                        mock.video_response = Some(std::time::Instant::now());
                    }
                    if method == "sendAudio" {
                        mock.audio_response = Some(std::time::Instant::now());
                    }
                    mock.sent.push((method.clone(), payload));
                    let reply = mock
                        .responses
                        .get_mut(&method)
                        .and_then(VecDeque::pop_front)
                        .unwrap_or_else(|| {
                            let result = match method.as_str() {
                                "sendVideo" => json!({"video":{"file_id":"saved-video"}}),
                                "sendAudio" => json!({"audio":{"file_id":"saved-audio"}}),
                                "sendPhoto" => json!({"photo":[{"file_id":"saved-photo"}]}),
                                "sendMessage" => json!({"message_id":mock.sent.len()}),
                                "getChatMember" => json!({"status":"member"}),
                                _ => json!(true),
                            };
                            json!({"ok":true,"result":result})
                        });
                    Json(reply)
                },
            ),
        ))
        .await;
        let dir = tempfile::tempdir()?;
        let mut cfg = Config::read()?;
        cfg.temp = dir.path().to_owned();
        cfg.ytdlp = "not-installed-in-tests".into();
        // A regression which misses a fixture must never reach a live provider.
        let proxy =
            reqwest::Proxy::all(&base)?.no_proxy(reqwest::NoProxy::from_string("127.0.0.1"));
        let http = reqwest::Client::builder()
            .proxy(proxy)
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(5))
            .build()?;
        let app = App::new(cfg, db, http, base, "fixture".into());
        Ok(Self { app, tg, _dir: dir })
    }
    fn db(&self) -> &PgPool {
        &self.app.db
    }
    fn config(&mut self) -> &mut Config {
        &mut Arc::get_mut(&mut self.app.0).unwrap().cfg
    }
    fn respond(&self, method: &str, response: Value) {
        self.tg
            .lock()
            .unwrap()
            .responses
            .entry(method.to_string())
            .or_default()
            .push_back(response);
    }
    fn reply(&self, method: &str, result: Value) {
        self.respond(method, json!({"ok":true,"result":result}))
    }
    fn reject(&self, method: &str, code: u16) {
        self.respond(method,json!({"ok":false,"error_code":code,"description":"private diagnostic","parameters":{"retry_after":0}}));
    }
    fn calls(&self, method: &str) -> Vec<Value> {
        self.tg
            .lock()
            .unwrap()
            .sent
            .iter()
            .filter(|(m, _)| m == method)
            .map(|(_, v)| v.clone())
            .collect()
    }
    fn one(&self, method: &str) -> Value {
        let mut calls = self.calls(method);
        assert_eq!(calls.len(), 1, "expected one {method}: {calls:?}");
        calls.pop().unwrap()
    }
    fn clear(&self) {
        self.tg.lock().unwrap().sent.clear();
    }
    fn delay(&self, method: &str, millis: u64) {
        self.tg
            .lock()
            .unwrap()
            .delays
            .insert(method.into(), Duration::from_millis(millis));
    }
    async fn text(&self, user: i64, input: &str) -> Result<()> {
        self.app.handle(message(user, user, input)).await
    }
    async fn admin(&self, action: &str) -> Result<()> {
        self.app
            .handle(callback(ADMIN, ADMIN, &format!("admin:{action}")))
            .await
    }
    async fn sql(&self, sql: &str) -> Result<()> {
        sqlx::raw_sql(sql).execute(self.db()).await?;
        Ok(())
    }
    async fn count(&self, sql: &str) -> Result<i64> {
        Ok(sqlx::query_scalar(sql).fetch_one(self.db()).await?)
    }
}
fn message(user: i64, chat: i64, text: &str) -> Value {
    json!({"message":{"chat":{"id":chat,"type":if user==chat{"private"}else{"group"}},
        "message_id":91,"from":{"id":user,"first_name":"Guest","username":"guest"},"text":text}})
}
fn callback(user: i64, chat: i64, data: &str) -> Value {
    json!({"callback_query":{"id":"cb","from":{"id":user},"data":data,"message":{
        "chat":{"id":chat},"message_id":88,"date":1700000000,"from":{"id":7878,"is_bot":true}}}})
}
fn job(user: i64) -> Job {
    Job {
        id: Uuid::new_v4(),
        user,
        chat: user,
        status: 11,
        source: POST.into(),
        audio: false,
        interrupted: false,
        claim: None,
    }
}
fn video() -> Item {
    let mut clip = item(
        &json!({"id":"123","video_url":"https://edge.cdninstagram.com/v.mp4","has_audio":true}),
        "reel",
    )
    .unwrap();
    clip.dimensions = Some((720, 1280));
    clip.mp4_bytes = Some(900_000);
    clip
}

async fn isolated<F, Fut>(check: F) -> Result<()>
where
    F: FnOnce(World) -> Fut,
    Fut: Future<Output = Result<()>>,
{
    // Bound the total number of connections even if libtest has many threads.
    static LIMIT: Semaphore = Semaphore::const_new(3);
    let _slot = LIMIT.acquire().await?;
    let opts = std::env::var("TEST_DATABASE_URL")?.parse::<PgConnectOptions>()?;
    let schema = format!("test_{}", Uuid::new_v4().simple());
    let root = PgPoolOptions::new()
        .max_connections(1)
        .connect_with(opts.clone())
        .await?;
    sqlx::query(&format!("CREATE SCHEMA {schema}"))
        .execute(&root)
        .await?;
    let run = async {
        let db = PgPoolOptions::new()
            .max_connections(6)
            .connect_with(opts.options([("search_path", schema.as_str())]))
            .await?;
        migrate(&db).await?;
        let w = World::new(db.clone()).await?;
        let result = AssertUnwindSafe(tokio::time::timeout(Duration::from_secs(40), check(w)))
            .catch_unwind()
            .await;
        db.close().await;
        Ok::<_, anyhow::Error>(result)
    }
    .await;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&root)
        .await?;
    root.close().await;
    match run? {
        Ok(r) => r?,
        Err(panic) => std::panic::resume_unwind(panic),
    }
}

macro_rules! db_cases {
    ($check:ident; $($name:ident($($args:expr),* $(,)?);)+) => {
        $(
            #[tokio::test]
            #[ignore = "requires isolated TEST_DATABASE_URL"]
            async fn $name() -> anyhow::Result<()> {
                isolated(|w| $check(w, $($args),*)).await
            }
        )+
    };
}

mod admin;

mod channels;

mod inbox;

mod queue;
mod resilience;

mod bot;

mod automatic_music;
mod delivery;
mod music;

mod verified_video;

#[cfg(unix)]
mod reel_retry;

mod inline;

mod maintenance;
