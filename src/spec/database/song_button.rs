//! Use the actual video keyboard and callback. The API is loopback and the MP3 is synthetic.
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
async fn reel_waits_for_song_button_then_sends_the_complete_mp3_to_the_same_chat() -> Result<()> {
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
        let keyboard = &msg["reply_markup"]["inline_keyboard"][0];
        let song = keyboard
            .as_array()
            .unwrap()
            .iter()
            .find(|b| b["text"] == "🎵 Qo‘shiqni topish")
            .unwrap();
        assert!(song.get("url").is_none());
        let data = song["callback_data"].as_str().unwrap();
        assert!(data.starts_with("music:find:"));
        assert!(
            tokio::time::timeout(Duration::from_millis(900), rx.recv())
                .await
                .is_err(),
            "the Reel alone must not send any song"
        );
        assert_eq!(w.app.audio.usage(), (0, 0));
        let mut update = callback(USER, USER, data);
        update["callback_query"]["message"]["reply_markup"] = msg["reply_markup"].clone();
        w.app
            .settings
            .put("music_requests_per_minute".to_string(), 20, 60);
        let press = || w.app.handle(update.clone());
        press().await?;
        let (kind, body) = rx.try_recv()?;
        assert_eq!(kind, "audio");
        let head = String::from_utf8_lossy(&body[..body.len().min(1200)]);
        assert!(
            head.contains("name=\"chat_id\"\r\n\r\n42\r\n"),
            "wrong destination"
        );
        assert!(head.contains("Tone - Test.mp3"));
        assert!(!head.contains("youtube.com"));
        assert!(!head.contains("reply_markup"));
        assert!(head.contains("audio/mpeg"));
        let offset = body.windows(16).position(|v| v == &full[..16]).unwrap();
        assert_eq!(body.get(offset..offset + full.len()), Some(full.as_slice()));
        assert_eq!(w.app.audio.usage(), (0, 0));
        assert!(rx.try_recv().is_err());
        // A second click may reuse the ID, as long as authorization and bytes still match.
        press().await?;
        let (kind, body) = rx.try_recv()?;
        assert_eq!(kind, "audio");
        assert!(body.len() < 1000, "the full file was uploaded twice");
        let again: Value = serde_json::from_slice(&body)?;
        assert_eq!(again["audio"], "audio-ok");
        assert_eq!(again["chat_id"], USER);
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
        press().await?;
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
        press().await?;
        std::fs::write(&path, b"broken")?;
        press().await?;
        #[cfg(unix)]
        {
            std::fs::remove_file(&path)?;
            let elsewhere = w._dir.path().join("other.mp3");
            std::fs::write(&elsewhere, &full)?;
            std::os::unix::fs::symlink(&elsewhere, &path)?;
            press().await?;
        }
        assert!(
            rx.try_recv().is_err(),
            "a stale ID must not outlive library access"
        );
        assert_eq!(w.app.audio.usage(), (0, 0));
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
