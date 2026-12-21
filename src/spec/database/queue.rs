use super::*;
use futures_util::future::try_join_all;

type Limits = (Option<i32>, Option<i32>);
type Outcome = (String, Option<i64>);

async fn admit(
    w: &World,
    j: &Job,
    limits: Limits,
    immediate: bool,
    links: Option<i32>,
) -> sqlx::Result<Outcome> {
    sqlx::query_as("SELECT outcome,queue_size FROM mediahub_enqueue_download($1,$2,$3,$4,$5,$6,$7,$8,91::bigint,$9,$10)")
        .bind(j.id).bind(j.user).bind(j.chat).bind(j.status).bind(&j.source)
        .bind(limits.0).bind(limits.1).bind(j.audio).bind(links).bind(immediate).fetch_one(w.db()).await
}

async fn finish(w: &World, id: Uuid, user: i64, ok: bool) -> Result<Option<i64>> {
    Ok(
        sqlx::query_scalar("SELECT mediahub_finish_download($1,$2,$3)")
            .bind(id)
            .bind(user)
            .bind(ok)
            .fetch_one(w.db())
            .await?,
    )
}

async fn invalid(w: World, limits: Limits, links: Option<i32>) -> Result<()> {
    let error = admit(&w, &job(USER), limits, false, links)
        .await
        .unwrap_err();
    assert_eq!(
        error.as_database_error().unwrap().code().as_deref(),
        Some("22023")
    );
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    Ok(())
}
db_cases! { invalid;
    no_active_limit((None,Some(5)),Some(1));
    no_queue_limit((Some(2),None),Some(1));
    missing_batch_size((Some(2),Some(5)),None);
    empty_batch((Some(2),Some(5)),Some(0));
    negative_batch_size((Some(2),Some(5)),Some(-1));
}

async fn limit(
    w: World,
    active: i32,
    queue: i32,
    immediate: bool,
    status: &str,
    size: Option<i64>,
) -> Result<()> {
    let result = admit(
        &w,
        &job(USER),
        (Some(active), Some(queue)),
        immediate,
        Some(2),
    )
    .await?;
    assert_eq!(result, (status.into(), size));
    let accepted = i64::from(status == "accepted");
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs").await?,
        accepted
    );
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages WHERE remaining=2")
            .await?,
        accepted
    );
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs WHERE status='processing' AND claimed_at IS NOT NULL").await?,if immediate {accepted}else{0});
    Ok(())
}
db_cases! { limit;
    zero_active(0,3,false,"active_limit",None);
    negative_active(-1,3,false,"active_limit",None);
    zero_queue(1,0,false,"queue_full",Some(0));
    active_precedes_queue(0,0,false,"active_limit",None);
    immediate_bypasses_waiting(1,0,true,"accepted",Some(0));
    immediate_respects_active(0,1,true,"active_limit",None);
}

async fn concurrent(
    w: World,
    same_user: bool,
    active: i32,
    queue: i32,
    now: bool,
    expected: usize,
) -> Result<()> {
    let jobs: Vec<_> = (0..10)
        .map(|n| job(if same_user { USER } else { USER + n }))
        .collect();
    let results = try_join_all(
        jobs.iter()
            .map(|j| admit(&w, j, (Some(active), Some(queue)), now, Some(10))),
    )
    .await?;
    let mut sizes: Vec<_> = results
        .iter()
        .filter(|r| r.0 == "accepted")
        .map(|r| r.1.unwrap())
        .collect();
    sizes.sort();
    assert_eq!(
        sizes,
        if now {
            vec![0; expected]
        } else {
            (1..=expected as i64).collect()
        }
    );
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_jobs").await?,
        expected as i64
    );
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_active_jobs").await?,
        0
    );
    Ok(())
}
db_cases! { concurrent;
    one_user_active_bound(true,2,20,false,2);
    many_users_share_queue(false,1,3,false,3);
    waiting_room_smaller_than_active(true,8,2,false,2);
    ten_immediate_no_waiting(true,10,0,true,10);
    immediate_per_user_slots(false,1,0,true,10);
}

async fn batch(w: World, first: bool, last: bool) -> Result<()> {
    let a = job(USER);
    let b = job(USER);
    for j in [&a, &b] {
        assert_eq!(w.app.enqueue(j, Some(91), 2).await?, "accepted");
    }
    let (x, y) = tokio::try_join!(finish(&w, a.id, USER, first), finish(&w, b.id, USER, last))?;
    let deletes: Vec<_> = [x, y].into_iter().flatten().collect();
    assert_eq!(deletes, if first && last { vec![91] } else { vec![] });
    assert_eq!(finish(&w, a.id, USER, true).await?, None);
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    Ok(())
}
db_cases! { batch;
    parallel_finish_deletes_once(true,true);
    first_failure_preserves_input(false,true);
    last_failure_preserves_input(true,false);
    both_failures_preserve_input(false,false);
}

