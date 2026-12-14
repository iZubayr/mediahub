use crate::{App, config::Config, db::*, media::*, state::client, web};
use anyhow::Result;
use axum::{Json, Router, extract::Path, routing::post};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use std::sync::{Arc, Mutex};
use tokio::net::TcpListener;
use uuid::Uuid;

pub async fn serve(router: Router) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    format!("http://{addr}")
}
#[tokio::test]
#[ignore = "requires an isolated TEST_DATABASE_URL"]
async fn pipeline() -> Result<()> {
    let url = std::env::var("TEST_DATABASE_URL")?;
    let opts = url.parse::<PgConnectOptions>()?;
    let schema = format!("test_{}", Uuid::new_v4().simple());
    let root = PgPoolOptions::new()
        .max_connections(1)
        .connect_with(opts.clone())
        .await?;
    sqlx::query(&format!("CREATE SCHEMA {schema}"))
        .execute(&root)
        .await?;
    let db = PgPoolOptions::new()
        .max_connections(6)
        .connect_with(opts.options([("search_path", schema.as_str())]))
        .await?;
    migrate(&db).await?;
    migrate(&db).await?;
    let sent = Arc::new(Mutex::new(Vec::<(String, Value)>::new()));
    let captured = sent.clone();
    let tg=serve(Router::new().route("/{method}",post(move|Path(method):Path<String>,Json(data):Json<Value>|async move{
        let mut calls=captured.lock().unwrap();
        calls.push((method,data));
        Json(json!({"ok":true,"result":{"message_id":calls.len(),"video":{"file_id":"fixture"}}}))
    }))).await;
    let mut c = Config::read()?;
    c.pending = 2;
    let app = App::new(c, db.clone(), client()?, tg, "fixture".into());
    let base = serve(web::router(app.clone())).await;
    let web = |text: &str, id: i64| {
        app.http.post(format!("{base}/telegram/webhook")).json(&json!({"update_id":id,"message":{"message_id":id,"from":{"id":42},"text":text,"chat":{"id":42,"type":"private"}}}))
    };
    let key = "x-telegram-bot-api-secret-token";
    assert_eq!(web("/start", 1).send().await?.status(), 403);
    assert_eq!(
        app.http
            .get(format!("{base}/health"))
            .send()
            .await?
            .status(),
        200
    );
    let link = "https://www.instagram.com/reel/Ab12/";
    for id in [1, 1, 2, 3] {
        assert_eq!(
            web(if id == 1 { "/help" } else { link }, id)
                .header(key, &app.cfg.secret)
                .send()
                .await?
                .status(),
            if id == 3 { 503 } else { 200 }
        )
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM mediahub_webhook_updates")
        .fetch_one(&db)
        .await?;
    assert_eq!(count, 2);
    let mut stmt = db.begin().await?;
    sqlx::query("SELECT * FROM mediahub_webhook_updates WHERE update_id=1 FOR UPDATE")
        .fetch_one(&mut *stmt)
        .await?;
    assert!(app.take_update().await?.is_none());
    stmt.rollback().await?;
    assert!(app.process_update().await?);
    assert!(app.process_update().await?);
    assert!(!app.process_update().await?);
    let done: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM mediahub_webhook_updates WHERE payload IS NULL AND status='done'",
    )
    .fetch_one(&db)
    .await?;
    assert_eq!(done, 2);
    let src = Source::parse(link)?;
    let it = item(
        &json!({"id":"Ab12","ext":"mp4","url":"https://fixture.cdninstagram.com/a"}),
        "reel",
    )?;
    app.metadata.put(src.link(), vec![it.clone()], 60);
    app.put_file(&app.cache_key(&src, &it), "fixture", "video", 60)
        .await;
    assert!(app.process_job().await?);
    assert!(!app.process_job().await?);
    {
        let calls = sent.lock().unwrap();
        assert!(calls[0].1["text"].as_str().unwrap().contains("100"));
        assert!(calls.iter().any(|(method, v)| method == "sendVideo"
            && v["video"] == "fixture"
            && v["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
                == "music:find:reel:Ab12:0"));
        assert!(
            calls
                .iter()
                .any(|(method, v)| method == "deleteMessage" && v["message_id"] == 2)
        );
    }
    // Unconfirmed uploads must not run again after interruption.
    let job = Job {
        id: Uuid::new_v4(),
        chat: 42,
        user: 42,
        status: 777,
        source: src.link(),
        audio: false,
        interrupted: false,
    };
    assert_eq!(app.enqueue(&job, None, 1).await?, "accepted");
    sqlx::query("UPDATE mediahub_jobs SET status='processing',claimed_at=now()-interval '1 hour'")
        .execute(&db)
        .await?;
    app.clean().await?;
    app.process_job().await?;
    assert_eq!(
        sent.lock()
            .unwrap()
            .iter()
            .filter(|(m, _)| m == "sendVideo")
            .count(),
        1
    );
    app.settings.put("daily_download_limit".into(), 2, 60);
    let (a, b) = tokio::join!(app.rate(500, 2), app.rate(500, 2));
    assert_ne!(a?.is_some(), b?.is_some());
    let callback = |id: i64| json!({"callback_query":{"id":"1","data":"admin:stats","from":{"id":id},"message":{"chat":{"id":id}}}});
    app.handle(callback(42)).await?;
    assert!(
        !sent
            .lock()
            .unwrap()
            .iter()
            .any(|(_, v)| v["text"].as_str().unwrap_or("").contains("📊 Jami"))
    );
    app.handle(callback(43)).await?;
    assert!(
        sent.lock()
            .unwrap()
            .iter()
            .any(|(_, v)| v["text"].as_str().unwrap_or("").contains("📊 Jami"))
    );
    db.close().await;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&root)
        .await?;
    Ok(())
}
