use super::*;
use std::sync::atomic::Ordering;

// Measure from receipt through the durable queue to the local sendVideo
// response. Do not include status/source cleanup in the delivery time.
async fn latency(mut w: World, cached: bool) -> Result<()> {
    w.delay("sendMessage", 200);
    w.delay("editMessageText", 120);
    w.delay("sendVideo", if cached { 15 } else { 110 });
    let clip = video();
    let key = w.app.cache_key(&Source::parse(POST)?, &clip);
    w.app.metadata.put(POST.into(), vec![clip.clone()], 60);
    if cached {
        w.app.put_file(&key, "saved-video", "video", 600).await;
    }
    // Pair the two modes on one machine, database and HTTP connection.
    w.app.settings.put("requests_per_minute".into(), 100, 60);
    let mut samples = [Vec::new(), Vec::new()];
    for id in 1..=14 {
        let deferred = matches!(id % 4, 1 | 0);
        w.config().progress_delay = if deferred {
            Duration::from_millis(900)
        } else {
            Duration::ZERO
        };
        w.clear();
        if !cached {
            w.sql("DELETE FROM mediahub_telegram_file_cache").await?;
        }
        let mut update = message(USER, USER, POST);
        update["update_id"] = json!(id);
        update["message"]["message_id"] = json!(100 + id);
        let start = std::time::Instant::now();
        assert!(
            w.app
                .persist(id, "user:42".into(), Some(USER), update)
                .await?
        );
        assert!(w.app.process_update().await?);
        assert!(w.app.process_job().await?);
        let sent = w.one("sendVideo");
        assert_eq!(
            sent["video"],
            if cached { "saved-video" } else { &clip.url }
        );
        let end = w.tg.lock().unwrap().video_response.unwrap();
        samples[usize::from(deferred)].push(end.duration_since(start).as_millis());
        assert_eq!(w.calls("sendMessage").len(), usize::from(!deferred));
    }
    for (deferred, mut times) in samples.into_iter().enumerate() {
        times.sort_unstable();
        eprintln!(
            "loopback cached={cached} deferred={deferred} median_ms={} samples_ms={times:?}",
            times[times.len() / 2]
        );
    }
    Ok(())
}
db_cases! { latency;
    loopback_file_id_latency(true);
    loopback_url_latency(false);
}

async fn deferred_status(mut w: World, millis: u64, fail: bool, interrupted: bool) -> Result<()> {
    w.config().progress_delay = Duration::from_millis(25);
    w.app.metadata.put(POST.into(), vec![video()], 60);
    w.text(USER, POST).await?;
    assert!(w.calls("sendMessage").is_empty());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs WHERE status_message_id=0")
            .await?,
        1
    );
    if interrupted {
        w.sql("UPDATE mediahub_jobs SET status='interrupted'")
            .await?;
    }
    if fail {
        w.reject("sendVideo", 403);
    }
    w.delay("sendVideo", millis);
    assert!(w.app.process_job().await?);
    assert_eq!(w.calls("sendVideo").len(), usize::from(!interrupted));
    let notifications = w.calls("sendMessage");
    assert_eq!(
        notifications
            .iter()
            .filter(|v| v["chat_id"] == USER)
            .count(),
        1
    );
    assert_eq!(
        notifications
            .iter()
            .filter(|v| v["chat_id"] == ADMIN)
            .count(),
        usize::from(fail)
    );
    for method in ["deleteMessage", "editMessageText"] {
        assert!(
            w.calls(method)
                .iter()
                .all(|v| v["message_id"].as_i64().is_some_and(|id| id > 0))
        );
    }
    if fail || interrupted {
        assert!(w.calls("deleteMessage").is_empty());
    } else {
        assert_eq!(w.calls("deleteMessage").len(), 2);
    }
    Ok(())
}
db_cases! { deferred_status;
    slow_delivery_cleans_deferred_status(160,false,false);
    slow_failure_edits_deferred_status(160,true,false);
    interrupted_before_notice_warns_without_upload(0,false,true);
}

