//! Reproduce database interruptions with real transactions and a fake Telegram endpoint.
use super::*;

async fn temporary_failure(w: World, phase: &str) -> Result<()> {
    let (event, table) = match phase {
        "admission" => ("INSERT", "mediahub_jobs"),
        "finish" => ("DELETE", "mediahub_jobs"),
        _ => unreachable!(),
    };
    w.sql(&format!(
        "CREATE SEQUENCE fault_count;
         CREATE FUNCTION transient() RETURNS TRIGGER AS $$
         BEGIN
             IF nextval('fault_count')=1 THEN
                 RAISE EXCEPTION 'simulated transient rollback' USING ERRCODE='40001';
             END IF;
             IF TG_OP='DELETE' THEN RETURN OLD; END IF;
             RETURN NEW;
         END;
         $$ LANGUAGE plpgsql;
         CREATE TRIGGER first_fails BEFORE {event} ON {table}
         FOR EACH ROW EXECUTE FUNCTION transient();"
    ))
    .await?;
    w.app.metadata.put(POST.into(), vec![video()], 60);
    assert_eq!(w.app.enqueue(&job(USER), Some(91), 1).await?, "accepted");
    assert!(w.app.process_job().await?);
    assert_eq!(w.calls("sendVideo").len(), 1);
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    assert_eq!(w.count("SELECT last_value FROM fault_count").await?, 2);
    Ok(())
}
db_cases! { temporary_failure;
    transient_admission_is_retried_before_notifying_the_user("admission");
    transient_cleanup_never_replays_telegram("finish");
}

async fn lost(w: World, case: &str) -> Result<()> {
    let j = job(USER);
    w.app.metadata.put(POST.into(), vec![video()], 60);
    w.app.enqueue(&j, Some(91), 1).await?;
    let old = w.app.take_job().await?.unwrap();
    if case == "after_send" {
        assert!(w.app.deliver(&old).await);
        assert_eq!(w.calls("sendVideo").len(), 1);
    }
    w.sql("UPDATE mediahub_jobs SET claimed_at=now()-interval '1 hour'")
        .await?;
    w.app.clean().await?;
    if case == "stale" {
        let fresh = w.app.take_job().await?.unwrap();
        assert!(!w.app.deliver(&old).await);
        assert!(w.calls("sendVideo").is_empty());
        assert!(w.app.deliver(&fresh).await);
    } else {
        if case == "twice" {
            assert!(!w.app.take_job().await?.unwrap().interrupted);
            w.sql("UPDATE mediahub_jobs SET claimed_at=now()-interval '1 hour'")
                .await?;
            w.app.clean().await?;
        }
        assert!(w.app.process_job().await?);
        assert!(!w.app.process_job().await?);
    }
    assert_eq!(w.calls("sendVideo").len(), usize::from(case != "twice"));
    Ok(())
}
db_cases! { lost;
    stale_owner_cannot_send_after_another_worker_takes_over("stale");
    restore_a_claim_interrupted_before_any_telegram_send("before_send");
    never_replay_a_claim_after_a_possible_send("after_send");
    bound_the_number_of_pre_send_recoveries("twice");
}

async fn receipt(w: World, expire: bool) -> Result<()> {
    let j = job(USER);
    w.app.enqueue(&j, Some(91), 1).await?;
    sqlx::query("SELECT mediahub_finish_download($1,$2,true)")
        .bind(j.id)
        .bind(USER)
        .execute(w.db())
        .await?;
    if expire {
        w.sql("UPDATE mediahub_admissions SET accepted_at=now()-interval '1 hour'")
            .await?;
        w.app.clean().await?;
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_admissions").await?,
            0
        );
    } else {
        assert!(w.app.enqueue(&j, Some(91), 1).await.is_err());
        assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_source_messages")
                .await?,
            0
        );
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_admissions").await?,
            1
        );
    }
    Ok(())
}
db_cases! {receipt;
    a_lost_acknowledgment_cannot_enqueue_a_finished_id(false);
    erase_short_lived_admission_receipts(true);
}

