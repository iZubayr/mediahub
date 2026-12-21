use super::*;
use crate::db::route;
use futures_util::future::try_join_all;
use std::sync::atomic::Ordering;

async fn store(w: &World, id: i64, user: i64) -> Result<bool> {
    w.app
        .persist(
            id,
            format!("chat:{user}"),
            Some(user),
            message(user, user, "/start"),
        )
        .await
}

async fn roundtrip(w: World, update: Value, key: &str, chat: Option<i64>) -> Result<()> {
    let (actual_key, actual_chat) = route(&update).unwrap();
    assert_eq!(actual_key, key);
    assert_eq!(actual_chat, chat);
    assert!(
        w.app
            .persist(7, actual_key, actual_chat, update.clone())
            .await?
    );
    assert_eq!(w.app.take_update().await?, Some((7, Some(update), chat)));
    assert!(w.app.take_update().await?.is_none());
    Ok(())
}
db_cases! { roundtrip;
    preview_with_optional_fields(json!({"message":{"chat":{"id":42},"text":"✨","link_preview_options":{"is_disabled":false,"show_above_text":true,"url":POST}}}),"chat:42",Some(USER));
    group_callback(callback(USER,-17,"force_sub_check"),"chat:-17",Some(-17));
    inline_no_chat(json!({"inline_query":{"from":{"id":42},"query":POST,"offset":""}}),"user:42",None);
    inline_callback(json!({"callback_query":{"from":{"id":42},"data":"a","inline_message_id":"i"}}),"user:42",None);
    member_update(json!({"my_chat_member":{"from":{"id":42},"new_chat_member":{"status":"left"}}}),"user:42",None);
}

async fn capacity(mut w: World, same_id: bool, cap: i64, expected: usize) -> Result<()> {
    w.config().pending = cap;
    let rows =
        try_join_all((1..=8).map(|n| store(&w, if same_id { 10 } else { n }, USER + n))).await?;
    assert_eq!(
        rows.iter().filter(|&&v| v).count(),
        if same_id { 8 } else { expected }
    );
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_webhook_updates")
            .await?,
        expected as i64
    );
    Ok(())
}
db_cases! { capacity;
    concurrent_duplicate(true,1,1);
    concurrent_last_slot(false,1,1);
    concurrent_burst(false,3,3);
    exact_capacity(false,8,8);
}

async fn duplicate(mut w: World, status: &str) -> Result<()> {
    w.config().pending = 1;
    assert!(store(&w, 1, USER).await?);
    tokio::time::timeout(Duration::from_secs(1), w.app.inbox.notified()).await?;
    match status {
        "processing" => {
            w.app.take_update().await?;
        }
        "done" => {
            assert!(w.app.process_update().await?);
        }
        _ => {}
    }
    assert!(store(&w, 1, ADMIN).await?);
    let row: (String, i64, Option<Value>) = sqlx::query_as(
        "SELECT status,chat_id,payload FROM mediahub_webhook_updates WHERE update_id=1",
    )
    .fetch_one(w.db())
    .await?;
    assert_eq!(
        row,
        (
            status.to_string(),
            USER,
            (status != "done").then(|| message(USER, USER, "/start"))
        )
    );
    assert_eq!(store(&w, 2, ADMIN).await?, status == "done");
    if status == "queued" {
        tokio::time::timeout(Duration::from_secs(1), w.app.inbox.notified()).await?;
    }
    Ok(())
}
db_cases! { duplicate;
    queued_duplicate_wakes_worker("queued");
    processing_occupies_slot("processing");
    completed_payload_stays_erased("done");
}

async fn ordering(w: World, second: i64, other_worker: bool) -> Result<()> {
    store(&w, 9, second).await?;
    store(&w, 1, USER).await?;
    let mut ids = if other_worker {
        let (a, b) = tokio::try_join!(w.app.take_update(), w.app.take_update())?;
        [a, b]
    } else {
        let first = w.app.take_update().await?;
        assert_eq!(first.as_ref().unwrap().0, 1);
        [first, w.app.take_update().await?]
    }
    .into_iter()
    .flatten()
    .map(|v| v.0)
    .collect::<Vec<_>>();
    ids.sort();
    assert_eq!(ids, if second == USER { vec![1] } else { vec![1, 9] });
    Ok(())
}
db_cases! { ordering;
    same_chat_in_update_order(USER,false);
    different_chat_bypasses_busy_chat(ADMIN,false);
    parallel_single_chat(USER,true);
    parallel_independent_chats(ADMIN,true);
}

async fn process(w: World, code: Option<u16>) -> Result<()> {
    if let Some(code) = code {
        w.reject("sendMessage", code);
    }
    assert!(!w.app.process_update().await?);
    store(&w, 3, USER).await?;
    assert!(w.app.process_update().await?);
    let row: (String, bool, bool) = sqlx::query_as(
        "SELECT status,payload IS NULL,finished_at IS NOT NULL FROM mediahub_webhook_updates",
    )
    .fetch_one(w.db())
    .await?;
    assert_eq!(
        row,
        (
            (if code.is_some() { "failed" } else { "done" }).into(),
            true,
            true
        )
    );
    assert_eq!(w.app.update_count.load(Ordering::Relaxed), 0);
    assert!(store(&w, 3, USER).await?);
    assert!(!w.app.process_update().await?);
    let sends = w.calls("sendMessage");
    assert_eq!(sends.iter().filter(|v| v["chat_id"] == USER).count(), 1);
    assert!(
        !sends
            .iter()
            .any(|v| v.to_string().contains("private diagnostic"))
    );
    Ok(())
}
db_cases! { process;
    clears_finished_payload(None);
    no_replay_on_block(Some(403));
    no_replay_on_flood_limit(Some(429));
    no_replay_on_server_error(Some(502));
}

async fn recovery(w: World, stale: bool, own: bool, chat: Option<i64>) -> Result<()> {
    w.app
        .persist(3, "held".into(), chat, message(USER, USER, "/start"))
        .await?;
    w.app.take_update().await?.unwrap();
    if !own {
        w.sql("UPDATE mediahub_webhook_updates SET bot_id=9000")
            .await?;
    }
    if stale {
        w.sql("UPDATE mediahub_webhook_updates SET claimed_at=now()-interval '30 days'")
            .await?;
    }
    w.app.clean().await?;
    let expected = stale && own;
    let row: (String, bool, bool) = sqlx::query_as(
        "SELECT status, payload IS NULL,claimed_at IS NULL FROM mediahub_webhook_updates",
    )
    .fetch_one(w.db())
    .await?;
    assert_eq!(
        row,
        (
            (if expected {
                "interrupted"
            } else {
                "processing"
            })
            .into(),
            expected,
            expected
        )
    );
    assert_eq!(w.app.process_update().await?, expected);
    if expected && chat.is_some() {
        let msg = w.one("sendMessage");
        assert_eq!(msg["chat_id"], USER);
        assert!(msg["text"].as_str().unwrap().contains("qayta"));
    } else {
        assert!(w.calls("sendMessage").is_empty());
    }
    Ok(())
}
db_cases! { recovery;
    restart_notice_does_not_replay(true,true,Some(USER));
    no_notice_for_inline(true,true,None);
    foreign_bot_untouched(true,false,Some(USER));
    current_lease_untouched(false,true,Some(USER));
}
