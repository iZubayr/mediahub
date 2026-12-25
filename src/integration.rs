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
    assert_eq!(
        web(link, 1)
            .header(key, &app.cfg.secret)
            .send()
            .await?
            .status(),
        200
    );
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
    // Telegram may retry the same update concurrently. All retries should be
    // acknowledged, while only one queued update is stored.
    let retries = futures_util::future::join_all((0..20).map(|_| {
        app.persist(
            9001,
            "chat:42".into(),
            Some(42),
            json!({"update_id":9001,"message":{"chat":{"id":42}}}),
        )
    }))
    .await;
    assert!(retries.into_iter().all(|result| matches!(result, Ok(true))));
    let copies: i64 =
        sqlx::query_scalar("SELECT count(*) FROM mediahub_webhook_updates WHERE update_id=9001")
            .fetch_one(&db)
            .await?;
    assert_eq!(copies, 1);
    sqlx::query("DELETE FROM mediahub_webhook_updates WHERE update_id=9001")
        .execute(&db)
        .await?;
    // Distinct concurrent updates must not exceed the configured queue limit.
    let competing = futures_util::future::join_all((9100..9120).map(|id| {
        app.persist(
            id,
            "chat:42".into(),
            Some(42),
            json!({"update_id":id,"message":{"chat":{"id":42}}}),
        )
    }))
    .await;
    let accepted = competing.into_iter().collect::<Result<Vec<_>, _>>()?;
    assert_eq!(accepted.iter().filter(|&&value| value).count(), 2);
    sqlx::query("DELETE FROM mediahub_webhook_updates WHERE update_id BETWEEN 9100 AND 9119")
        .execute(&db)
        .await?;
    let src = Source::parse(link)?;
    let it = item(
        &json!({"id":"Ab12","ext":"mp4","url":"https://fixture.cdninstagram.com/a"}),
        "reel",
    )?;
    app.metadata.put(src.link(), vec![it.clone()], 60);
    assert!(matches!(
        app.video_cache(&src, &it).await,
        crate::telegram::VideoCache::Miss
    ));
    let inspected_key = app.versioned_key(&src, &it, "v4");
    app.put_file(&inspected_key, "other", "video", 60).await;
    assert!(matches!(
        app.video_cache(&src, &it).await,
        crate::telegram::VideoCache::Legacy
    ));
    sqlx::query("UPDATE mediahub_telegram_file_cache SET expires_at=now()-interval '1 second' WHERE source_key=$1")
        .bind(inspected_key).execute(&db).await?;
    assert!(matches!(
        app.video_cache(&src, &it).await,
        crate::telegram::VideoCache::Miss
    ));
    app.put_file(&app.cache_key(&src, &it), "fixture", "video", 60)
        .await;
    assert!(matches!(
        app.video_cache(&src, &it).await,
        crate::telegram::VideoCache::Legacy
    ));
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
        claim: None,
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
    let callback = |id: i64, action: &str| {
        json!({"callback_query":{
            "id":"1","data":action,"from":{"id":id},"message":{"chat":{"id":id},"message_id":800}
        }})
    };
    app.handle(callback(42, "admin:stats")).await?;
    assert!(
        !sent
            .lock()
            .unwrap()
            .iter()
            .any(|(_, v)| v["text"].as_str().unwrap_or("").contains("📊 Jami"))
    );
    app.handle(callback(43, "admin:stats")).await?;
    assert!(
        sent.lock()
            .unwrap()
            .iter()
            .any(|(_, v)| v["text"].as_str().unwrap_or("").contains("📊 Jami"))
    );
    let before = sent.lock().unwrap().len();
    app.handle(callback(43, "admin:dolimit:daily_download_limit"))
        .await?;
    app.handle(json!({"message":{"message_id":801,"from":{"id":43},"chat":{"id":43,"type":"private"},"text":"17"}})).await?;
    app.settings.remove("requests_per_minute");
    app.settings.remove("daily_download_limit");
    let [minute, daily] = app
        .load_settings(["requests_per_minute", "daily_download_limit"])
        .await;
    assert_eq!(minute, app.cfg.defaults["requests_per_minute"]);
    assert_eq!(daily, 17);
    assert_eq!(app.setting("daily_download_limit").await, 17);
    {
        let records = sent.lock().unwrap();
        let updates: Vec<_> = records[before..]
            .iter()
            .filter(|(m, _)| m == "editMessageText")
            .collect();
        assert_eq!(updates.len(), 2);
        assert!(updates.iter().all(
            |(_, v)| v["message_id"] == 800 && v["reply_markup"]["inline_keyboard"].is_array()
        ));
        assert!(
            updates[1].1["text"]
                .as_str()
                .is_some_and(|s| s.contains("17"))
        );
        assert!(!records[before..].iter().any(|(m, _)| m == "sendMessage"));
    }
    // Two chats request the same newly resolved public video at once.
    let reel = Source::post("reel", "B7")?;
    let mut video = item(
        &json!({"id":"B7","ext":"mp4","url":"https://fixture.cdninstagram.com/b.mp4"}),
        "reel",
    )?;
    video.dimensions = Some((720, 1280));
    video.mp4_bytes = Some(8_000_000);
    app.metadata.put(reel.link(), vec![video.clone()], 60);
    let request = |user| Job {
        id: Uuid::new_v4(),
        chat: user,
        user,
        status: 1000,
        source: reel.link(),
        audio: false,
        interrupted: false,
        claim: None,
    };
    let before = sent.lock().unwrap().len();
    let (one, two) = (request(42), request(44));
    let delivered = tokio::join!(app.deliver(&one), app.deliver(&two));
    assert_eq!(delivered, (true, true));
    {
        let calls = sent.lock().unwrap();
        let videos: Vec<_> = calls[before..]
            .iter()
            .filter(|(method, _)| method == "sendVideo")
            .map(|(_, body)| body)
            .collect();
        assert_eq!(videos.len(), 2);
        assert_eq!(videos[0]["video"], video.url);
        assert_eq!(videos[1]["video"], "fixture");
        assert_ne!(videos[0]["chat_id"], videos[1]["chat_id"]);
        assert!(
            videos
                .iter()
                .all(|v| v["height"] == 1280 && v["width"] == 720)
        );
    }
    for item_count in [11, 12] {
        let story = Source::parse("https://www.instagram.com/stories/fixture/")?;
        let items: Vec<Item> = (1..=item_count)
            .map(|i| Item {
                url: format!("https://fixture.cdninstagram.com/{i}.jpg"),
                alternatives: vec![],
                thumb: None,
                video: false,
                audible: None,
                dimensions: None,
                mp4_bytes: None,
                expires: Some(now() + 300),
                identity: i.to_string(),
            })
            .collect();
        app.metadata.put(story.link(), items.clone(), 60);
        for (i, it) in items.iter().enumerate() {
            app.put_file(
                &app.cache_key(&story, it),
                &format!("story-{}", i + 1),
                "photo",
                60,
            )
            .await;
        }
        let before = sent.lock().unwrap().len();
        let job = Job {
            id: Uuid::new_v4(),
            chat: 42,
            user: 42,
            status: 999,
            source: story.link(),
            audio: false,
            interrupted: false,
            claim: None,
        };
        assert!(app.deliver(&job).await, "{item_count} story photos");
        let calls = sent.lock().unwrap();
        let story_calls: Vec<_> = calls[before..]
            .iter()
            .filter(|(method, _)| method == "sendPhoto")
            .collect();
        assert_eq!(story_calls.len(), item_count);
        for (i, (_, payload)) in story_calls.iter().enumerate() {
            assert_eq!(payload["photo"], format!("story-{}", i + 1));
            assert!(
                payload["caption"]
                    .as_str()
                    .unwrap()
                    .ends_with(&format!(" • {}/{item_count}", i + 1))
            );
        }
        assert!(
            !calls[before..]
                .iter()
                .any(|(method, _)| method == "sendMediaGroup")
        );
    }
    let help = app.text("help").await;
    assert!(help.contains("{requests_per_minute}"));
    assert!(help.contains("{daily_download_limit}"));
    assert!(help.contains("faol storisini"));
    assert!(app.text("uploading").await.contains("{index}/{total}"));
    sqlx::query(
        "INSERT INTO mediahub_texts(text_key,text_value) VALUES ('start','Tanlangan salomlashuv')",
    )
    .execute(&db)
    .await?;
    app.messages.remove("start");
    assert_eq!(app.text("start").await, "Tanlangan salomlashuv");

    db.close().await;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&root)
        .await?;
    Ok(())
}
