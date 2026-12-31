//! Link recovery through the private chat, regular admission and delivery.
use super::*;
use std::os::unix::fs::PermissionsExt;

fn failing_source(w: &mut World, error: &str) -> Result<()> {
    let script = w._dir.path().join("reject");
    std::fs::write(
        &script,
        format!("#!/bin/sh\necho call >> \"$0.count\"\necho \"{error}\" >&2\nexit 1\n"),
    )?;
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700))?;
    w.config().ytdlp = script.to_string_lossy().into_owned();
    Ok(())
}

async fn retry(mut w: World, case: &str) -> Result<()> {
    failing_source(&mut w, "HTTP Error 429: Too Many Requests")?;
    let mut j = job(USER);
    j.source = format!("{POST}?dmpr=c2FtcGxlMg==");
    j.status = 0;
    assert!(!w.app.deliver(&j).await);
    let original = w.one("sendMessage");
    let markup = &original["reply_markup"];
    let data = markup["inline_keyboard"][0][0]["callback_data"]
        .as_str()
        .unwrap();
    assert!(data.starts_with("retry:") && data.len() <= 64);
    assert!(!original.to_string().contains("dmpr"));
    w.clear();
    let mut tap = callback(USER, USER, data);
    tap["callback_query"]["message"]["reply_markup"] = markup.clone();
    match case {
        "other_user" => {
            tap["callback_query"]["from"]["id"] = json!(ADMIN);
            tap["callback_query"]["message"]["chat"]["id"] = json!(ADMIN);
        }
        "foreign_message" => tap["callback_query"]["message"]["from"]["id"] = json!(1),
        "no_keyboard" => tap["callback_query"]["message"]["reply_markup"] = Value::Null,
        "group" => tap["callback_query"]["message"]["chat"]["id"] = json!(-1),
        "expired" => tap["callback_query"]["message"]["date"] = json!(0),
        "valid" => {}
        _ => unreachable!(),
    }
    w.app.handle(tap.clone()).await?;
    w.app.handle(tap).await?;
    assert_eq!(w.calls("answerCallbackQuery").len(), 2);
    let expected = i64::from(case == "valid");
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs").await?,
        expected
    );
    assert_eq!(
        w.count("SELECT COALESCE(sum(count),0) FROM mediahub_rate_daily")
            .await?,
        expected
    );
    if expected == 1 {
        let source: String = sqlx::query_scalar("SELECT source_url FROM mediahub_jobs")
            .fetch_one(w.db())
            .await?;
        assert_eq!(source, POST);
        w.app.metadata.put(POST.into(), vec![video()], 60);
        assert!(w.app.process_job().await?);
        assert_eq!(w.one("sendVideo")["chat_id"], USER);
        assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    }
    Ok(())
}
db_cases! {retry;
    accepted_once_and_delivered("valid");
    only_original_user_can_retry("other_user");
    only_own_bot_message("foreign_message");
    must_match_real_button("no_keyboard");
    no_retry_in_group("group");
    inaccessible_message("expired");
}

async fn gate(mut w: World, group: bool) -> Result<()> {
    failing_source(&mut w, "This content isn't available to everyone")?;
    let mut j = job(USER);
    if group {
        j.chat = -1;
    }
    j.source = format!("{POST}?cnvx=c2FtcGxlMQ==");
    j.status = 0;
    assert!(!w.app.deliver(&j).await);
    let sent = w.one("sendMessage");
    assert!(!sent.to_string().contains("cnvx"));
    assert!(!sent.to_string().contains("callback_data"));
    if group {
        assert!(sent.get("reply_markup").is_none());
    } else {
        assert_eq!(sent["reply_markup"]["inline_keyboard"][0][0]["url"], POST);
    }
    assert!(w.calls("sendVideo").is_empty());
    assert!(!w.app.deliver(&j).await);
    assert_eq!(
        std::fs::read_to_string(w._dir.path().join("reject.count"))?,
        "call\n"
    );
    assert!(w.app.metadata.get(POST).is_none());
    Ok(())
}
db_cases! {gate;
    restricted_post_in_chat(false);
    restricted_post_in_group(true);
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn cooldown_preserves_retry_without_charging_or_rechecking_the_source() -> Result<()> {
    isolated(|mut w| async move {
        let script = w._dir.path().join("rate");
        std::fs::write(
            &script,
            r#"#!/bin/sh
printf 'R\000\000\000\000\000\000\000\000'
while read -r line; do
    echo call >> "$0.count"
    printf 'L\000\000\000\004\000\000\000\000\000\000\000\052'
done
"#,
        )?;
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700))?;
        let pool = crate::public_worker::Pool::checked(
            script.to_str().unwrap(),
            &tokio::process::Command::new("unused"),
            1,
            false,
        )
        .await?;
        Arc::get_mut(&mut w.app.0).unwrap().public_worker = pool;
        assert!(!w.app.deliver(&job(USER)).await);
        let sent = w.calls("editMessageText").pop().unwrap();
        assert!(sent["text"].as_str().unwrap().contains("soniyadan"));
        let markup = &sent["reply_markup"];
        let data = markup["inline_keyboard"][0][0]["callback_data"]
            .as_str()
            .unwrap();
        let mut tap = callback(USER, USER, data);
        tap["callback_query"]["message"]["reply_markup"] = markup.clone();
        w.clear();
        w.app.handle(tap).await?;
        assert!(
            w.one("answerCallbackQuery")["text"]
                .as_str()
                .unwrap()
                .contains("soniyadan")
        );
        assert_eq!(
            w.app.pending.get(&format!("{USER}:{data}")).as_deref(),
            Some(POST)
        );
        assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_rate_daily").await?,
            0
        );
        assert_eq!(
            std::fs::read_to_string(w._dir.path().join("rate.count"))?,
            "call\n"
        );
        // A still-authorized hit needs no new Instagram request.
        w.app.metadata.put(POST.into(), vec![video()], 60);
        assert!(w.app.deliver(&job(USER)).await);
        assert_eq!(w.one("sendVideo")["chat_id"], USER);
        Ok(())
    })
    .await
}
