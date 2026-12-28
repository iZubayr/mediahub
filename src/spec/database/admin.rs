use super::*;

fn pending(w: &World) -> Option<String> {
    w.app.pending.get(&format!("admin:{ADMIN}"))
}

async fn roundtrip_limit(w: World, key: &str, default: i32, value: i32, valid: bool) -> Result<()> {
    // Warm the cache so stale defaults or stale admin overrides are observable.
    assert_eq!(w.app.setting(key).await, default);
    w.admin(&format!("dolimit:{key}")).await?;
    assert_eq!(pending(&w), Some(format!("88|dolimit:{key}")));
    w.clear();
    w.text(ADMIN, &value.to_string()).await?;
    let saved: Option<(i32, i64)> = sqlx::query_as(
        "SELECT setting_value,updated_by FROM mediahub_runtime_settings WHERE setting_key=$1",
    )
    .bind(key)
    .fetch_optional(w.db())
    .await?;
    if valid {
        assert_eq!(saved, Some((value, ADMIN)));
        assert!(pending(&w).is_none());
        assert_eq!(w.app.setting(key).await, value);
        let panel = w.one("editMessageText");
        assert_eq!(panel["message_id"], 88);
        assert!(
            panel["text"]
                .as_str()
                .unwrap()
                .contains(&format!("— {value}\n"))
        );
        w.admin(&format!("resetlimit:{key}")).await?;
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_runtime_settings")
                .await?,
            0
        );
    } else {
        assert_eq!(saved, None);
        assert!(
            w.one("sendMessage")["text"]
                .as_str()
                .unwrap()
                .contains("/cancel")
        );
        assert!(pending(&w).is_some());
        w.text(ADMIN, &default.to_string()).await?;
        assert!(pending(&w).is_none());
    }
    assert_eq!(w.app.setting(key).await, default);
    Ok(())
}

async fn clamp_legacy(w: World, key: &str, max: i32) -> Result<()> {
    sqlx::query("INSERT INTO mediahub_runtime_settings(setting_key,setting_value,updated_by) VALUES ($1,2147483647,$2)")
        .bind(key).bind(ADMIN).execute(w.db()).await?;
    assert_eq!(w.app.setting(key).await, max);
    w.admin(&format!("editlimit:{key}")).await?;
    assert!(
        w.one("editMessageText")["text"]
            .as_str()
            .unwrap()
            .contains(&format!("— {max}\n"))
    );
    Ok(())
}