async fn cached_kind(w: World, kind: &str, method: &str) -> Result<()> {
    w.app.put_file("key", "first", kind, 600).await;
    w.app.put_file("key", "replacement", kind, 120).await;
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_telegram_file_cache")
            .await?,
        1
    );
    let fields = json!({"chat_id":USER,"caption":"Salom"});
    assert!(w.app.cached("key", 120, method, kind, &fields).await?);
    let sent = w.one(method);
    assert_eq!(sent[kind], "replacement");
    assert_eq!(sent["chat_id"], USER);
    assert_eq!(sent["caption"], "Salom");
    assert!(fields.get(kind).is_none());
    Ok(())
}
db_cases! { cached_kind;
    cached_video("video","sendVideo");
    cached_audio("audio","sendAudio");
    cached_document("document","sendDocument");
    cached_photo("photo","sendPhoto");
}

async fn rejection(w: World, code: u16) -> Result<()> {
    w.app.put_file("key", "cached", "video", 300).await;
    w.reject("sendVideo", code);
    let res = w
        .app
        .cached("key", 300, "sendVideo", "video", &json!({"chat_id":USER}))
        .await;
    assert_eq!(w.one("sendVideo")["video"], "cached");
    if code == 400 {
        assert!(!res?);
        assert_eq!(w.app.get_file("key", 300).await, None);
    } else {
        assert!(res.is_err());
        assert_eq!(w.app.get_file("key", 300).await.as_deref(), Some("cached"));
    }
    Ok(())
}
db_cases! { rejection;
    evict_invalid_file_id(400);
    preserve_on_forbidden(403);
    preserve_on_unavailable_bot(401);
    preserve_on_flood_limit(429);
    preserve_on_server_error(500);
}

async fn miss(w: World, write: u64, read: u64, update: &str) -> Result<()> {
    w.app.put_file("key", "cached", "video", write).await;
    if !update.is_empty() {
        w.sql(update).await?;
    }
    assert!(
        !w.app
            .cached("key", read, "sendVideo", "video", &json!({}))
            .await?
    );
    assert!(w.calls("sendVideo").is_empty());
    Ok(())
}
db_cases! { miss;
    disabled_cache_write(0,600,"");
    disabled_cache_read(600,0,"");
    short_caller_ttl(600,60,"UPDATE mediahub_telegram_file_cache SET updated_at=now()-interval '1 hour'");
    expired_story(600,600,"UPDATE mediahub_telegram_file_cache SET expires_at=now()-interval '5 minutes'");
}

async fn video_fields(
    mut w: World,
    chat: i64,
    audio: Option<bool>,
    music: bool,
    buttons: usize,
) -> Result<()> {
    w.config().music = music;
    let clip = Item {
        audible: audio,
        ..video()
    };
    let key = w.app.cache_key(&Source::parse(POST).unwrap(), &clip);
    w.app.metadata.put(POST.into(), vec![clip.clone()], 60);
    assert!(w.app.deliver(&Job { chat, ..job(USER) }).await);
    let sent = w.one("sendVideo");
    assert_eq!(sent["chat_id"], chat);
    assert_eq!(sent["video"], clip.url);
    assert_eq!(sent["supports_streaming"], true);
    assert_eq!(sent["width"], 720);
    assert_eq!(sent["height"], 1280);
    assert_eq!(sent["parse_mode"], "HTML");
    assert!(sent["caption"].as_str().unwrap().contains(POST));
    let count = sent["reply_markup"]["inline_keyboard"]
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(Value::as_array)
        .flatten()
        .count();
    assert_eq!(count, buttons);
    assert_eq!(
        w.app.get_file(&key, 3600).await.as_deref(),
        Some("saved-video")
    );
    assert_eq!(
        w.one("deleteMessage"),
        json!({"chat_id":chat,"message_id":11})
    );
    Ok(())
}
db_cases! { video_fields;
    private_audio_buttons(USER,Some(true),true,2);
    private_extract_only(USER,Some(true),false,1);
    silent_video(USER,Some(false),true,0);
    unknown_audio(USER,None,true,2);
    no_group_actions(-1001,Some(true),true,0);
}

async fn failed_send(w: World, code: Option<u16>) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    if let Some(code) = code {
        w.reject("sendVideo", code);
    } else {
        w.respond("sendVideo", json!({"ok":true}));
    }
    assert!(!w.app.deliver(&job(USER)).await);
    w.one("sendVideo");
    assert!(w.calls("deleteMessage").is_empty());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_telegram_file_cache")
            .await?,
        0
    );
    let updates = w.calls("editMessageText");
    assert_eq!(updates.last().unwrap()["message_id"], 11);
    assert!(
        !updates
            .iter()
            .any(|v| v.to_string().contains("private diagnostic"))
    );
    Ok(())
}
db_cases! { failed_send;
    ambiguous_missing_response(None);
    blocked_delivery(Some(403));
    rate_limited_delivery(Some(429));
    ambiguous_gateway_response(Some(502));
}

