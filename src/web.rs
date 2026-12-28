use crate::{App, db::route};
use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, State},
    http::{HeaderMap, StatusCode},
    routing::{get, post},
};
use serde_json::{Value, json};
use std::{sync::atomic::Ordering, time::Duration};
use subtle::ConstantTimeEq;

pub fn router(app: App) -> Router {
    Router::new()
        .route("/live", get(async || Json(json!({"status":"ok"}))))
        .route("/health", get(health))
        .route(
            "/inline/media/{token}/{filename}",
            get(crate::inline::relay),
        )
        .route(&app.cfg.path, post(webhook))
        .layer(DefaultBodyLimit::max(app.cfg.body))
        .with_state(app)
}
async fn health(State(app): State<App>) -> Result<Json<Value>, StatusCode> {
    let start = std::time::Instant::now();
    if !matches!(
        tokio::time::timeout(
            Duration::from_secs(5),
            sqlx::query("SELECT 1").execute(&app.db)
        )
        .await,
        Ok(Ok(_))
    ) {
        return Err(StatusCode::SERVICE_UNAVAILABLE);
    }
    let db_ms = start.elapsed().as_millis();
    let [requests, youtube, audio] = tokio::time::timeout(
        Duration::from_secs(3),
        app.load_settings(crate::ui::SONG_LIMITS),
    )
    .await
    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    let (active, waiting) = app.audio.usage();
    let (youtube_active, audio_active) = app.audio.processing();
    let (reserved, peak, tools) = crate::scratch::usage();
    Ok(Json(
        json!({"status":"ok","database":"ok","database_ms":db_ms,"mode":"webhook","runtime":"rust",
            "delivery":"stream","workers":"embedded","revision":crate::REVISION,
            "resident_extractors":app.public_worker.capacity(),
            "telegram_api":if app.cfg.telegram_base == crate::config::CLOUD_BOT_API {"cloud"} else {"local"},
            "media_worker_slots":{"active":app.job_count.load(Ordering::Relaxed),"capacity":app.cfg.workers},
            "update_worker_slots":{"active":app.update_count.load(Ordering::Relaxed),"capacity":app.cfg.updates},
            "music_slots":{"active":active, "waiting":waiting,"capacity":requests,
                "youtube_active":youtube_active, "audio_active":audio_active,
                "youtube_capacity":youtube,"audio_capacity":audio},
            "audio_memory":{"limit_mib":app.cfg.audio_ram_budget() >> 20,
                "reserved_kib":reserved >> 10,"peak_reserved_kib":peak >> 10,"tracked_tools":tools},
            "database_pool":{"size":app.db.size(),"idle":app.db.num_idle(),"max_size":app.cfg.pool_max},
            "public_story_provider":app.cfg.provider,"owner_alerts_enabled":app.cfg.alerts.is_some(),
            "full_music_verification":if app.cfg.verify{"fingerprint"}else{"metadata"}
        }),
    ))
}
async fn webhook(State(app): State<App>, headers: HeaderMap, body: Bytes) -> StatusCode {
    let token = headers
        .get("x-telegram-bot-api-secret-token")
        .map(|v| v.as_bytes())
        .unwrap_or_default();
    if !bool::from(token.ct_eq(app.cfg.secret.as_bytes())) {
        return StatusCode::FORBIDDEN;
    }
    let Ok(v) = serde_json::from_slice::<Value>(&body) else {
        return StatusCode::BAD_REQUEST;
    };
    let Some(id) = v["update_id"].as_i64().filter(|i| *i >= 0) else {
        return StatusCode::BAD_REQUEST;
    };
    let Some((key, chat)) = route(&v) else {
        return StatusCode::BAD_REQUEST;
    };
    if matches!(app.persist(id, key, chat, v).await, Ok(true)) {
        StatusCode::OK
    } else {
        StatusCode::SERVICE_UNAVAILABLE
    }
}
pub async fn configure(app: &App) -> anyhow::Result<()> {
    let mut commands = vec![
        json!({"command":"start","description":"Botni boshlash"}),
        json!({"command":"help","description":"Yordam"}),
    ];
    app.tg("setMyCommands", json!({"commands":commands}))
        .await?;
    commands.push(json!({"command":"admin","description":"🛠 Admin panel"}));
    for chat in &app.cfg.admins {
        let _ = app
            .tg(
                "setMyCommands",
                json!({"commands":commands,"scope":{"type":"chat","chat_id":chat}}),
            )
            .await;
    }
    app.tg("setWebhook",json!({"url":format!("{}{}",app.cfg.base,app.cfg.path),"secret_token":app.cfg.secret,"max_connections":app.cfg.connections,
        "allowed_updates":["message","callback_query","inline_query"],"drop_pending_updates":false})).await?;
    Ok(())
}
