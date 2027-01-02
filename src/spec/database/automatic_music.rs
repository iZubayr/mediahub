//! Link-only flow. Real update/queue, synthetic audio and a loopback Bot API.
use super::*;
use crate::state::hash;
use axum::body::Bytes;

async fn recognize_fixture(w: &World) -> Result<()> {
    w.app.metadata.put(POST.into(), vec![video()], 60);
    let key = hash(format!("audio:v3:7878:{POST}:0:true"));
    sqlx::query(
        "INSERT INTO mediahub_audio_result_cache(cache_key,payload,expires_at)
         VALUES($1,$2,now()+interval '1 hour')",
    )
    .bind(key)
    .bind(json!({"title":"Tone","artist":"Test","id":"42"}))
    .execute(w.db())
    .await?;
    Ok(())
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn reel_link_alone_sends_exact_full_library_mp3_after_video_without_a_callback() -> Result<()>
{
    isolated(|mut w| async move {
        let path = w._dir.path().join("42.mp3");
        assert!(
            tokio::process::Command::new("ffmpeg")
                .args([
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=371:duration=61:sample_rate=24000",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "64k"
                ])
                .arg(&path)
                .status()
                .await?
                .success()
        );
        let full = std::fs::read(&path)?;
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let snd = tx.clone();
        let base = server(
            Router::new()
                .route(
                    "/sendVideo",
                    post(move |Json(body): Json<Value>| {
                        snd.send(("video", Bytes::from(body.to_string()))).unwrap();
                        async { Json(json!({"ok":true,"result":{"video":{"file_id":"video-ok"}}})) }
                    }),
                )
                .route(
                    "/sendAudio",
                    post(move |body: Bytes| {
                        tx.send(("audio", body)).unwrap();
                        async { Json(json!({"ok":true,"result":{"audio":{"file_id":"audio-ok"}}})) }
                    }),
                )
                .fallback(|| async { Json(json!({"ok":true,"result":{"message_id":11}})) }),
        )
        .await;
        let dir = w._dir.path().to_string_lossy().into_owned();
        let inner = Arc::get_mut(&mut w.app.0).unwrap();
        inner.telegram = base;
        inner.cfg.music_library = dir;
        inner.cfg.progress_delay = Duration::from_secs(30);
        recognize_fixture(&w).await?;
        let update = message(USER, USER, POST);
        assert!(
            w.app
                .persist(7, format!("chat:{USER}"), Some(USER), update)
                .await?
        );
        assert!(w.app.process_update().await?);
        assert!(w.app.process_job().await?);
        let (kind, video) = rx.try_recv()?;
        assert_eq!(kind, "video");
        let msg: Value = serde_json::from_slice(&video)?;
        assert_eq!(msg["chat_id"], USER);
        let (kind, body) = tokio::time::timeout(Duration::from_secs(4), rx.recv())
            .await?
            .unwrap();
        assert_eq!(kind, "audio");
        let head = String::from_utf8_lossy(&body[..body.len().min(1200)]);
        assert!(
            head.contains("name=\"chat_id\"\r\n\r\n42\r\n"),
            "wrong destination"
        );
        assert!(head.contains("Tone - Test.mp3"));
        assert!(head.contains("audio/mpeg"));
        let offset = body.windows(16).position(|v| v == &full[..16]).unwrap();
        assert_eq!(body.get(offset..offset + full.len()), Some(full.as_slice()));
        tokio::time::timeout(Duration::from_secs(2), async {
            while w.app.audio.usage() != (0, 0) {
                tokio::time::sleep(Duration::from_millis(10)).await
            }
        })
        .await?;
        assert!(rx.try_recv().is_err());
        // Repeat the Reel after the first full send. A Telegram file_id
        // is safe only for the very same bytes in the approved collection.
        w.app.handle(message(USER, USER, POST)).await?;
        assert!(w.app.process_job().await?);
        assert_eq!(rx.try_recv()?.0, "video");
        let (kind, body) = tokio::time::timeout(Duration::from_secs(5), rx.recv())
            .await?
            .unwrap();
        assert_eq!(kind, "audio");
        assert!(body.len() < 1000, "the full file was uploaded twice");
        let again: Value = serde_json::from_slice(&body)?;
        assert_eq!(again["audio"], "audio-ok");
        assert_eq!(again["chat_id"], USER);
        tokio::time::timeout(Duration::from_secs(2), async {
            while w.app.audio.usage() != (0, 0) {
                tokio::time::sleep(Duration::from_millis(10)).await
            }
        })
        .await?;
        w.app
            .settings
            .put("music_requests_per_minute".to_string(), 20, 60);
        let run = || {
            w.app
                .reel_music_task(&job(USER), &Source::parse(POST).unwrap(), &single())
                .unwrap()
        };
        // A replacement at the same pathname is a different recording.
        assert!(
            tokio::process::Command::new("ffmpeg")
                .args([
                    "-y",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=444:duration=62:sample_rate=24000",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "64k"
                ])
                .arg(&path)
                .status()
                .await?
                .success()
        );
        run().await;
        let changed = std::fs::read(&path)?;
        let (kind, body) = rx.try_recv()?;
        assert_eq!(kind, "audio");
        assert!(
            body.len() > changed.len(),
            "a changed recording requires a fresh upload"
        );
        let pos = body.windows(16).position(|s| s == &changed[..16]).unwrap();
        assert_eq!(body.get(pos..pos + changed.len()), Some(changed.as_slice()));
        std::fs::remove_file(&path)?;
        run().await;
        std::fs::write(&path, b"broken")?;
        run().await;
        #[cfg(unix)]
        {
            std::fs::remove_file(&path)?;
            let elsewhere = w._dir.path().join("other.mp3");
            std::fs::write(&elsewhere, &full)?;
            std::os::unix::fs::symlink(&elsewhere, &path)?;
            run().await;
        }
        assert!(
            rx.try_recv().is_err(),
            "a stale ID must not outlive library access"
        );
        assert!(
            w.app
                .denied_songs
                .get(&hash(format!("song:v1:7878:false:{}", json!("42"))))
                .is_none()
        );
        Ok(())
    })
    .await
}

fn single() -> crate::media::Resolved {
    crate::media::Resolved {
        metadata_hit: true,
        items: vec![video()],
        session: false,
    }
}

#[tokio::test]
#[ignore = "requires isolated TEST_DATABASE_URL"]
async fn automatic_music_requires_private_chat_and_one_accessible_public_reel() -> Result<()> {
    isolated(|mut w| async move {
        let src = Source::parse(POST)?;
        let mut j = job(USER);
        assert!(w.app.reel_music_task(&j, &src, &single()).is_none());
        w.config().music_library = w._dir.path().to_string_lossy().into_owned();
        assert!(w.app.reel_music_task(&j, &src, &single()).is_some());
        j.chat = -1100;
        assert!(w.app.reel_music_task(&j, &src, &single()).is_none());
        j.chat = USER;
        j.audio = true;
        assert!(w.app.reel_music_task(&j, &src, &single()).is_none());
        j.audio = false;
        for kind in ["p", "tv"] {
            assert!(
                w.app
                    .reel_music_task(&j, &Source::post(kind, "B7")?, &single())
                    .is_none()
            );
        }
        let scoped = Source::post("reel", &"X".repeat(34))?;
        let mut media = single();
        media.items[0].identity = scoped.code.clone();
        assert!(w.app.reel_music_task(&j, &scoped, &media).is_none());
        for case in 0..7 {
            let mut media = single();
            match case {
                0 => media.session = true,
                1 => media.items[0].audible = Some(false),
                2 => media.items[0].expires = Some(0),
                3 => media.items[0].identity = "124".into(),
                4 => media.items[0].video = false,
                5 => media.items.push(video()),
                _ => media.items.clear(),
            }
            assert!(w.app.reel_music_task(&j, &src, &media).is_none());
        }
        w.config().music = false;
        assert!(w.app.reel_music_task(&j, &src, &single()).is_none());
        w.config().music = true;
        w.config().full = false;
        assert!(w.app.reel_music_task(&j, &src, &single()).is_none());
        Ok(())
    })
    .await
}