async fn carousel(w: World, fail_at: Option<usize>) -> Result<()> {
    let clips = (0..3)
        .map(|i| Item {
            identity: i.to_string(),
            url: format!("https://edge.cdninstagram.com/{i}.mp4"),
            ..video()
        })
        .collect();
    w.app.metadata.put(POST.into(), clips, 60);
    if let Some(i) = fail_at {
        for _ in 0..i {
            w.reply("sendVideo", json!({"video":{"file_id":"prior"}}));
        }
        w.reject("sendVideo", 500);
    }
    assert_eq!(w.app.deliver(&job(USER)).await, fail_at.is_none());
    let videos = w.calls("sendVideo");
    assert_eq!(videos.len(), fail_at.map_or(3, |i| i + 1));
    for (i, v) in videos.iter().enumerate() {
        assert_eq!(v["video"], format!("https://edge.cdninstagram.com/{i}.mp4"));
        assert!(
            v["caption"]
                .as_str()
                .unwrap()
                .ends_with(&format!(" • {}/3", i + 1))
        );
    }
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_telegram_file_cache")
            .await?,
        0
    );
    assert_eq!(
        w.calls("deleteMessage").len(),
        usize::from(fail_at.is_none())
    );
    Ok(())
}
db_cases! { carousel;
    ordered_carousel(None);
    first_item_rejection(Some(0));
    stop_after_partial_delivery(Some(1));
    last_item_unconfirmed(Some(2));
}

async fn reuse(mut w: World, enabled: bool) -> Result<()> {
    if !enabled {
        w.config().file_ttl = 0;
    }
    let clip = video();
    w.app.metadata.put(POST.into(), vec![clip.clone()], 60);
    let (a, b) = (job(USER), job(ADMIN));
    assert_eq!(
        tokio::join!(w.app.deliver(&a), w.app.deliver(&b)),
        (true, true)
    );
    let sends = w.calls("sendVideo");
    assert_eq!(sends.len(), 2);
    assert_ne!(sends[0]["chat_id"], sends[1]["chat_id"]);
    assert_eq!(sends[0]["video"], clip.url);
    assert_eq!(
        sends[1]["video"],
        if enabled { "saved-video" } else { &clip.url }
    );
    Ok(())
}
db_cases! { reuse;
    concurrent_users_share_file_id(true);
    disabled_cache_keeps_separate_sends(false);
}

async fn aliases(w: World) -> Result<()> {
    let clip = Item {
        identity: "B7".into(),
        ..video()
    };
    w.app.metadata.put(POST.into(), vec![clip.clone()], 60);
    let post = Source::post("p", "B7")?.link();
    let one = job(USER);
    let two = Job {
        source: post.clone(),
        ..job(ADMIN)
    };
    assert!(w.app.deliver(&one).await);
    assert!(w.app.deliver(&two).await);
    let sends = w.calls("sendVideo");
    assert_eq!(sends.len(), 2);
    assert_eq!(sends[0]["video"], clip.url);
    assert_eq!(sends[1]["video"], "saved-video");
    assert!(sends[1]["caption"].as_str().unwrap().contains(&post));
    Ok(())
}
db_cases! { aliases;
    same_public_video_reuses_id_across_post_and_reel_links();
}

async fn complete(w: World, can_delete: bool) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    w.app.enqueue(&job(USER), Some(91), 1).await?;
    if !can_delete {
        w.reject("deleteMessage", 400);
    }
    assert!(w.app.process_job().await?);
    assert!(!w.app.process_job().await?);
    let deletes = w.calls("deleteMessage");
    assert_eq!(deletes.len(), 2);
    assert_eq!(deletes[0]["message_id"], 11);
    assert_eq!(deletes[1]["message_id"], 91);
    if !can_delete {
        let done = w.calls("editMessageText").pop().unwrap();
        assert_eq!(done["text"], w.app.text("done").await);
        assert_eq!(done["message_id"], 11);
    }
    assert_eq!(w.app.job_count.load(Ordering::Relaxed), 0);
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    Ok(())
}
db_cases! { complete;
    delete_status_before_original(true);
    edit_status_when_delete_fails(false);
}