async fn permanent_failure(w: World) -> Result<()> {
    w.sql("ALTER TABLE mediahub_jobs ADD CHECK(false)").await?;
    w.text(USER, POST).await?;
    let msgs = w
        .calls("sendMessage")
        .into_iter()
        .chain(w.calls("editMessageText"))
        .collect::<Vec<_>>();
    assert!(
        msgs.iter()
            .any(|v| v["text"].as_str().unwrap_or("").contains("vaqtincha band"))
    );
    assert!(msgs.iter().all(|v| {
        !v["text"]
            .as_str()
            .unwrap_or("")
            .contains("tasdiqlay olmadik")
    }));
    Ok(())
}
db_cases! {permanent_failure; explicit_rollback_is_not_reported_as_uncertain();}

async fn reconcile(w: World, stage: &str) -> Result<()> {
    let id = Uuid::new_v4();
    if stage == "finished" {
        sqlx::query("INSERT INTO mediahub_admissions(job_id) VALUES ($1)")
            .bind(id)
            .execute(w.db())
            .await?;
    }
    let attempts = std::sync::atomic::AtomicUsize::new(0);
    let outcome = w
        .app
        .reconcile_admission(id, || async {
            attempts.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            if stage == "lost" {
                return Err(sqlx::Error::PoolTimedOut);
            }
            if stage == "race" || stage == "collision" {
                sqlx::query("INSERT INTO mediahub_admissions(job_id) VALUES ($1)")
                    .bind(id)
                    .execute(w.db())
                    .await?;
                if stage == "collision" {
                    sqlx::query("INSERT INTO mediahub_admissions(job_id) VALUES ($1)")
                        .bind(id)
                        .execute(w.db())
                        .await?;
                }
            }
            Ok("queue_full".to_owned())
        })
        .await;
    if stage == "lost" {
        assert_eq!(
            super::super::admission_notice(&outcome.unwrap_err()),
            "enqueue_uncertain"
        );
        assert_eq!(attempts.into_inner(), 3);
    } else {
        assert_eq!(
            outcome?,
            if stage == "full" {
                "queue_full"
            } else {
                "accepted"
            }
        );
        assert_eq!(attempts.into_inner(), usize::from(stage != "finished"));
    }
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    Ok(())
}
db_cases! { reconcile;
    do_not_reenqueue_when_receipt_outlives_job("finished");
    original_commit_beats_capacity_rejection_on_retry("race");
    original_commit_beats_uniqueness_error_on_retry("collision");
    no_receipt_and_verified_full_keeps_rejection("full");
    unknown_initial_outcome_stays_unknown_if_retry_cannot_acquire_connection("lost");
}

async fn outdated(w: World) -> Result<()> {
    let mut j = job(USER);
    j.status = 0;
    j.source = "invalid".into();
    w.app.enqueue(&j, Some(91), 1).await?;
    let stale = w.app.take_job().await?.unwrap();
    w.sql("UPDATE mediahub_jobs SET claimed_at=now()-interval '1 hour'")
        .await?;
    w.app.clean().await?;
    let current = w.app.take_job().await?.unwrap();
    assert_eq!(w.app.finish_owned(&stale, true).await?, None);
    assert!(!w.app.deliver(&stale).await);
    assert!(w.calls("sendMessage").is_empty());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs WHERE NOT send_started")
            .await?,
        1
    );
    assert!(!w.app.deliver(&current).await);
    assert_eq!(w.calls("sendMessage").len(), 1);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs WHERE send_started")
            .await?,
        1
    );
    Ok(())
}
db_cases! {outdated;
    stale_failure_cannot_notify_or_finish_reclaimed_job();
}

async fn batch_notice(mut w: World, fail: bool) -> Result<()> {
    w.config().progress_delay = if fail {
        Duration::ZERO
    } else {
        Duration::from_millis(400)
    };
    if fail {
        w.reject("sendMessage", 403);
    }
    let links = [
        POST,
        "https://www.instagram.com/reel/AC/",
        "https://www.instagram.com/reel/AB/",
    ];
    for link in links {
        w.app.metadata.put(link.into(), vec![video()], 60);
    }
    w.text(USER, &links.join(" ")).await?;
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 3);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs WHERE status_message_id=0")
            .await?,
        if fail { 1 } else { 3 }
    );
    if !fail {
        assert!(w.calls("sendMessage").is_empty());
    }
    for _ in 0..3 {
        assert!(w.app.process_job().await?);
    }
    assert_eq!(w.calls("sendVideo").len(), 3);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    Ok(())
}
db_cases! { batch_notice;
    defer_progress_for_all_reels_in_the_same_message(false);
    a_failed_progress_notice_cannot_drop_the_rest_of_the_batch(true);
}
