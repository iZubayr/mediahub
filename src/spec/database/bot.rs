use super::*;
use futures_util::future::try_join_all;

async fn quota(
    w: World,
    minute: i32,
    daily: i32,
    batch: i32,
    n: usize,
    allowed: usize,
    reason: &str,
) -> Result<()> {
    w.app.settings.put("requests_per_minute".into(), minute, 60);
    w.app.settings.put("daily_download_limit".into(), daily, 60);
    // If real time crossed a minute boundary, repeat within a single bucket with a fresh user.
    for user in [USER, 99] {
        let bucket = now() / 60;
        let results = try_join_all((0..n).map(|_| w.app.rate(user, batch))).await?;
        if bucket != now() / 60 {
            continue;
        }
        assert_eq!(results.iter().filter(|r| r.is_none()).count(), allowed);
        assert!(results.iter().flatten().all(|&r| r == reason));
        let spent: i64 = sqlx::query_scalar(
            "SELECT COALESCE(sum(count),0) FROM mediahub_rate_daily WHERE user_id=$1",
        )
        .bind(user)
        .fetch_one(w.db())
        .await?;
        assert_eq!(spent, batch as i64 * allowed as i64);
        let requests: i64 =
            sqlx::query_scalar("SELECT count::bigint FROM mediahub_rate_minute WHERE user_id=$1")
                .bind(user)
                .fetch_one(w.db())
                .await?;
        assert_eq!(requests, n as i64);
        return Ok(());
    }
    anyhow::bail!("could not exercise a single rate window")
}
db_cases! { quota;
    fifteen_links_one_message(1,15,15,1,1,"");
    no_daily_charge_for_minute_overflow(2,100,4,8,2,"rate_limited");
    parallel_batches_cannot_overdraw(10,7,3,8,2,"daily_limit_reached");
    oversized_first_batch(10,3,4,1,0,"daily_limit_reached");
    exhausted_exactly(10,6,2,4,3,"daily_limit_reached");
}

async fn submit(
    mut w: World,
    input: &str,
    caption: bool,
    accept_story: bool,
    n: i64,
    track: bool,
) -> Result<()> {
    if !accept_story {
        w.config().provider = "disabled".into();
    }
    let mut update = message(USER, USER, input);
    if caption {
        update["message"]["text"] = Value::Null;
        update["message"]["caption"] = json!(input);
    }
    w.app.handle(update).await?;
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, n);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs WHERE source_message_id=91")
            .await?,
        if track { n } else { 0 }
    );
    assert_eq!(
        w.count("SELECT COALESCE(sum(remaining),0) FROM mediahub_source_messages")
            .await?,
        if track { n } else { 0 }
    );
    assert_eq!(
        w.count("SELECT COALESCE(sum(count),0) FROM mediahub_rate_daily")
            .await?,
        n
    );
    assert_eq!(
        w.count("SELECT COALESCE(sum(count),0) FROM mediahub_rate_minute")
            .await?,
        i64::from(n > 0)
    );
    assert!(w.calls("deleteMessage").is_empty());
    if n == 0 {
        assert_eq!(w.one("sendMessage")["chat_id"], USER);
    }
    Ok(())
}
db_cases! { submit;
    plain_text("Salom",false,true,0,false);
    caption_link(POST,true,true,1,true);
    distinct_links("https://instagram.com/p/AA/ https://instagram.com/p/BB/",false,true,2,true);
    deduplicate_aliases("https://instagram.com/reel/B7/?a=1 https://instagr.am/reels/B7",false,true,1,true);
    mixed_input_preserved("https://instagram.com/p/AA https://bad.example",false,true,1,false);
    disabled_story("https://instagram.com/stories/user/123/",false,false,0,false);
    enabled_story("https://instagram.com/stories/user/123/",false,true,1,true);
}

async fn keyboard(w: World, user: i64, chat: i64, admin: bool) -> Result<()> {
    w.app.handle(message(user, chat, "/start@fixture")).await?;
    let body = w.one("sendMessage");
    assert_eq!(body["chat_id"], chat);
    assert_eq!(body["text"], w.app.text("start").await);
    if admin {
        assert_eq!(body["reply_markup"]["is_persistent"], true);
        assert_eq!(
            body["reply_markup"]["keyboard"][0][0]["text"],
            "🛠 Boshqaruv paneli"
        );
    } else {
        assert!(body.get("reply_markup").is_none());
    }
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_users").await?,
        i64::from(user == chat)
    );
    Ok(())
}
db_cases! { keyboard;
    admin_private_keyboard(ADMIN,ADMIN,true);
    group_has_no_admin_keyboard(ADMIN,-10000,false);
    ordinary_start(USER,USER,false);
}

async fn help(w: World, custom: bool) -> Result<()> {
    if custom {
        w.admin("dotext:help").await?;
        w.text(ADMIN, "{requests_per_minute} / {daily_download_limit}")
            .await?;
        w.clear();
    }
    w.app.settings.put("requests_per_minute".into(), 37, 60);
    w.app.settings.put("daily_download_limit".into(), 143, 60);
    w.text(USER, "/help").await?;
    let body = w.one("sendMessage");
    let msg = body["text"].as_str().unwrap();
    assert!(msg.contains("37") && msg.contains("143"));
    assert!(!msg.contains('{'));
    if custom {
        assert_eq!(msg, "37 / 143");
    } else {
        assert!(msg.contains("storis"));
    }
    Ok(())
}
db_cases! { help;
    runtime_help_limits(false);
    help_replaces_legacy_story_suffix(true);
}

async fn caption(w: World, toggles: usize) -> Result<()> {
    w.sql("INSERT INTO mediahub_texts(text_key,text_value) VALUES ('media_caption','<matn>&'),('media_caption_link_text','A & B')").await?;
    let src = Source::parse(POST).unwrap();
    assert!(w.app.caption(&src).await.contains(POST));
    for _ in 0..toggles {
        w.admin("togglecaptionlink").await?;
    }
    let text = w.app.caption(&src).await;
    if toggles == 1 {
        assert_eq!(text, "&lt;matn&gt;&amp;");
    } else {
        assert_eq!(
            text,
            format!("<a href=\"{POST}\">A &amp; B</a>\n&lt;matn&gt;&amp;")
        );
    }
    Ok(())
}
db_cases! { caption;
    escape_custom_caption(0);
    hide_caption_link_immediately(1);
    restore_caption_link_immediately(2);
}