macro_rules! limit_contract {
    ($key:ident,$min:literal,$max:literal,$default:literal) => {
        mod $key {
            use super::*;
            db_cases! { roundtrip_limit;
                minimum(stringify!($key), $default, $min, true);
                maximum(stringify!($key), $default, $max, true);
                below_minimum(stringify!($key), $default, $min-1, false);
                above_maximum(stringify!($key), $default, $max+1, false);
            }
            db_cases! { clamp_legacy;
                clamps_old_database_value(stringify!($key), $max);
            }
        }
    };
}
limit_contract!(requests_per_minute, 1, 1000, 10);
limit_contract!(daily_download_limit, 1, 10000, 100);
limit_contract!(max_queue_size, 1, 100000, 500);
limit_contract!(music_requests_per_minute, 1, 10, 3);
limit_contract!(music_downloads_per_minute, 1, 30, 3);
limit_contract!(music_queue_size, 0, 100, 10);
limit_contract!(music_concurrency, 1, 5, 5);
limit_contract!(music_full_concurrency, 1, 5, 5);
limit_contract!(audio_concurrency, 1, 5, 5);

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn one_tap_changes_all_song_limits_and_keeps_per_user_quota() -> Result<()> {
    isolated(|w| async move {
        w.admin("limits").await?;
        let menu = w.one("editMessageText");
        assert_eq!(
            menu["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
            "admin:songs"
        );
        w.clear();
        w.admin("songs").await?;
        let panel = w.one("editMessageText");
        let buttons = panel["reply_markup"]["inline_keyboard"][0].as_array().unwrap();
        assert_eq!(buttons.len(), 5);
        for (i, item) in buttons.iter().enumerate() {
            assert_eq!(item["callback_data"], format!("admin:songs:{}", i + 1));
        }
        for n in [2, 1, 4, 3, 5] {
            w.clear();
            w.admin(&format!("songs:{n}")).await?;
            let panel = w.one("editMessageText");
            assert_eq!(panel["message_id"], 88);
            assert!(panel["text"].as_str().unwrap().contains(&format!("— {n}\n")));
            for key in ["music_concurrency", "music_full_concurrency", "audio_concurrency"] {
                assert_eq!(w.app.setting(key).await, n);
            }
            assert_eq!(w.app.setting("music_requests_per_minute").await, 3);
        }
        assert_eq!(w.count("SELECT count(*) FROM mediahub_runtime_settings WHERE setting_value=5 AND updated_by=43").await?, 3);
        Ok(())
    }).await
}

mod texts {
    use super::*;

    async fn edit(w: World, key: &str) -> Result<()> {
        let original = w.app.text(key).await;
        assert_ne!(original, key);
        let value = format!("✍️ Yangi matn {key}");
        w.admin(&format!("dotext:{key}")).await?;
        assert_eq!(pending(&w), Some(format!("88|dotext:{key}")));
        w.clear();
        w.text(ADMIN, &value).await?;
        assert!(pending(&w).is_none());
        let saved: (String, i64) =
            sqlx::query_as("SELECT text_value,updated_by FROM mediahub_texts WHERE text_key=$1")
                .bind(key)
                .fetch_one(w.db())
                .await?;
        assert_eq!(saved, (value.clone(), ADMIN));
        assert_eq!(w.app.text(key).await, value);
        let panel = w.one("editMessageText");
        assert_eq!(panel["message_id"], 88);
        assert!(panel["text"].as_str().unwrap().ends_with(&value));
        assert_eq!(
            panel["reply_markup"]["inline_keyboard"][1][0]["callback_data"],
            format!("admin:resettext:{key}")
        );
        assert!(w.calls("sendMessage").is_empty());
        w.admin(&format!("resettext:{key}")).await?;
        assert_eq!(w.app.text(key).await, original);
        assert_eq!(w.count("SELECT count(*) FROM mediahub_texts").await?, 0);
        Ok(())
    }
    db_cases! { edit;
        start("start");
        help("help");
        inline_help("inline_help");
        invalid_link("invalid_link");
        invalid_instagram_url("invalid_instagram_url");
        rate_limited("rate_limited");
        daily_limit_reached("daily_limit_reached");
        queued("queued");
        too_many_active("too_many_active");
        queue_full("queue_full");
        server_busy("server_busy");
        server_busy_enqueue("server_busy_enqueue");
        enqueue_uncertain("enqueue_uncertain");
        unexpected_error("unexpected_error");
        unexpected_download_error("unexpected_download_error");
        checking("checking");
        uploading("uploading");
        still_uploading("still_uploading");
        done("done");
        partial_carousel("partial_carousel");
        media_caption("media_caption");
        media_caption_link_text("media_caption_link_text");
        force_sub_prompt("force_sub_prompt");
        force_sub_confirmed("force_sub_confirmed");
        music_searching("music_searching");
        music_not_found("music_not_found");
        music_found("music_found");
        music_preparing("music_preparing");
        music_error("music_error");
        music_no_audio("music_no_audio");
        music_timeout("music_timeout");
        music_busy("music_busy");
        music_cancelled("music_cancelled");
        full_music_searching("full_music_searching");
        full_music_not_found("full_music_not_found");
        full_music_error("full_music_error");
        music_source_unavailable("music_source_unavailable");
        post_audio_preparing("post_audio_preparing");
        post_audio_error("post_audio_error");
        post_audio_busy("post_audio_busy");
        audio_cancelled("audio_cancelled");
    }
}

async fn stale(w: World, action: &str, date: i64, id: i64) -> Result<()> {
    w.sql("INSERT INTO mediahub_force_sub_channels(channel_id,chat_ref,added_by) VALUES (22,'@keep',43)").await?;
    let mut update = callback(ADMIN, ADMIN, &format!("admin:{action}"));
    update["callback_query"]["message"]["date"] = json!(date);
    update["callback_query"]["message"]["message_id"] = json!(id);
    w.app.handle(update).await?;
    assert_eq!(w.one("answerCallbackQuery")["callback_query_id"], "cb");
    assert!(w.calls("editMessageText").is_empty());
    assert!(w.calls("sendMessage").is_empty());
    assert!(pending(&w).is_none());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_force_sub_channels")
            .await?,
        1
    );
    Ok(())
}
db_cases! { stale;
    zero_song_limit("songs:0",1,88);
    excessive_song_limit("songs:6",1,88);
    invalid_song_limit("songs:5:1",1,88);
    deleted_song_panel("songs:3",0,88);
    deleted_text("dotext:deleted-key",1,88);
    deleted_limit("dolimit:deleted-key",1,88);
    unknown_edit_limit("editlimit:deleted-key",1,88);
    unknown_reset_text("resettext:deleted-key",1,88);
    malformed_channel_id("rmchannelid:--1",1,88);
    retired_watch_list("viewuser:9223372036854775808",1,88);
    inaccessible_message("rmchannelid:22",0,88);
    invalid_message_id("rmchannelid:22",1,0);
}