async fn claim(w: World, audio: bool, stuck: bool) -> Result<()> {
    let mut j = job(USER);
    j.chat = -10002;
    j.audio = audio;
    w.app.enqueue(&j, Some(91), 1).await?;
    tokio::time::timeout(Duration::from_secs(1), w.app.jobs.notified()).await?;
    if stuck {
        w.sql("UPDATE mediahub_jobs SET status='processing',claimed_at=now()-interval '30 days'")
            .await?;
        w.app.clean().await?;
    }
    let (a, b) = tokio::try_join!(w.app.take_job(), w.app.take_job())?;
    let mut claimed = [a, b].into_iter().flatten();
    let actual = claimed.next().unwrap();
    assert!(claimed.next().is_none());
    assert_eq!(
        (actual.id, actual.chat, actual.status, actual.user),
        (j.id, j.chat, j.status, USER)
    );
    assert_eq!(actual.source, j.source);
    assert_eq!((actual.audio, actual.interrupted), (audio, stuck));
    w.app.clean().await?;
    assert!(w.app.take_job().await?.is_none());
    Ok(())
}
db_cases! { claim;
    single_video_claim(false,false);
    audio_mode_roundtrip(true,false);
    stale_video_marked_lost(false,true);
    stale_audio_marked_lost(true,true);
}

async fn reservation(
    w: World,
    owner: i64,
    paired: bool,
    active: i32,
    expected: &str,
) -> Result<()> {
    let old = job(owner);
    if paired {
        w.app.enqueue(&old, None, 1).await?;
    }
    sqlx::query("INSERT INTO mediahub_active_jobs(user_id,job_id) VALUES ($1,$2)")
        .bind(owner)
        .bind(old.id)
        .execute(w.db())
        .await?;
    let outcome = admit(&w, &job(USER), (Some(active), Some(9)), false, Some(1)).await?;
    assert_eq!(outcome.0, expected);
    if paired {
        finish(&w, old.id, owner, true).await?;
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_active_jobs").await?,
            0
        );
    } else {
        assert_eq!(
            w.count("SELECT count(*) FROM mediahub_active_jobs").await?,
            1
        );
    }
    Ok(())
}
db_cases! { reservation;
    unmatched_legacy_slot(USER,false,1,"active_limit");
    paired_slot_counted_once(USER,true,2,"accepted");
    different_user_legacy_slot(99,false,1,"accepted");
}

async fn isolation(w: World, level: &str) -> Result<()> {
    let mut tx = w.db().begin().await?;
    sqlx::query(level).execute(&mut *tx).await?;
    let e = sqlx::query("SELECT * FROM mediahub_enqueue_download($1,42,42,11,'src',2,5)")
        .bind(Uuid::new_v4())
        .execute(&mut *tx)
        .await
        .unwrap_err();
    assert_eq!(
        e.as_database_error().unwrap().code().as_deref(),
        Some("25000")
    );
    tx.rollback().await?;
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    Ok(())
}
db_cases! { isolation;
    reject_repeatable_read("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ");
    reject_serializable("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE");
}

async fn conflict(w: World, owner: i64) -> Result<()> {
    let orig = job(USER);
    assert_eq!(w.app.enqueue(&orig, Some(91), 1).await?, "accepted");
    let other = Job {
        id: orig.id,
        ..job(owner)
    };
    assert!(w.app.enqueue(&other, Some(92), 1).await.is_err());
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        1
    );
    let row: (i64, i64) = sqlx::query_as("SELECT user_id,source_message_id FROM mediahub_jobs")
        .fetch_one(w.db())
        .await?;
    assert_eq!(row, (USER, 91));
    Ok(())
}
db_cases! { conflict;
    duplicate_same_user(USER);
    duplicate_different_user(99);
}

async fn ownership(w: World) -> Result<()> {
    let j = job(USER);
    w.app.enqueue(&j, Some(91), 1).await?;
    assert_eq!(finish(&w, j.id, ADMIN, true).await?, None);
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 1);
    assert_eq!(finish(&w, j.id, USER, true).await?, Some(91));
    Ok(())
}
async fn rejected_sibling(w: World) -> Result<()> {
    w.app.settings.put("max_queue_size".into(), 1, 60);
    let first = job(USER);
    assert_eq!(w.app.enqueue(&first, Some(91), 2).await?, "accepted");
    assert_eq!(w.app.enqueue(&job(USER), Some(91), 2).await?, "queue_full");
    assert_eq!(finish(&w, first.id, USER, true).await?, None);
    assert_eq!(
        w.count("SELECT remaining::bigint FROM mediahub_source_messages")
            .await?,
        1
    );
    Ok(())
}
async fn rollback(w: World) -> Result<()> {
    w.sql("ALTER TABLE mediahub_source_messages ADD CHECK (message_id <> 91)")
        .await?;
    assert!(w.app.enqueue(&job(USER), Some(91), 1).await.is_err());
    assert_eq!(w.count("SELECT count(*) FROM mediahub_jobs").await?, 0);
    assert_eq!(
        w.count("SELECT count(*) FROM mediahub_source_messages")
            .await?,
        0
    );
    Ok(())
}
db_cases! { ownership; only_original_user_can_finish(); }
db_cases! { rejected_sibling; incomplete_batch_never_deletes_input(); }
db_cases! { rollback; metadata_error_rolls_back_job(); }
