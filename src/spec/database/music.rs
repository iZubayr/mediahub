//! Exercise a real private-chat callback, PostgreSQL and the local Telegram API.
use super::*;
use crate::state::hash;
use std::time::Instant;

fn request(user: i64) -> Value {
    let data = "music:find:reel:B7:0";
    let mut update = callback(user, user, data);
    update["callback_query"]["message"]["reply_markup"] =
        crate::audio::buttons(&Source::parse(POST).unwrap(), 0, true);
    update
}

async fn seed(w: &World) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    let track = json!({"title":"Fixture", "artist":"Test", "id":"42"});
    let key = hash(format!("audio:v3:7878:{POST}:0:true"));
    sqlx::query(
        "INSERT INTO mediahub_audio_result_cache(cache_key,payload,expires_at)
                  VALUES($1,$2,now()+interval '1 hour')",
    )
    .bind(key)
    .bind(&track)
    .execute(w.db())
    .await?;
    let key = hash(format!("song:v1:7878:false:{}", track["id"]));
    w.app.put_file(&key, "confirmed", "audio", 3600).await;
    // A fresh authorized file always wins even during a provider cooldown.
    w.app
        .denied_songs
        .put(key, crate::media::Problem::YoutubeSignIn, 180);
    Ok(())
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn five_deliveries_waiters_and_a_responsive_admin() -> Result<()> {
    isolated(|w| async move {
        seed(&w).await?;
        let base = server(crate::web::router(w.app.clone())).await;
        let health = || async {
            w.app
                .http
                .get(format!("{base}/health"))
                .send()
                .await?
                .json::<Value>()
                .await
        };
        let initial = health().await?;
        assert_eq!(initial["update_worker_slots"]["capacity"], 8);
        assert_eq!(initial["music_slots"]["capacity"], 5);
        let pause = Arc::new(Semaphore::new(0));
        w.tg.lock().unwrap().audio_pause = Some(pause.clone());
        let mut jobs = tokio::task::JoinSet::new();
        for n in 1..=8 {
            let user = 200 + n;
            let mut update = request(user);
            update["update_id"] = json!(n);
            assert!(
                w.app
                    .persist(n, format!("chat:{user}"), Some(user), update)
                    .await?
            );
            if n < 8 {
                let app = w.app.clone();
                jobs.spawn(async move { app.process_update().await });
            }
        }
        tokio::time::timeout(Duration::from_secs(10), async {
            loop {
                if w.tg.lock().unwrap().audio_started >= 5 && w.app.audio.usage() == (5, 2) {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await?;
        let busy = health().await?;
        assert_eq!(busy["music_slots"]["active"], 5);
        assert_eq!(busy["music_slots"]["waiting"], 2);
        assert_eq!(w.tg.lock().unwrap().audio_started, 5);
        let update = callback(ADMIN, ADMIN, "admin:songs:2");
        assert!(
            w.app
                .persist(9, format!("chat:{ADMIN}"), Some(ADMIN), update)
                .await?
        );
        assert!(tokio::time::timeout(Duration::from_secs(3), w.app.process_update()).await??);
        assert_eq!(health().await?["music_slots"]["capacity"], 2);
        assert_eq!(w.tg.lock().unwrap().audio_started, 5);
        pause.add_permits(3);
        for _ in 0..3 {
            assert!(jobs.join_next().await.unwrap()??);
        }
        assert_eq!(w.tg.lock().unwrap().audio_started, 5);
        assert_eq!(w.app.audio.usage(), (2, 2));
        w.admin("songs:5").await?;
        pause.add_permits(5);
        while let Some(done) = jobs.join_next().await {
            assert!(done??);
        }
        assert!(w.app.process_update().await?);
        assert!(!w.app.process_update().await?);
        let mut chats: Vec<_> = w
            .calls("sendAudio")
            .iter()
            .map(|m| m["chat_id"].as_i64().unwrap())
            .collect();
        chats.sort_unstable();
        assert_eq!(chats, (201..=208).collect::<Vec<_>>());
        assert_eq!(w.app.audio.usage(), (0, 0));
        Ok(())
    })
    .await
}

async fn alias(w: World, case: &str) -> Result<()> {
    seed(&w).await?;
    let post = Source::post("p", "B7")?;
    let mut clip = Item {
        identity: "B7".into(),
        ..video()
    };
    let mut others = vec![];
    match case {
        "same" => {}
        "unknown" => clip.identity = String::new(),
        "different" => clip.identity = "different".into(),
        "album" => others.push(video()),
        _ => unreachable!(),
    }
    let mut items = vec![clip];
    items.extend(others);
    w.app.metadata.put(post.link(), items, 60);
    let mut update = request(USER);
    update["callback_query"]["data"] = json!("music:find:p:B7:0");
    update["callback_query"]["message"]["reply_markup"] = crate::audio::buttons(&post, 0, true);
    w.app.handle(update).await?;
    if case == "same" {
        assert_eq!(w.one("sendAudio")["audio"], "confirmed");
    } else {
        assert!(w.calls("sendAudio").is_empty());
    }
    Ok(())
}
db_cases! { alias;
    matched_public_post_can_use_reel_music("same");
    unknown_identity_cannot_use_reel_music("unknown");
    unrelated_video_cannot_use_reel_music("different");
    album_cannot_use_reel_music("album");
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn loopback_music_cache_latency() -> Result<()> {
    isolated(|w| async move {
        seed(&w).await?;
        w.delay("answerCallbackQuery", 60);
        w.delay("sendMessage", 200);
        w.delay("editMessageText", 120);
        w.delay("sendAudio", 15);
        let mut times = Vec::new();
        let mut progress = 0;
        for id in 1..=7 {
            let user = USER + 100 + id;
            let mut update = request(user);
            update["update_id"] = json!(id);
            w.clear();
            let start = Instant::now();
            assert!(
                w.app
                    .persist(id, format!("user:{user}"), Some(user), update)
                    .await?
            );
            assert!(w.app.process_update().await?);
            let sent = w.one("sendAudio");
            assert_eq!(sent["audio"], "confirmed");
            assert_eq!(sent["chat_id"], user);
            assert_eq!(w.calls("answerCallbackQuery").len(), 1);
            let end = w.tg.lock().unwrap().audio_response.unwrap();
            times.push(end.duration_since(start).as_millis());
            progress += w.calls("sendMessage").len() + w.calls("editMessageText").len();
        }
        times.sort_unstable();
        eprintln!(
            "loopback music cached median_ms={} samples_ms={times:?} progress={progress}",
            times[3]
        );
        assert_eq!(
            progress, 0,
            "fast results should skip intermediate messages"
        );
        Ok(())
    })
    .await
}

async fn status(mut w: World, case: &str) -> Result<()> {
    seed(&w).await?;
    w.config().progress_delay = Duration::ZERO;
    if case == "reject" {
        w.reject("sendMessage", 400);
    } else if case == "slow" {
        w.delay("sendMessage", 250);
    }
    if case == "ambiguous" {
        w.reject("sendAudio", 502);
    }
    w.app.handle(request(USER)).await?;
    assert_eq!(w.one("sendAudio")["audio"], "confirmed");
    let calls = &w.tg.lock().unwrap().sent;
    let index = |method: &str| calls.iter().position(|(name, _)| name == method).unwrap();
    if case == "slow" {
        assert!(index("sendAudio") < index("sendMessage"));
    }
    if case == "reject" {
        assert!(
            !calls
                .iter()
                .any(|(m, _)| m == "deleteMessage" || m == "editMessageText")
        );
    } else {
        assert!(index("sendMessage") < index("deleteMessage"));
        assert!(index("sendAudio") < index("deleteMessage"));
    }
    if case == "ambiguous" {
        assert_eq!(calls.iter().filter(|(m, _)| m == "sendMessage").count(), 2);
    }
    Ok(())
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn slow_callback_answer_does_not_hold_cached_audio() -> Result<()> {
    isolated(|w| async move {
        seed(&w).await?;
        w.delay("answerCallbackQuery", 350);
        w.app.handle(request(USER)).await?;
        assert_eq!(w.one("sendAudio")["audio"], "confirmed");
        assert_eq!(w.one("answerCallbackQuery")["callback_query_id"], "cb");
        let log = w.tg.lock().unwrap();
        assert_eq!(log.sent[0].0, "sendAudio");
        Ok(())
    })
    .await
}
db_cases! { status;
    failed_status_does_not_cancel_audio("reject");
    in_flight_status_is_collected_after_audio("slow");
    ambiguous_audio_is_not_sent_twice("ambiguous");
}

async fn access(mut w: World, case: &str) -> Result<()> {
    seed(&w).await?;
    let mut update = request(USER);
    match case {
        "missing" => w.app.metadata.remove(POST),
        "muted" => w.app.metadata.put(
            POST.into(),
            vec![Item {
                audible: Some(false),
                ..video()
            }],
            60,
        ),
        "disabled" => w.config().music = false,
        "untrusted" => update["callback_query"]["message"]["from"]["id"] = json!(1),
        "button" => update["callback_query"]["message"]["reply_markup"] = Value::Null,
        "group" => update["callback_query"]["message"]["chat"]["id"] = json!(-1),
        "name" => w.config().full = false,
        _ => unreachable!(),
    }
    w.app.handle(update).await?;
    assert!(w.calls("sendAudio").is_empty());
    assert_eq!(w.calls("answerCallbackQuery").len(), 1);
    if case == "name" {
        assert!(
            w.one("sendMessage")["text"]
                .as_str()
                .unwrap()
                .contains("Fixture")
        );
    } else if matches!(case, "missing" | "muted") {
        assert!(
            !w.one("sendMessage")["text"]
                .as_str()
                .unwrap()
                .contains("Fixture")
        );
    } else {
        assert!(w.calls("sendMessage").is_empty());
    }
    Ok(())
}
db_cases! { access;
    result_cache_cannot_grant_post_access("missing");
    result_cache_cannot_restore_a_muted_video("muted");
    disabled_music_does_not_send_cached_audio("disabled");
    music_callback_must_belong_to_the_bot("untrusted");
    music_callback_must_be_on_the_keyboard("button");
    group_callback_cannot_receive_private_audio("group");
    recognition_only_returns_the_name("name");
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn cached_music_respects_subscription_check() -> Result<()> {
    isolated(|w| async move {
        seed(&w).await?;
        w.sql("INSERT INTO mediahub_force_sub_channels(chat_ref,added_by) VALUES ('@news',43)")
            .await?;
        w.reply("getChatMember", json!({"status":"left"}));
        w.app.handle(request(USER)).await?;
        assert_eq!(w.one("getChatMember")["user_id"], USER);
        assert_eq!(w.calls("answerCallbackQuery").len(), 1);
        assert!(w.calls("sendAudio").is_empty());
        assert!(!w.one("sendMessage").to_string().contains("Fixture"));
        Ok(())
    })
    .await
}

async fn rejected_id(w: World, code: u16) -> Result<()> {
    seed(&w).await?;
    let key = hash(format!("song:v1:7878:false:{}", json!("42")));
    w.app.denied_songs.remove(&key);
    w.reject("sendAudio", code);
    w.app.handle(request(USER)).await?;
    assert_eq!(w.one("sendAudio")["audio"], "confirmed");
    let still_cached = w
        .count("SELECT count(*) FROM mediahub_telegram_file_cache WHERE file_id='confirmed'")
        .await?;
    assert_eq!(still_cached, i64::from(code != 400));
    let response = w.one("sendMessage");
    assert!(response.get("reply_markup").is_none());
    assert!(
        !response
            .to_string()
            .to_ascii_lowercase()
            .contains("youtube")
    );
    assert!(response["text"].as_str().unwrap().contains("MP3"));
    assert!(
        w.one("sendMessage")["text"]
            .as_str()
            .unwrap()
            .contains("Fixture")
    );
    Ok(())
}
db_cases! { rejected_id;
    expired_music_file_falls_back_to_name_when_downloader_is_missing(400);
    ambiguous_music_response_does_not_evict_the_file(502);
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn song_button_never_substitutes_a_listen_link_for_an_unavailable_mp3() -> Result<()> {
    isolated(|w| async move {
        seed(&w).await?;
        w.sql("DELETE FROM mediahub_telegram_file_cache").await?;
        w.sql(
            "INSERT INTO mediahub_texts(text_key,text_value) VALUES
            ('music_source_unavailable','YouTube. Pastdagi havola orqali oching.'),
            ('music_found','<a href=\"https://youtu.be/fixture\">{title}</a>')",
        )
        .await?;
        w.app.handle(request(USER)).await?;
        assert!(w.calls("sendAudio").is_empty());
        let reply = w.one("sendMessage");
        assert!(reply.get("reply_markup").is_none());
        let text = reply["text"].as_str().unwrap();
        assert!(text.contains("Fixture") && text.contains("MP3"));
        assert!(!text.contains("havola") && !text.to_ascii_lowercase().contains("youtube"));
        assert!(!text.contains("http"));
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_texts WHERE text_value LIKE '%havola%'")
                .await?,
            1
        );
        Ok(())
    })
    .await
}