async fn navigate(w: World, input: &str) -> Result<()> {
    w.admin("broadcast").await?;
    assert_eq!(pending(&w).as_deref(), Some("88|broadcast"));
    w.text(ADMIN, input).await?;
    assert!(pending(&w).is_none());
    w.text(ADMIN, "Sinov").await?;
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_broadcasts").await?,
        0
    );
    Ok(())
}
db_cases! { navigate;
    cancel_explicitly("/cancel");
    exit_via_start("/start");
    exit_via_help("/help@Fixture");
    exit_via_stats("/stats");
    exit_via_channels("/channels");
    exit_via_home("/admin");
    exit_via_keyboard("🛠 Boshqaruv paneli");
    exit_via_legacy_keyboard("🛠 Admin panel");
}

async fn broadcast(w: World, errors: &[u16], sent: i32, failed: i32, blocked: bool) -> Result<()> {
    w.sql("INSERT INTO mediahub_users(user_id,is_blocked) VALUES(42,false),(40,true)")
        .await?;
    w.admin("broadcast").await?;
    for &code in errors {
        w.reject("sendMessage", code);
    }
    w.text(ADMIN, "Assalomu alaykum").await?;
    assert!(pending(&w).is_none());
    let row: (i32, i32, i32, bool) =
        sqlx::query_as("SELECT total,sent,failed,finished_at IS NOT NULL FROM mediahub_broadcasts")
            .fetch_one(w.db())
            .await?;
    assert_eq!(row, (2, sent, failed, true));
    let flag: bool = sqlx::query_scalar("SELECT is_blocked FROM mediahub_users WHERE user_id=42")
        .fetch_one(w.db())
        .await?;
    assert_eq!(flag, blocked);
    let seen = w.calls("sendMessage");
    assert!(seen.iter().all(|m| m["chat_id"] != 40));
    assert_eq!(
        seen.iter().filter(|m| m["chat_id"] == USER).count(),
        if errors.first() == Some(&429) { 2 } else { 1 }
    );
    let summary = seen.last().unwrap();
    assert_eq!(summary["chat_id"], ADMIN);
    assert_eq!(
        summary["text"],
        format!("Yuborildi — {sent}\nXato — {failed}")
    );
    Ok(())
}
db_cases! { broadcast;
    ignores_blocked_users(&[],2,0,false);
    records_new_block(&[403],1,1,true);
    retries_flood_limit(&[429],2,0,false);
    bounds_retry_count(&[429,429],1,1,false);
    transport_failure_preserves_user(&[500],1,1,false);
}

async fn isolated_prompt(w: World, user: i64, chat: i64, input: &str) -> Result<()> {
    w.admin("broadcast").await?;
    w.app.handle(message(user, chat, input)).await?;
    assert_eq!(pending(&w).as_deref(), Some("88|broadcast"));
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_broadcasts").await?,
        0
    );
    Ok(())
}
db_cases! { isolated_prompt;
    group_cannot_consume_broadcast(ADMIN,-1000,"Guruh");
    other_user_cannot_consume_broadcast(USER,USER,"Salom");
    other_bot_command_does_not_abort(ADMIN,ADMIN,"/start@other");
}

async fn guard(w: World, user: i64, chat: i64) -> Result<()> {
    w.app
        .handle(callback(user, chat, "admin:togglecaptionlink"))
        .await?;
    assert_eq!(w.one("answerCallbackQuery")["callback_query_id"], "cb");
    assert!(w.calls("editMessageText").is_empty());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_runtime_settings")
            .await?,
        0
    );
    Ok(())
}
db_cases! { guard;
    ordinary_callback(USER,USER);
    group_admin_callback(ADMIN,-1000);
}

async fn denied_song_change(w: World, user: i64, chat: i64) -> Result<()> {
    w.app.handle(callback(user, chat, "admin:songs:1")).await?;
    assert!(w.calls("editMessageText").is_empty());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_runtime_settings")
            .await?,
        0
    );
    assert_eq!(w.app.setting("music_concurrency").await, 5);
    Ok(())
}
db_cases! { denied_song_change;
    song_preset_rejects_non_admin(USER,USER);
    song_preset_rejects_admin_group(ADMIN,-1000);
}
async fn back(w: World, action: &str) -> Result<()> {
    w.admin(action).await?;
    assert!(pending(&w).is_some());
    w.admin("story").await?;
    assert!(pending(&w).is_none());
    let updates = w.calls("editMessageText");
    assert_eq!(updates.len(), 2);
    assert_eq!(updates[1]["message_id"], 88);
    assert_eq!(
        updates[1]["reply_markup"]["inline_keyboard"]
            .as_array()
            .unwrap()
            .len(),
        5
    );
    Ok(())
}
db_cases! { back;
    leave_channel_prompt("addchannel");
    leave_help_prompt("dotext:help");
}
